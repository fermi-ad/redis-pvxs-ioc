"""Exercise RC1 timing orchestration and cross-check synthetic evidence."""
import copy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import qualification_contract as contract
import rc_timing


NS = 10**9
START = 10000 * NS
IDENTITY = dict(version="1.0.0-rc.1", revision="a" * 40, platform="linux/amd64",
                image=contract.IMAGE_REPOSITORY + "@sha256:" + "b" * 64,
                scope="qualification-100-2-aaaaaaaaaaaa", run_id=100, run_attempt=2)
POLICY = dict(version=IDENTITY["version"], timing=dict(startup_clients=[16, 32, 64], trials_per_count=20,
              startup_seconds=5, redis_seconds=20, xrm_seconds=20, xrm_repeated_seconds=45))


def _report(identity, phase, start):
    if phase == "startup":
        from rc_burst_tools_test import valid_bursts
        records = valid_bursts(identity, start + 1)
        end = start + 61 * NS
    else:
        from rc_xrm_recovery_tools_test import valid_xrm
        records = []
        for index, case in enumerate(("single", "repeated")):
            number = (4000 if phase == "early" else 5000) + index * 2
            records.append(valid_xrm(identity, phase, case, start_mono_ns=start + index * 20 * NS + 1,
                                     ioc_container=f"{number:064x}", capture_container=f"{number+1:064x}"))
        end = start + 100 * NS
    return dict(schema=1, identity=identity, phase=phase, records=records, start_mono_ns=start, end_mono_ns=end)


def _write_raw(directory, report):
    if report["phase"] == "startup":
        import rc_burst
        (directory / "bursts").mkdir(exist_ok=True)
        for record in report["records"]:
            path = directory / f"bursts/{record['trial']:02d}-{record['clients']}.json"
            path.write_text(json.dumps({field: record[field] for field in rc_burst.TRANSFER_FIELDS}))
        return
    from rc_xrm_recovery_tools_test import capture_log
    for record in report["records"]:
        folder = directory / f"timing/xrm-{report['phase']}-{record['case']}/log"
        folder.mkdir(exist_ok=True, parents=True)
        text = capture_log(record["case"], record["endpoint"])
        (folder / "measured.log").write_text(text)
        (folder / "capture.log").write_text(text + "simulator stopped\n")


def write_timing(directory, identity, phase, start_mono_ns):
    """Create the fixture shared with the full qualification bundle tests."""
    entry = f"timing/{phase}.json"
    path = directory / entry
    path.parent.mkdir(exist_ok=True)
    report = _report(identity, phase, start_mono_ns)
    _write_raw(directory, report)
    path.write_text(json.dumps(report) + "\n")
    return entry


class TimingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        (self.folder / "ci").mkdir()
        (self.folder / "ci/github-preflight.json").write_text('{"captured_at":"2026-12-24T23:50:00Z"}')
        self.run_info = dict(run_started_at="2026-12-24T23:40:00Z")
        self.manifest = dict(start_mono_ns=START, end_mono_ns=START + 86400 * NS,
                             started_at="2026-12-25T00:00:00Z", image_id="sha256:" + "f" * 64,
                             ioc_container="1" * 64, redis_container="2" * 64, tools_container="3" * 64)
        self.entries = {}
        self.starts = dict(startup=START - 500 * NS, early=START + 1000 * NS, late=START + 84000 * NS)

    def populate(self):
        for phase, start in self.starts.items():
            self.entries[phase] = write_timing(self.folder, IDENTITY, phase, start)

    def verify(self):
        rc_timing.validate_run(self.folder, self.entries, IDENTITY, POLICY, self.manifest, self.run_info)

    def scope(self, phase):
        roles = {"redis": "2" * 64, "tools": "3" * 64}
        if phase != "startup":
            roles["ioc"] = "1" * 64
        return SimpleNamespace(identity=IDENTITY, name=IDENTITY["scope"], folder=self.folder, containers=roles)

    def test_collect_and_verify_three_phases(self):
        for phase, start in self.starts.items():
            scope = self.scope(phase)
            report = _report(IDENTITY, phase, start)
            _write_raw(self.folder, report)
            target = "rc_burst.run_bursts" if phase == "startup" else "rc_xrm_recovery.run_xrm"
            with patch(target, return_value=report["records"]) as run, \
                    patch("rc_timing.time.monotonic_ns", side_effect=[start, report["end_mono_ns"]]):
                self.entries[phase] = rc_timing.collect(scope, IDENTITY, POLICY, phase)
                with self.assertRaises(FileExistsError):
                    rc_timing.collect(scope, IDENTITY, POLICY, phase)
            args = (scope, IDENTITY) if phase == "startup" else (scope, IDENTITY, phase)
            run.assert_called_once_with(*args)
            self.assertEqual(contract.read(self.folder, self.entries[phase]), report)
        self.verify()

    def test_no_collection_with_wrong_identity_or_runtime(self):
        scope = self.scope("startup")
        for altered in (dict(image="candidate:latest"), dict(run_attempt=1), dict(version="0.9.0"),
                        dict(platform="linux/arm64"), dict(revision="short"), dict(scope="foreign")):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                rc_timing.collect(scope, dict(IDENTITY, **altered), POLICY, "startup")
        with self.assertRaises(ValueError):
            rc_timing.collect(scope, IDENTITY, POLICY, "early")
        self.assertFalse((self.folder / "timing").exists())

    def test_failed_collection_retains_partial_evidence(self):
        with patch("rc_burst.run_bursts", return_value=[]), self.assertRaises(ValueError):
            rc_timing.collect(self.scope("startup"), IDENTITY, POLICY, "startup")
        self.assertEqual(contract.read(self.folder, "timing/startup.json")["records"], [])

    def test_exact_policy(self):
        rc_timing.validate_policy(POLICY)
        for key, value in POLICY["timing"].items():
            policy = copy.deepcopy(POLICY)
            policy["timing"][key] = value[:-1] if isinstance(value, list) else value + 1
            with self.subTest(key=key), self.assertRaises(ValueError):
                rc_timing.validate_policy(policy)

    def test_incomplete_or_replayed_phase(self):
        self.populate()
        self.verify()
        missing = self.entries.pop("late")
        with self.assertRaises(ValueError):
            self.verify()
        self.entries["late"] = self.entries["early"]
        with self.assertRaises(ValueError):
            self.verify()
        self.entries["late"] = missing
        (self.folder / missing).unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_phase_window(self):
        self.populate()
        for phase, offset in (("startup", -601), ("startup", -60), ("early", -1), ("early", 3501),
                              ("late", 82799), ("late", 86301)):
            write_timing(self.folder, IDENTITY, phase, START + offset * NS)
            with self.subTest(phase=phase, offset=offset), self.assertRaisesRegex(ValueError, "window"):
                self.verify()
            write_timing(self.folder, IDENTITY, phase, self.starts[phase])

    def test_mismatched_capture_log(self):
        self.populate()
        folder = self.folder / "timing/xrm-late-repeated/log"
        measured = folder / "measured.log"
        measured.write_text(measured.read_text().replace("delay_ms=30000", "delay_ms=2000"))
        with self.assertRaisesRegex(ValueError, "capture log"):
            self.verify()
        (folder / "capture.log").write_bytes(measured.read_bytes())
        with self.assertRaises(ValueError):
            self.verify()

    def test_mismatched_client_report(self):
        self.populate()
        name = "bursts/20-64.json"
        transfer = contract.read(self.folder, name)
        transfer["next_values"][-1] -= 1
        (self.folder / name).write_text(json.dumps(transfer))
        with self.assertRaisesRegex(ValueError, "PVA client report"):
            self.verify()

    def test_last_monitor_deadline(self):
        self.populate()
        entry = self.entries["startup"]
        report = contract.read(self.folder, entry)
        trial = report["records"][-1]
        deadline = trial["first_publish_ns"] + 5 * NS
        trial["first_received_ns"][-1] = deadline
        trial["next_publish_ns"] = deadline + 1000
        trial["next_received_ns"] = [deadline + 2000 + i for i in range(trial["clients"])]
        trial["end_mono_ns"] = deadline + 3000
        report["end_mono_ns"] = deadline + 4000
        _write_raw(self.folder, report)
        (self.folder / entry).write_text(json.dumps(report))
        self.verify()
        trial["first_received_ns"][-1] += 1
        _write_raw(self.folder, report)
        (self.folder / entry).write_text(json.dumps(report))
        with self.assertRaises(ValueError):
            self.verify()

    def test_reject_changed_measurements(self):
        self.populate()
        early = contract.read(self.folder, self.entries["early"])
        changes = [
            ("startup", lambda r: r["identity"].update(revision="d" * 40)),
            ("startup", lambda r: r["identity"].update(run_attempt=3)),
            ("startup", lambda r: r["records"].pop()),
            ("startup", lambda r: r["records"][0].update(listen_drops=1)),
            ("startup", lambda r: r["records"][0].update(listen_overflows=1)),
            ("startup", lambda r: r["records"][0].update(ioc_container=self.manifest["ioc_container"])),
            ("early", lambda r: r.update(end_mono_ns=r["records"][1]["end_mono_ns"] - 1)),
            ("early", lambda r: r["records"].reverse()),
            ("late", lambda r: r["records"].pop()),
            ("late", lambda r: r["records"][0].update(image_id="sha256:" + "a" * 64)),
            ("late", lambda r: r["records"][1].update(capture_container=early["records"][0]["ioc_container"])),
        ]
        for index, (phase, change) in enumerate(changes):
            entry = self.entries[phase]
            report = contract.read(self.folder, entry)
            change(report)
            (self.folder / entry).write_text(json.dumps(report))
            with self.subTest(phase=phase, index=index), self.assertRaises(ValueError):
                self.verify()
            write_timing(self.folder, IDENTITY, phase, self.starts[phase])


if __name__ == "__main__":
    unittest.main()
