import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from release_provenance_fixture import source_fixture

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_image", ROOT / "scripts/release-image.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
IMAGE = release.IMAGE_REPOSITORY + "@" + DIGEST


class ReleaseTests(unittest.TestCase):
    def test_python_and_cmake_accept_the_same_semver(self):
        versions = {
            "0.8.2": True, "0.9.0-rc.1": True, "1.0.0-alpha.0+build.01": True,
            "1.0.0-0a": True, "1.0.0+001": True,
            "01.0.0": False, "1.00.0": False, "1.0.0-01": False,
            "1.0.0-rc..1": False, "1.0.0+": False, "1.0.0-": False,
            "1.0.0-a_1": False, "1.0": False, "v1.0.0": False,
        }
        for version, valid in versions.items():
            with self.subTest(version=version):
                try:
                    release.version_parts(version)
                    accepted = True
                except ValueError:
                    accepted = False
                self.assertEqual(accepted, valid)
                result = subprocess.run(["cmake", "-DREDIS_PVXS_IOC_VERSION=" + version,
                                         "-P", str(ROOT / "cmake/ProjectVersion.cmake")],
                                        capture_output=True)
                self.assertEqual(result.returncode == 0, valid, result.stderr.decode())

    def evidence(self):
        record = dict(version="0.9.0", revision=SHA, image=IMAGE, run_id=123,
                      run_attempt=2, platform="linux/amd64", checks=list(release.CANDIDATE_CHECKS),
                      evidence={name: "d" * 64 for name in release.CANDIDATE_EVIDENCE})
        workflow = dict(conclusion="success", head_sha=SHA, event="workflow_dispatch",
                        path=".github/workflows/candidate-image.yml", id=123, run_attempt=2)
        return record, workflow

    def test_evidence_rejects_wrong_source_attempt_workflow_or_failed_checks(self):
        record, workflow = self.evidence()
        release.verify_record(record, workflow, "0.9.0", SHA, "candidate")
        for key, value in {"revision": "c" * 40, "version": "0.9.0-rc.1",
                           "run_attempt": 1, "platform": "linux/arm64", "checks": ["image"],
                           "evidence": {}, "image": "other@" + DIGEST}.items():
            with self.subTest(record=key), self.assertRaises(ValueError):
                release.verify_record(dict(record, **{key: value}), workflow, "0.9.0", SHA, "candidate")
        for key, value in {"head_sha": "c" * 40, "conclusion": "failure", "event": "pull_request",
                           "path": ".github/workflows/unrelated.yml"}.items():
            with self.subTest(workflow=key), self.assertRaises(ValueError):
                release.verify_record(record, dict(workflow, **{key: value}), "0.9.0", SHA, "candidate")

    def test_qualification_requires_soak_rollback_and_integration_evidence(self):
        record, workflow = self.evidence()
        workflow["path"] = ".github/workflows/qualify-image.yml"
        record.update(checks=list(release.qualification.CHECKS), soak_seconds=86400, rollback_version="0.8.2")
        # Operator-written summary assertions cannot stand in for the actual
        # collector/CI/report/config bundle (validated by qualification tests).
        with self.assertRaisesRegex(ValueError, "proof bundle"):
            release.verify_record(record, workflow, "0.9.0", SHA, "qualification")
        record.update(schema=1, evidence={"proof.json": "d" * 64, "policy.json": "e" * 64})
        self.assertNotIn("native-macos", record["checks"])
        self.assertEqual(set(record["checks"]), release.qualification.CHECKS)
        release.verify_record(record, workflow, "0.9.0", SHA, "qualification")
        for updates in ({"soak_seconds": 86399}, {"rollback_version": "0.8.1"}, {"checks": []}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                release.verify_record(dict(record, **updates), workflow, "0.9.0", SHA, "qualification")

    def test_invalid_image_identity_fails_before_runtime_execution(self):
        labels = {"org.opencontainers.image." + k: v for k, v in
                  dict(version="0.8.2", revision=SHA, source=release.SOURCE, licenses="BSD-3-Clause").items()}
        info = dict(Os="linux", Architecture="amd64", Config=dict(Labels=labels))
        for mutation in ("architecture", "revision", "version"):
            broken = copy.deepcopy(info)
            if mutation == "architecture":
                broken["Architecture"] = "arm64"
            else:
                broken["Config"]["Labels"]["org.opencontainers.image." + mutation] = "wrong"
            with self.subTest(mutation=mutation), patch.object(release, "run", return_value=json.dumps([broken])) as run:
                with self.assertRaises(ValueError):
                    release.validate_image(IMAGE, "0.8.2", SHA)
                self.assertEqual(run.call_count, 1)

    def test_attestations_require_sbom_full_provenance_and_matching_revision(self):
        values = {
            "SBOM": {"linux/amd64": {"SPDX": {"spdxVersion": "SPDX-2.3", "packages": [{"name": "test"}]}}},
            "Provenance": {"linux/amd64": {"SLSA": {"buildConfig": {"llbDefinition": [1]},
                "materials": [{"uri": "test"}], "invocation": {"parameters": {
                    "args": {"build-arg:REDIS_PVXS_IOC_REVISION": SHA}}}}}},
            "Manifest": {"digest": DIGEST},
        }
        def command(*args):
            return json.dumps(values[args[-1].removeprefix("{{json .").removesuffix("}}")])
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source, _ = source_fixture(SHA)
            (directory / "source-inputs.json").write_text(json.dumps(source))
            with patch.object(release, "run", side_effect=command), \
                    patch.object(release, "checkout_inventory", return_value=source):
                hashes = release.capture_attestations(IMAGE, SHA, directory)
                self.assertEqual(set(hashes), release.CANDIDATE_EVIDENCE)
                altered = dict(source, pvxs_manifest_sha256="c" * 64)
                (directory / "source-inputs.json").write_text(json.dumps(altered))
                with self.assertRaisesRegex(ValueError, "source inventory"):
                    release.capture_attestations(IMAGE, SHA, directory)
                with self.assertRaisesRegex(ValueError, "revision"):
                    release.capture_attestations(IMAGE, "c" * 40, directory)
                values["Provenance"]["linux/amd64"]["SLSA"].pop("buildConfig")
                with self.assertRaisesRegex(ValueError, "full build provenance"):
                    release.capture_attestations(IMAGE, SHA, directory)
                values["SBOM"] = None
                with self.assertRaisesRegex(ValueError, "missing image attestation"):
                    release.capture_attestations(IMAGE, SHA, directory)

    def test_source_inventory_rejects_uninitialized_or_changed_submodules(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "source-inputs.json"
            for prefix in ("-", "+", "U"):
                with self.subTest(prefix=prefix), patch.object(release, "run", return_value=""), \
                        patch.object(release.subprocess, "check_output", return_value=prefix + SHA + " third_party/test\n"):
                    with self.assertRaisesRegex(ValueError, "pinned revisions"):
                        release.source_inputs(output)
            with patch.object(release, "run", return_value=" M Dockerfile"):
                with self.assertRaisesRegex(ValueError, "clean checkout"):
                    release.source_inputs(output)

    def test_prerelease_promotion_preserves_digest_and_never_touches_latest(self):
        manifests = {}
        calls = []
        def command(*args):
            calls.append(args)
            self.assertEqual(args[:5], ("docker", "buildx", "imagetools", "create", "--prefer-index=false"))
            self.assertEqual(args[-1], IMAGE)
            manifests[args[-2]] = DIGEST
            return ""
        with patch.object(release, "registry_digest", side_effect=manifests.get), patch.object(release, "run", side_effect=command):
            tag, latest = release.promote_digest(IMAGE, "0.9.0-rc.1+build.2")
        self.assertFalse(latest)
        self.assertTrue(tag.endswith(":v0.9.0-rc.1_build.2"))
        self.assertEqual(len(calls), 1)

    def test_release_tag_cannot_be_overwritten(self):
        with patch.object(release, "registry_digest", return_value="sha256:" + "c" * 64), patch.object(release, "run") as run:
            with self.assertRaises(ValueError):
                release.promote_digest(IMAGE, "0.8.2")
            run.assert_not_called()

    def test_old_release_cannot_move_latest_backward(self):
        target = release.IMAGE_REPOSITORY + ":v0.8.2"
        manifests = {release.IMAGE_REPOSITORY + ":latest": DIGEST}
        calls = []
        def command(*args):
            calls.append(args)
            if args[:3] == ("docker", "image", "inspect"):
                return json.dumps([{"Config": {"Labels": {"org.opencontainers.image.version": "0.9.0"}}}])
            if "create" in args:
                manifests[args[-2]] = DIGEST
            return ""
        with patch.object(release, "registry_digest", side_effect=manifests.get), patch.object(release, "run", side_effect=command):
            self.assertEqual(release.promote_digest(IMAGE, "0.8.2"), (target, False))
        self.assertEqual([c[-2] for c in calls if "create" in c], [target])

    def test_rc1_and_stable_reject_missing_qualification_before_promotion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for version in ("0.9.0", "1.0.0", "1.0.0-rc.1", "1.0.0-rc.1+build.1"):
                (root / "VERSION").write_text(version + "\n")
                with self.subTest(version=version), patch.object(release, "ROOT", root), \
                        patch.object(release, "load_record") as load, patch.object(release, "promote_digest") as promote:
                    with self.assertRaisesRegex(ValueError, "qualification"):
                        release.release("v" + version, "123", "")
                    load.assert_not_called()
                    promote.assert_not_called()

    def test_rc1_rejects_historical_proof_wrong_rollback_and_incomplete_summary(self):
        record, workflow = self.evidence()
        workflow["path"] = ".github/workflows/qualify-image.yml"
        record.update(version=release.RC1, checks=sorted(release.qualification.required_checks(release.RC1)),
                      schema=1, rollback_version="0.9.0", soak_seconds=86400.0, candidate_run=11, candidate_attempt=1,
                      evidence={"policy.json": "d" * 64, "proof.json": "e" * 64})
        release.verify_record(record, workflow, release.RC1, SHA, "qualification")
        for change in ({"checks": sorted(release.qualification.CHECKS)}, {"rollback_version": "0.8.2"},
                       {"schema": True}, {"soak_seconds": 86399.99}, {"soak_seconds": float("nan")},
                       {"evidence": {"policy.json": "d" * 64}}, {"version": "0.9.0"},
                       {"candidate_run": 0}, {"candidate_attempt": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                release.verify_record(dict(record, **change), workflow, release.RC1, SHA, "qualification")

    def test_published_090_retains_its_original_macos_gate(self):
        revision = release.qualification.BASELINE_REVISION
        record, workflow = self.evidence()
        workflow.update(head_sha=revision, path=".github/workflows/qualify-image.yml")
        record.update(revision=revision, checks=sorted(release.qualification.CHECKS), schema=1,
                      rollback_version="0.8.2", soak_seconds=86400,
                      evidence={"policy.json": "d" * 64, "proof.json": "e" * 64})
        with self.assertRaisesRegex(ValueError, "validation evidence"):
            release.verify_record(record, workflow, "0.9.0", revision, "qualification")
        record["checks"].append("native-macos")
        release.verify_record(record, workflow, "0.9.0", revision, "qualification")

    def test_rc1_rejects_mismatched_candidate_even_with_same_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "VERSION").write_text(release.RC1)
            (root / "CHANGELOG.md").write_text("## v" + release.RC1 + "\n\nChanges.\n")
            candidate = dict(self.evidence()[0], version=release.RC1)
            tested = dict(image=IMAGE, candidate_run=123, candidate_attempt=2)
            for change in ({"candidate_run": 124}, {"candidate_attempt": 1}, {"image": IMAGE[:-1] + "0"}):
                with self.subTest(change=change), patch.object(release, "ROOT", root), \
                        patch.object(release, "run", return_value=SHA), \
                        patch.object(release, "load_record", side_effect=[candidate, dict(tested, **change)]), \
                        patch.object(release, "promote_digest") as promote:
                    with self.assertRaisesRegex(ValueError, "different image, candidate run or attempt"):
                        release.release("v" + release.RC1, "123", "456")
                    promote.assert_not_called()

    def test_invalid_qualification_workflow_rejected_before_artifact_download(self):
        repository = dict(full_name=release.REPOSITORY)
        info = dict(self.evidence()[1], path=".github/workflows/qualify-image.yml",
                    status="completed", head_branch="main", head_repository=repository, repository=repository,
                    run_started_at="2026-09-11T10:20:30Z", updated_at="2026-09-12T11:21:31Z")
        changes = ({"conclusion": "failure"}, {"head_sha": "b" * 40}, {"id": 124},
                   {"status": "in_progress"}, {"head_branch": "dev/test"}, {"event": "pull_request"},
                   {"head_repository": dict(full_name="fork/redis-pvxs-ioc")})
        for change in changes:
            with self.subTest(change=change), patch.object(release.evidence_api, "api", return_value=dict(info, **change)), \
                    patch.object(release.evidence_api, "artifact") as download:
                with self.assertRaises(ValueError):
                    release.load_record("123", release.RC1, SHA, "qualification", ROOT)
                download.assert_not_called()

    def test_release_revalidates_complete_bundle_and_exact_candidate_before_promotion(self):
        # Exercise the real verifier with test doubles only at GitHub, Git,
        # Docker and publication boundaries. No release operations run here.
        from qualification_tools_test import ProofFixture
        for version in ("0.9.0", release.RC1):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "VERSION").write_text(version)
                (root / "CHANGELOG.md").write_text("## v" + version + "\n\nChanges.\n")
                fixture = ProofFixture(root / "evidence", version=version)
                (fixture.directory / "qualification.json").write_text(json.dumps(fixture.record))

                def download(info, kind, destination):
                    if kind == "candidate":
                        shutil.copytree(fixture.directory / "candidate", destination)
                        if fault == "replaced":
                            record = destination / "candidate.json"
                            record.write_text(record.read_text() + "\n")
                    else:
                        shutil.copytree(fixture.directory, destination)
                        if fault == "incomplete":
                            (destination / "proof.json").unlink()

                for fault in ("incomplete", "replaced", None):
                    with self.subTest(fault=fault), patch.object(release, "ROOT", root), \
                            patch.object(release, "run", return_value=SHA), patch.object(release.subprocess, "run"), \
                            patch.object(release.evidence_api, "api", side_effect=fixture.api), \
                            patch.object(release.evidence_api, "artifact", side_effect=download), \
                            patch.object(release, "validate_image") as validate, \
                            patch.object(release, "promote_digest", return_value=("image-tag", False)) as promote, \
                            patch.object(release, "publish_release") as publish:
                        if fault:
                            with self.assertRaisesRegex(ValueError, "evidence missing|different candidate record"):
                                release.release("v" + version, "11", "100")
                            validate.assert_not_called()
                            promote.assert_not_called()
                            publish.assert_not_called()
                        else:
                            release.release("v" + version, "11", "100")
                            validate.assert_called_once_with(IMAGE, version, SHA)
                            promote.assert_called_once_with(IMAGE, version)
                            publish.assert_called_once()
                            self.assertEqual(bool(publish.call_args.args[3]), version == release.RC1)

    def test_existing_draft_is_published_with_final_stable_classification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "VERSION").write_text("0.8.2\n")
            (root / "CHANGELOG.md").write_text("## v0.8.2\n\nCorrectness fixes.\n")
            record = dict(self.evidence()[0], version="0.8.2")
            def candidate_record(*args):
                candidate = args[-1] / "candidate"
                candidate.mkdir()
                (candidate / "candidate.json").write_text(json.dumps(record))
                (candidate / "smoke.log").write_text("passed\n")
                return record
            with patch.object(release, "ROOT", root), patch.object(release, "run", return_value=SHA), \
                    patch.object(release, "load_record", side_effect=candidate_record), \
                    patch.object(release, "validate_image"), \
                    patch.object(release, "existing_release", return_value={"isDraft": True}), \
                    patch.object(release, "verify_release_assets") as verify, \
                    patch.object(release, "promote_digest", return_value=(release.IMAGE_REPOSITORY + ":v0.8.2", True)), \
                    patch.object(release.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as calls:
                release.release("v0.8.2", "123", "")
            edits = [call.args[0] for call in calls.call_args_list
                     if call.args[0][:3] == ["gh", "release", "edit"] and "--draft=false" in call.args[0]]
            self.assertEqual(len(edits), 1)
            self.assertIn("--draft=false", edits[0])
            self.assertIn("--prerelease=false", edits[0])
            self.assertIn("--latest=true", edits[0])
            uploads = [call.args[0] for call in calls.call_args_list if call.args[0][:3] == ["gh", "release", "upload"]]
            self.assertTrue(any(any(arg.endswith("release-evidence.tar.gz") for arg in call) for call in uploads))
            verify.assert_called_once()

    def test_assets_are_uploaded_and_verified_before_new_draft_or_retry_is_published(self):
        for existing in (None, {"isDraft": True}, {"isDraft": False}):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                notes = root / "notes.md"
                assets = [root / name for name in ("candidate.json", "qualification.json", "release-evidence.tar.gz")]
                events = []
                def command(args, **kwargs):
                    events.append(args)
                    return subprocess.CompletedProcess(args, 0)
                def verified(tag, uploaded):
                    self.assertEqual(uploaded, assets)
                    events.append(["verified"])
                with patch.object(release, "existing_release", return_value=existing), \
                        patch.object(release.subprocess, "run", side_effect=command), \
                        patch.object(release, "verify_release_assets", side_effect=verified):
                    release.publish_release("v0.9.0", notes, assets, False, True)
                upload = next(i for i, event in enumerate(events) if event[:3] == ["gh", "release", "upload"])
                verification = events.index(["verified"])
                publication = next(i for i, event in enumerate(events) if "--draft=false" in event)
                self.assertLess(upload, verification)
                self.assertLess(verification, publication)
                self.assertIn("--latest=true", events[publication])
                if existing is None:
                    self.assertIn("--draft", events[0])
                elif not existing["isDraft"]:
                    self.assertFalse(any("--draft=true" in event for event in events))

    def test_upload_or_verification_failure_leaves_a_new_release_unpublished(self):
        for failure in ("upload", "verify"):
            with self.subTest(failure=failure):
                events = []
                def command(args, **kwargs):
                    events.append(args)
                    if failure == "upload" and args[:3] == ["gh", "release", "upload"]:
                        raise subprocess.CalledProcessError(1, args)
                    return subprocess.CompletedProcess(args, 0)
                def verified(*args):
                    if failure == "verify":
                        raise ValueError("uploaded release evidence differs")
                with patch.object(release, "existing_release", return_value=None), \
                        patch.object(release.subprocess, "run", side_effect=command), \
                        patch.object(release, "verify_release_assets", side_effect=verified):
                    with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                        release.publish_release("v0.9.0", Path("notes"), [Path("candidate.json")], False, True)
                self.assertFalse(any("--draft=false" in event or "--latest=true" in event for event in events))

    def test_downloaded_asset_bytes_must_match_the_validated_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            asset = Path(temporary) / "candidate.json"
            asset.write_bytes(b"validated evidence")
            for altered in (False, True):
                def download(*args):
                    directory = Path(args[args.index("--dir") + 1])
                    (directory / asset.name).write_bytes(b"different bytes" if altered else asset.read_bytes())
                    return ""
                with self.subTest(altered=altered), patch.object(release, "run", side_effect=download):
                    if altered:
                        with self.assertRaisesRegex(ValueError, "evidence differs"):
                            release.verify_release_assets("v0.9.0", [asset])
                    else:
                        release.verify_release_assets("v0.9.0", [asset])

    def test_published_assets_are_verified_without_clobbering_or_withdrawing_them(self):
        asset = Path("candidate.json")
        info = {"isDraft": False, "assets": [{"name": asset.name}]}
        with patch.object(release, "existing_release", return_value=info), \
                patch.object(release, "verify_release_assets", side_effect=ValueError("mismatched bytes")), \
                patch.object(release.subprocess, "run") as commands:
            with self.assertRaisesRegex(ValueError, "mismatched bytes"):
                release.publish_release("v0.9.0", Path("notes"), [asset], False, True)
            commands.assert_not_called()
        with patch.object(release, "existing_release", return_value=info), \
                patch.object(release, "verify_release_assets"), \
                patch.object(release.subprocess, "run") as commands:
            release.publish_release("v0.9.0", Path("notes"), [asset], False, True)
            self.assertFalse(any("upload" in c.args[0] or "--draft=true" in c.args[0] for c in commands.call_args_list))

    def test_evidence_archive_is_reproducible_across_extraction_timestamps(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "candidate").mkdir()
            asset = root / "candidate/candidate.json"
            asset.write_text("same validated bytes")
            before = release.evidence_archive(root, "").read_bytes()
            os.utime(asset, (123456789, 123456789))
            os.utime(root / "candidate", (987654321, 987654321))
            self.assertEqual(release.evidence_archive(root, "").read_bytes(), before)

    def test_release_lookup_failure_is_not_treated_as_an_absent_release(self):
        failure = subprocess.CompletedProcess([], 1, "", "authentication failed (HTTP 401)")
        with patch.object(release.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "cannot inspect"):
                release.existing_release("v0.9.0")
        missing = subprocess.CompletedProcess([], 1, "", "release not found")
        with patch.object(release.subprocess, "run", return_value=missing):
            self.assertIsNone(release.existing_release("v0.9.0"))


class ProvenanceTests(unittest.TestCase):
    def test_inventory_matches_exact_commit_and_pinned_manifest(self):
        source, responses = source_fixture(SHA)
        validate = release.provenance_api.validate_source_inputs
        self.assertEqual(set(responses), release.provenance_api.source_endpoints(SHA))
        validate(source, SHA, responses.__getitem__)
        for field in ("revision", "epics_base", "pvxs_patch", "pvxs_manifest_sha256", "dockerfile_sha256"):
            altered = copy.deepcopy(source)
            altered.pop(field)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "reviewed commit"):
                validate(altered, SHA, responses.__getitem__)
        for field in ("base_revision", "base_url", "patch_sha256", "api_version", "files"):
            altered = copy.deepcopy(source)
            altered["pvxs_patch"][field] = True if field == "api_version" else "wrong"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "reviewed commit"):
                validate(altered, SHA, responses.__getitem__)
        for key in ("before_sha256", "after_sha256"):
            altered = copy.deepcopy(source)
            altered["pvxs_patch"]["files"]["src/client.cpp"][key] = "c" * 64
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "reviewed commit"):
                validate(altered, SHA, responses.__getitem__)

    def test_reviewed_gitlinks_patch_bytes_and_official_urls_are_required(self):
        source, responses = source_fixture(SHA)
        tree = next(value for name, value in responses.items() if "/git/trees/" in name)
        tree["truncated"] = True
        with self.assertRaisesRegex(ValueError, "incomplete"):
            release.provenance_api.validate_source_inputs(source, SHA, responses.__getitem__)
        tree["truncated"] = False
        for index in range(len(tree["tree"])):
            changed = copy.deepcopy(source)
            changed["submodules"][index]["revision"] = "f" * 40
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "gitlinks"):
                release.provenance_api.validate_source_inputs(changed, SHA, responses.__getitem__)
            if tree["tree"][index]["path"] in ("third_party/epics-base", "third_party/pvxs"):
                altered = copy.deepcopy(responses)
                git_tree = next(value for name, value in altered.items() if "/git/trees/" in name)
                git_tree["tree"][index]["sha"] = "f" * 40
                with self.subTest(index=index), self.assertRaisesRegex(ValueError, "official"):
                    release.provenance_api.validate_source_inputs(changed, SHA, altered.__getitem__)
        files = {path: (ROOT / path).read_bytes() for path in release.provenance_api.FILES}
        for name in ("epics-base", "pvxs"):
            data = dict(files)
            url = f"https://github.com/epics-base/{name}.git".encode()
            data[".gitmodules"] = files[".gitmodules"].replace(url, b"https://github.com/fork/source.git")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "official"):
                release.provenance_api.source_inventory(SHA, source["submodules"], data)
        files[release.provenance_api.PATCH] += b"changed"
        with self.assertRaisesRegex(ValueError, "patch checksum"):
            release.provenance_api.source_inventory(SHA, source["submodules"], files)

    def test_candidate_inventory_rejects_modified_pristine_inputs(self):
        source, _ = source_fixture(SHA)
        status = "".join(f" {item['revision']} {item['path']}\n" for item in source["submodules"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in release.provenance_api.FILES:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / path, root / path)
            pristine = root / "third_party/pvxs/src/client.cpp"
            pristine.parent.mkdir(parents=True)
            pristine.write_bytes(b"pristine source\n")
            manifest = source["pvxs_patch"]
            manifest["files"] = {"src/client.cpp": dict(before_sha256=hashlib.sha256(pristine.read_bytes()).hexdigest(),
                                                        after_sha256="a" * 64)}
            (root / release.provenance_api.MANIFEST).write_text(json.dumps(manifest))
            output = root / "build/source-inputs.json"
            with patch.object(release, "ROOT", root), patch.object(release, "run", side_effect=["", SHA, "", SHA]), \
                    patch.object(release.subprocess, "check_output", return_value=status):
                release.source_inputs(output)
                self.assertEqual(json.loads(output.read_text())["pvxs_patch"], manifest)
                pristine.write_bytes(b"wrong bytes")
                with self.assertRaisesRegex(ValueError, "pristine input"):
                    release.source_inputs(output)

    def test_rc1_runtime_image_must_contain_the_reviewed_manifest(self):
        labels = {"org.opencontainers.image." + key: value for key, value in
                  dict(version=release.RC1, revision=SHA, source=release.SOURCE, licenses="BSD-3-Clause").items()}
        info = json.dumps([dict(Os="linux", Architecture="amd64", Config=dict(Labels=labels))])
        path = "/usr/share/doc/redis-pvxs-ioc/pvxs-manifest.json"
        expected = hashlib.sha256((ROOT / "patches/pvxs/manifest.json").read_bytes()).hexdigest()
        for digest in ("f" * 64, expected):
            checks = [info, digest + "  " + path, f"redis-pvxs-ioc {release.RC1} ({SHA})", "", ""]
            with self.subTest(digest=digest), patch.object(release, "run", side_effect=checks) as run:
                if digest == expected:
                    release.validate_image(IMAGE, release.RC1, SHA)
                else:
                    with self.assertRaisesRegex(ValueError, "PVXS manifest"):
                        release.validate_image(IMAGE, release.RC1, SHA)
                    self.assertEqual(run.call_count, 2)
                run.assert_any_call("docker", "run", "--rm", "--entrypoint", "/usr/bin/sha256sum", IMAGE, path)


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.log = self.directory / "commands.jsonl"
        docker = self.directory / "docker"
        docker.write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["TEST_DOCKER_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["image", "inspect"]:
    sys.exit(int(os.environ.get("TEST_INSPECT_RESULT", "0")))
if sys.argv[1] == "compose" and "up" in sys.argv:
    sys.exit(42)
''')
        docker.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.directory) + os.pathsep + os.environ["PATH"],
                        TEST_DOCKER_LOG=str(self.log))

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def pull(self, image, policy="auto", cached=True):
        self.env["TEST_INSPECT_RESULT"] = "0" if cached else "1"
        return subprocess.run(["bash", "-c", 'source "$1"; ensure_test_image "$2" "$3"',
                               "test", str(ROOT / "scripts/image-pull.sh"), image, policy],
                              env=self.env, capture_output=True)

    def test_cached_remote_tag_is_refreshed(self):
        self.assertEqual(self.pull("registry/project:candidate").returncode, 0)
        self.assertEqual(self.commands(), [["pull", "registry/project:candidate"]])

    def test_cached_digest_is_reused(self):
        self.assertEqual(self.pull(IMAGE).returncode, 0)
        self.assertEqual(self.commands(), [["image", "inspect", IMAGE]])

    def test_missing_digest_is_pulled(self):
        self.assertEqual(self.pull(IMAGE, cached=False).returncode, 0)
        self.assertEqual(self.commands(), [["image", "inspect", IMAGE], ["pull", IMAGE]])

    def test_local_override_cannot_silently_pull(self):
        self.assertNotEqual(self.pull("local:build", "never", cached=False).returncode, 0)
        self.assertEqual(self.commands(), [["image", "inspect", "local:build"]])

    def test_invalid_policy_fails_without_docker(self):
        self.assertNotEqual(self.pull("local:build", "invalid").returncode, 0)
        self.assertEqual(self.commands(), [])

    def test_failed_smoke_startup_cleans_only_its_own_unique_project(self):
        self.env.update(COMPOSE_PROJECT_NAME="production", COMPOSE_FILE="production.yml",
                        REDIS_CONTAINER_NAME="production-redis", REDIS_PVXS_IOC_CONTAINER_NAME="production-ioc",
                        REDIS_PVXS_IOC_IMAGE="local:build", REDIS_PVXS_IOC_PULL_POLICY="never")
        projects = []
        for _ in range(2):
            self.log.write_text("")
            result = subprocess.run(["bash", str(ROOT / "scripts/smoke-test.sh")], env=self.env, capture_output=True)
            self.assertEqual(result.returncode, 42, result.stderr.decode())
            commands = [c for c in self.commands() if c[0] == "compose"]
            project = commands[0][2]
            projects.append(project)
            self.assertTrue(project.startswith("smoke-run-"))
            self.assertTrue(any("down" in c for c in commands))
            for command in commands:
                self.assertEqual(command[1:5], ["--project-name", project, "--file", str(ROOT / "tests/smoke.compose.yml")])
                self.assertNotIn("production", command)
        self.assertNotEqual(*projects)


class AccessFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.repository = self.directory / "repository"
        (self.repository / "scripts").mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/access-e2e-test.sh", self.repository / "scripts/access-e2e-test.sh")
        shutil.copytree(ROOT / "tests/fixtures/access-e2e", self.repository / "tests/fixtures/access-e2e")
        self.log = self.directory / "commands.jsonl"
        self.mount = self.directory / "mount.txt"
        docker = self.directory / "docker"
        docker.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["TEST_DOCKER_LOG"], "a") as output:
    output.write(json.dumps(args) + "\\n")
phase = os.environ.get("TEST_FAIL_PHASE", "stopped")
if args[:2] == ["image", "inspect"]:
    sys.exit(23 if phase == "preflight" else 0)
if args[:2] == ["network", "create"]:
    print("owned-network-id")
elif args[0] == "create":
    if "--mount" in args:
        mount = dict(item.split("=", 1) for item in args[args.index("--mount") + 1].split(","))
        folder = Path(mount["source"])
        Path(os.environ["TEST_MOUNT_PATH"]).write_text(str(folder))
        assert mount["target"] == "/config"
        assert folder.stat().st_mode & 0o777 == 0o755
        assert folder.parent.stat().st_mode & 0o777 == 0o700
        for name in ("config.yaml", "access.acf"):
            assert (folder / name).stat().st_mode & 0o777 == 0o644
        print("owned-ioc-id")
    else:
        print("owned-redis-id")
elif args[0] == "start" and args[1] == "owned-ioc-id" and phase == "start":
    sys.exit(43)
elif args[0] == "exec":
    assert args[-2:] == ["redis-cli", "ping"]
    print("PONG")
elif args[0] == "inspect":
    print("false" if args[2] == "{{.State.Running}}" else '{"Running":false,"ExitCode":17,"OOMKilled":false}')
elif args[0] == "logs":
    print("injected IOC startup failure" if args[1] == "owned-ioc-id" else "private Redis ready")
''')
        docker.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.directory) + os.pathsep + os.environ["PATH"],
                        TEST_DOCKER_LOG=str(self.log), TEST_MOUNT_PATH=str(self.mount),
                        REDIS_PVXS_IOC_IMAGE="local:fixture", REDIS_IMAGE="local:redis",
                        IOC_CONTAINER="production-ioc", REDIS_CONTAINER="production-redis", NETWORK="production")

    def run_fixture(self, phase):
        self.env["TEST_FAIL_PHASE"] = phase
        return subprocess.run(["bash", "-c", 'umask 077; exec bash "$1"', "test",
                               str(self.repository / "scripts/access-e2e-test.sh")],
                              env=self.env, text=True, capture_output=True, timeout=10)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_private_access_fixture_mount_is_readable_and_exit_logs_survive(self):
        result = self.run_fixture("stopped")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("IOC exited before SYS:e2e:backend:health", result.stderr)
        self.assertIn("injected IOC startup failure", result.stderr)
        folder = Path(self.mount.read_text())
        self.assertIn("ACF evidence: " + str(folder.parent), result.stdout)
        self.assertEqual(stat.S_IMODE(folder.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder.parent / "ioc.log").stat().st_mode), 0o600)
        state = json.loads((folder.parent / "ioc-state.json").read_text())
        self.assertEqual(state["ExitCode"], 17)
        commands = self.commands()
        self.assertEqual([c for c in commands if c[0] == "rm"],
                         [["rm", "-f", "owned-ioc-id"], ["rm", "-f", "owned-redis-id"]])
        self.assertIn(["network", "rm", "owned-network-id"], commands)
        for command in commands:
            self.assertFalse(any(item in command for item in ("production", "production-ioc", "production-redis", "-p", "--publish")))

    def test_container_start_failure_keeps_original_exit_status_and_cleans_created_ids(self):
        result = self.run_fixture("start")
        self.assertEqual(result.returncode, 43, result.stderr)
        self.assertIn("injected IOC startup failure", result.stderr)
        self.assertIn(["rm", "-f", "owned-ioc-id"], self.commands())
        self.assertIn(["rm", "-f", "owned-redis-id"], self.commands())
        self.assertIn(["network", "rm", "owned-network-id"], self.commands())

    def test_image_preflight_failure_does_not_remove_uncreated_resources(self):
        result = self.run_fixture("preflight")
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(self.commands(), [["image", "inspect", "local:fixture"]])


if __name__ == "__main__":
    unittest.main()
