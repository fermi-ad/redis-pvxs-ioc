#!/usr/bin/env python3
"""Check the synthetic workload definitions and rejection of bad observations."""
from collections import Counter
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock

import rc_scale_profiles as scale


class ScaleTests(unittest.TestCase):
    def test_catalogs(self):
        for mode in ("blocking", "keyspace"):
            names = set()
            for kind, count, backends in (("MCH", 9234, 4), ("BPM", 3452, 52),
                                          ("ICM", 37, 1), ("XRM", 229, 1)):
                config = scale.profile(kind, mode)
                self.assertEqual(config["server"]["interfaces"], ["127.0.0.1"])
                self.assertEqual(config["discovery"]["bind_address"], "127.0.0.1")
                self.assertTrue(config["access"]["enabled"])
                self.assertEqual(len(config["redis_backends"]), backends)
                for backend in config["redis_backends"].values():
                    self.assertEqual(backend["host"], "127.0.0.1")
                    self.assertEqual(backend["reader_mode"], mode)
                self.assertEqual(len(config["pvs"]), count)
                self.assertEqual(len({scale.stream_key(config, pv) for pv in config["pvs"]}), count)
                for pv in config["pvs"]:
                    self.assertEqual(pv["shape"], "array" if kind == "XRM" else "scalar")
                selected = scale.gateways(config)
                self.assertEqual(len(selected), 2699 if kind == "ICM" else 0)
                self.assertEqual(len({pv["upstream"] for pv in selected}), len(selected))
                self.assertTrue(all(pv["server"] == "127.0.0.1:1" for pv in selected))
                exported = [scale.name(config, pv) for pv in config["pvs"] + selected]
                aliases = [alias for pv in selected for alias in pv.get("aliases", [])]
                self.assertEqual(len(aliases), 7 if kind == "ICM" else 0)
                for key in exported + aliases:
                    self.assertNotIn(key, names)
                    names.add(key)

    def test_samples_cover_every_backend(self):
        for kind, groups in (("MCH", 1), ("BPM", 4)):
            config = scale.profile(kind, "blocking")
            batches = list(scale.samples(config))
            self.assertEqual(len(batches), groups)
            seen = Counter()
            for batch in batches:
                backends = batch["redis_backends"]
                self.assertLessEqual(len(backends), 13)
                self.assertIn(batch["alarms"]["backend"], backends)
                for pv in batch["pvs"]:
                    key = pv["read"]["backend"]
                    self.assertIn(key, backends)
                    seen[key] += 1
            self.assertEqual(seen, {key: 2 for key in config["redis_backends"]})

    def test_manifest_and_wire_alias(self):
        config = scale.profile("ICM", "keyspace")
        with tempfile.TemporaryDirectory() as directory:
            path = scale.write_config(Path(directory) / "ioc.json", config)
            manifest = path.parent / json.loads(path.read_text())["pva_gateway"]["file"]
            self.assertEqual(json.loads(manifest.read_text())["pvs"], scale.gateways(config))
        config["pvs"] = []
        config["pva_gateway"]["pvs"] = [scale.gateways(config)[0]]
        record = dict(type="pvxs:gateway", aliases=["LEGACY:gw0000"],
                      properties=dict(upstream="SIM:v0000", upstream_server="127.0.0.1:1"))
        records = {"SCALE:ICM:gw0000": record}
        scale.check_catalog(config, records)
        wrong_source = dict(record["properties"], upstream="SIM:v0001")
        for invalid in ({}, {"SCALE:ICM:gw0000": dict(record, aliases=["SCALE:ICM:LEGACY:gw0000"])},
                        {"SCALE:ICM:gw0000": dict(record, properties=wrong_source)}):
            with self.assertRaises(AssertionError):
                scale.check_catalog(config, invalid)

    def test_reject_changed_route_even_with_same_count(self):
        config = scale.profile("XRM", "blocking")
        config["pvs"] = config["pvs"][:1]
        result = dict(valid=True, schema_version=1, legacy_input=False, pv_count=1, gateway_pv_count=0,
                      rpc_service_count=0, summary="backend[b00]=127.0.0.1:1 base_key=scale-XRM-00\n"
                      "- SCALE:XRM:v0000 [array int16] read=b00:value-0 access=DEFAULT:ASL0 access_fingerprint=123")
        scale.check_summary(config, result)
        with self.assertRaises(AssertionError):
            scale.check_summary(config, dict(result, summary=result["summary"].replace("value-0", "value-1")))
        with self.assertRaises(AssertionError):
            scale.check_diff(dict(replacements=["SCALE:XRM:v0001"]), replacements=["SCALE:XRM:v0000"])

    def test_check_values_by_name(self):
        expected = {"A": {"value double = 12"}, "B": {"value double = 123"}}
        text = "B\n    value double = 123\nA\n    value double = 12\n"
        scale.check_values(text, expected)
        for invalid in (text + text, text.replace("= 12\n", "= 123\n"), text.split("A")[0]):
            with self.assertRaises(AssertionError):
                scale.check_values(invalid, expected)

    def test_xrm_payload_and_invalid_time(self):
        config = scale.profile("XRM", "blocking")
        config["pvs"] = config["pvs"][-1:]
        redis = Mock()
        expected = scale.publish(redis, config, 2)
        args = redis.command.call_args.args
        self.assertEqual(args[:4], ("XADD", "{scale-XRM-00}:value-228", "*", "_"))
        self.assertEqual(args[5:], ("acquisition_time_ns", 1700000000000020228, "acquisition_time_valid", 0))
        counts = list(struct.unpack("=16383h", args[4]))
        self.assertEqual(counts[:2], [-12540, -12535])
        self.assertEqual(counts[-1], 3834)
        text = (f"SCALE:XRM:v0228\n    value int16_t[] = {{16383}}{counts}\n"
                "    timeStamp.secondsPastEpoch int64_t = 1700000000\n    timeStamp.nanoseconds int32_t = 20228\n"
                "    alarm.severity int32_t = 3\n")
        scale.check_values(text, expected)
        for invalid in (text.replace("= 3", "= 0"), text.replace("= 20228", "= 0"), text.replace("3834]", "0]")):
            with self.assertRaises(AssertionError):
                scale.check_values(invalid, expected)


if __name__ == "__main__":
    unittest.main()
