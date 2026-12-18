#!/usr/bin/env python3
"""Exercise offline fleet checks using synthetic CLI responses and files."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rc_fleet as fleet


class FleetTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.manifest = self.root / "cases.json"
        self.row = dict(id="case", evidence="matched", source="old.yaml", target="new.yaml",
                        pv_count=1, gateway_pv_count=2, rpc_service_count=0)
        self.old = self.root / self.row["source"]
        self.new = self.root / self.row["target"]
        self.old.write_text("server: {instance: fixture}\n")
        self.new.write_text("schema_version: 1\n" + self.old.read_text())
        self.check = dict(valid=True, schema_version=1, legacy_input=True, pv_count=1,
                          gateway_pv_count=2, rpc_service_count=0, summary="private")
        self.diff = {k: [] for k in fleet.LISTS}
        self.diff.update({k: False for k in fleet.FLAGS})

    @staticmethod
    def result(doc, code=0):
        return subprocess.CompletedProcess([], code, json.dumps(doc).encode(), b"private")

    def evaluate(self, *responses, baseline=False):
        self.manifest.write_text(json.dumps([self.row]))
        args = ["--ioc", "ioc", str(self.manifest)]
        if baseline:
            args.append("--baseline-0.9")
        out = io.StringIO()
        with patch.object(subprocess, "run", side_effect=responses) as run, contextlib.redirect_stdout(out):
            status = fleet.main(args)
        self.assertNotIn("private", out.getvalue())
        profile = json.loads(out.getvalue())["profiles"][0]
        self.assertEqual(status, int(profile["classification"] != "compatible"))
        return profile, [call.args[0] for call in run.call_args_list]

    def pair(self):
        return self.result(self.check), self.result(dict(self.check, legacy_input=False))

    def test_unchanged(self):
        profile, calls = self.evaluate(*self.pair(), self.result(self.diff))
        self.assertEqual(profile["classification"], "compatible")
        self.assertEqual(calls, [["ioc", "--check-config", self.old, "--json"],
                                 ["ioc", "--check-config", self.new, "--json"],
                                 ["ioc", "--diff-config", self.old, self.new, "--json"]])

    def test_incomplete_evidence_never_qualifies(self):
        for field in ("template", "custom"):
            if field == "template":
                self.row["evidence"] = "template"
            else:
                self.row.update(evidence="matched", custom=True)
            profile, _ = self.evaluate(*self.pair(), self.result(self.diff))
            self.assertEqual(profile["classification"], "unverified" if field == "template" else "custom")
        self.row = dict(id="missing", evidence="unavailable")
        profile, calls = self.evaluate()
        self.assertEqual(profile["classification"], "unverified")
        self.assertEqual(calls, [])

    def test_rejected_input_and_failed_checks(self):
        rejected = self.result(dict(valid=False, error="private"), 1)
        profile, calls = self.evaluate(rejected, self.result(self.check))
        self.assertEqual(profile["classification"], "requires migration")
        self.assertEqual(len(calls), 2)
        for replies in ((rejected, rejected), (self.result(self.check), rejected),
                        (self.result(self.check, 1),), (self.result(dict(valid=False)),),
                        (self.result(dict(self.check, pv_count=True)),),
                        (self.result(dict(self.check, pv_count=9)), self.result(self.check), self.result(self.diff)),
                        (*self.pair(), self.result({})), (*self.pair(), rejected),
                        (*self.pair(), self.result(dict(self.diff, unknown=True))),
                        (subprocess.TimeoutExpired("ioc", 5),), (OSError("private"),)):
            profile, _ = self.evaluate(*replies)
            self.assertEqual(profile["classification"], "unverified")

    def test_any_difference_requires_review(self):
        for key in fleet.LISTS + fleet.FLAGS:
            diff = dict(self.diff)
            diff[key] = ["private"] if key in fleet.LISTS else True
            profile, _ = self.evaluate(*self.pair(), self.result(diff))
            self.assertEqual(profile["classification"], "requires migration")
            self.assertEqual(set(profile["changes"]), {key})

    def test_older_format_requires_explicit_option(self):
        del self.check["gateway_pv_count"]
        del self.diff["gateway_manifest_changed"]
        self.row["gateway_pv_count"] = 0
        profile, _ = self.evaluate(*self.pair(), self.result(self.diff))
        self.assertEqual(profile["classification"], "unverified")
        profile, _ = self.evaluate(*self.pair(), self.result(self.diff), baseline=True)
        self.assertEqual(profile["classification"], "compatible")

    def test_reject_identical_or_missing_files(self):
        self.new.write_bytes(self.old.read_bytes())
        self.assertEqual(self.evaluate()[0]["result"], "identical_inputs")
        self.new.unlink()
        self.assertEqual(self.evaluate()[0]["result"], "check_failed")

    def test_manifest_contract(self):
        for rows in ([], [self.row, self.row], [{}], [dict(self.row, source="../outside")],
                     [dict(self.row, source="/outside")], [dict(self.row, evidence="unknown")],
                     [dict(self.row, pv_count=False)], [dict(self.row, typo=True)]):
            self.manifest.write_text(json.dumps(rows))
            with self.assertRaises(ValueError):
                fleet.read_manifest(self.manifest)
        self.manifest.write_text('[{"id":"a","id":"b","evidence":"unavailable"}]')
        with self.assertRaises(ValueError):
            fleet.read_manifest(self.manifest)


if __name__ == "__main__":
    unittest.main()
