"""Read-only GitHub evidence acquisition with bounded private extraction."""
import json
import datetime as dt
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import tempfile
import time

import qualification_contract as contract

from qualification_contract import (MAX_BUNDLE_BYTES, REPOSITORY, extract_archive,
                                    integer, parse_json, require, validate_run)


def download(endpoint, output, limit=MAX_BUNDLE_BYTES, binary=False):
    require(not output.exists(), "download output already exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    argv = ["gh", "api", endpoint]
    if binary:
        argv += ["--header", "Accept: application/octet-stream"]
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    deadline, count = time.monotonic() + 60, 0
    try:
        with selectors.DefaultSelector() as selector, output.open("xb") as stream:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                require(time.monotonic() < deadline, "evidence download timed out")
                if not selector.select(min(1, max(0, deadline - time.monotonic()))):
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                count += len(chunk)
                require(count <= limit, "evidence download exceeds bound")
                stream.write(chunk)
        require(process.wait(timeout=max(0.1, deadline - time.monotonic())) == 0, "GitHub evidence download failed")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()


def api(endpoint):
    with tempfile.TemporaryDirectory(prefix="qualification-api-") as temporary:
        path = Path(temporary) / "response.json"
        download(endpoint, path, 8 * 1024**2)
        return parse_json(path.read_bytes())


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def seal_preflight(directory, proof):
    """Authenticate a closed response set before any qualification collection.

    The collector cannot refresh github.token after a full day. Retain these
    responses for local active verification; promotion re-authenticates live.
    No credentials or arbitrary/offline API input are accepted here.
    """
    baseline = contract.rollback_version(proof["identity"]["version"])
    tag_endpoint = f"repos/{REPOSITORY}/git/ref/tags/v{baseline}"
    responses = {tag_endpoint: api(tag_endpoint)}
    endpoints = contract.snapshot_endpoints(directory, proof, responses[tag_endpoint].get("object"))
    for endpoint in sorted(endpoints - {tag_endpoint}):
        responses[endpoint] = api(endpoint)
    def captured(endpoint):
        require(endpoint in responses, "GitHub endpoint absent from preflight capture")
        return responses[endpoint]
    identity = proof["identity"]
    own = captured(f"repos/{REPOSITORY}/actions/runs/{identity['run_id']}")
    validate_run(own, identity["revision"], "qualify-image.yml", dispatch_only=True, active=True)
    require(own["status"] == "in_progress" and own["id"] == identity["run_id"]
            and own["run_attempt"] == identity["run_attempt"],
            "qualification run attempt changed before collection")
    contract.validate_external_evidence(directory, proof, identity, captured)
    contract.validate_baseline_evidence(directory, proof["rollback"], captured, baseline)
    snapshot = dict(schema=1, identity=identity, captured_at=utc(), responses=responses)
    path = directory / "ci/github-preflight.json"
    require(not path.exists(), "GitHub preflight snapshot already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(snapshot, indent=2, allow_nan=False) + "\n").encode()
    require(len(data) <= contract.MAX_FILE_BYTES, "GitHub preflight snapshot exceeds bound")
    with path.open("xb") as stream:
        stream.write(data)
    proof["github_snapshot"] = dict(path="ci/github-preflight.json", sha256=contract.digest(path))
    contract.sealed_snapshot_api(directory, proof)


def named_artifact(run_info, name, destination):
    run_id, attempt = run_info["id"], run_info["run_attempt"]
    require(isinstance(name, str) and len(name) <= 200, "invalid evidence artifact name")
    response = api(f"repos/{REPOSITORY}/actions/runs/{run_id}/artifacts?per_page=100")
    require(response.get("total_count") == len(response.get("artifacts", [])), "artifact list incomplete")
    selected = [a for a in response["artifacts"] if a.get("name") == name]
    require(len(selected) == 1, "missing or ambiguous named evidence artifact")
    value = selected[0]
    require(value.get("expired") is False and value.get("workflow_run", {}).get("id") == run_id
            and value["workflow_run"].get("head_sha") == run_info["head_sha"], "artifact source mismatch or expired")
    integer(value.get("size_in_bytes"), "artifact size", 1, MAX_BUNDLE_BYTES)
    artifact_id = integer(value.get("id"), "artifact ID", 1)
    with tempfile.TemporaryDirectory(prefix="qualification-artifact-") as temporary:
        archive = Path(temporary) / "artifact.zip"
        download(f"repos/{REPOSITORY}/actions/artifacts/{artifact_id}/zip", archive)
        if value.get("digest") is not None:
            require(value["digest"] == "sha256:" + contract.digest(archive),
                    "evidence artifact digest mismatch")
        extract_archive(archive, destination)
    return dict(id=artifact_id, name=value["name"], size_in_bytes=value["size_in_bytes"],
                digest=value.get("digest"), expired=value["expired"], workflow_run=value["workflow_run"])


def artifact(run_info, kind, destination):
    return named_artifact(run_info, f"release-{kind}-{run_info['id']}-{run_info['run_attempt']}", destination)


def retained_run(run_id, revision, workflow, destination, dispatch_only=False, *,
                 published_baseline=False):
    run_info = api(f"repos/{REPOSITORY}/actions/runs/{integer(run_id, 'run ID', 1)}")
    validate_run(run_info, revision, workflow, dispatch_only=dispatch_only,
                 published_baseline=published_baseline)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(run_info, indent=2) + "\n")
    return run_info


def retained_ci(kind, run_id, revision, directory):
    run_path, job_path = directory / (kind + "-run.json"), directory / (kind + "-jobs.json")
    workflow = "native.yml" if kind == "native" else "ci-image.yml"
    run_info = retained_run(run_id, revision, workflow, run_path)
    jobs = api(f"repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{run_info['run_attempt']}/jobs?per_page=100")
    require(jobs.get("total_count") == len(jobs.get("jobs", [])), "CI job list incomplete")
    job_path.write_text(json.dumps(jobs, indent=2) + "\n")
    logs, artifacts = {}, {}
    for job in jobs["jobs"]:
        if kind == "native" and job.get("name") in contract.NATIVE_EVIDENCE:
            path = directory / ("job-" + str(integer(job["id"], "job ID", 1)) + ".log")
            artifact_path = directory / ("job-" + str(job["id"]) + "-artifact.json")
            name = contract.native_evidence_name(job["name"], run_info["id"], run_info["run_attempt"])
            with tempfile.TemporaryDirectory(prefix="qualification-native-") as temporary:
                extracted = Path(temporary) / "evidence"
                metadata = named_artifact(run_info, name, extracted)
                source = extracted / "native-qualification.log"
                require(source.is_file() and not source.is_symlink()
                        and source.stat().st_size <= contract.MAX_FILE_BYTES,
                        "missing or oversized native qualification log")
                require({item.relative_to(extracted).as_posix() for item in extracted.rglob("*") if item.is_file()}
                        == {"native-qualification.log"}, "native qualification artifact has extra files")
                shutil.copyfile(source, path)
            artifact_path.write_text(json.dumps(metadata, indent=2) + "\n")
            logs[job["name"]] = "ci/" + path.name
            artifacts[job["name"]] = "ci/" + artifact_path.name
    return dict(run="ci/" + run_path.name, jobs="ci/" + job_path.name, logs=logs, artifacts=artifacts)
