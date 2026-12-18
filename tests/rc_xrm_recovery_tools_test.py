"""Fail-closed tests of the XRM pulse evidence. No running services required."""
import copy
import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rc_xrm_recovery as xrm


def capture_log(case, endpoint):
    def event(level, name, details):
        return f"xrm-proxy: capture severity={level} event={name} endpoint={endpoint} {details}\n"
    log = ""
    for i, delay in enumerate(xrm.DELAYS[case]):
        reason = "acquisition connect failed: Connection refused" if i else "acquisition peer closed connection (EOF)"
        log += event("ERROR", "disconnect", f'error="{reason}"')
        log += event("INFO", "status", "state=backoff received=2 discardedBytes=262147 localDrops=0")
        log += event("INFO", "retry", f"delay_ms={delay}")
    return log + event("INFO", "recovery", "reason=validated_complete_pulse")


def valid_xrm(identity, phase, case, *, start_mono_ns=100000000000,
              ioc_container="a"*64, capture_container="b"*64):
    """A ten-second single or seventy-second repeated-failure fixture."""
    second = xrm.NS
    cut = start_mono_ns + 2*second
    repeated = case == "repeated"
    restore = cut + (31 if repeated else 0)*second + 10**7
    reconnect = cut + (61 if repeated else 1)*second + 10**8
    ticks = list(range(cut + second//2, reconnect, second//2))
    record = dict(case=case, phase=phase, image=identity["image"], image_id="sha256:" + "f"*64,
                  ioc_container=ioc_container, capture_container=capture_container,
                  ioc_restarts=0, capture_restarts=0, ioc_oom_killed=False, capture_oom_killed=False,
                  start_mono_ns=start_mono_ns, disconnect_mono_ns=cut, restored_mono_ns=restore,
                  connected_mono_ns=reconnect, end_mono_ns=start_mono_ns + (70 if repeated else 10)*second,
                  cut_bytes=262147, processed=4, gaps=0, rejected=0,
                  retry_delays_ms=[1000, 2000, 4000, 8000, 16000, 30000] if repeated else [1000],
                  refused_connections=5 if repeated else 0, unsent_mono_ns=ticks,
                  endpoint="172.18.0.2:4210", restored_endpoint="172.18.0.2:4210", pulses=[])
    for index in range(4):
        generated = (start_mono_ns if index < 2 else reconnect) + (index%2 + 1)*second//2
        sequence = 1 + index + (1 + len(ticks) if index >= 2 else 0)
        digest = hashlib.sha256(xrm.pulse(sequence)).hexdigest()
        record["pulses"].append(dict(sequence=sequence, generated_mono_ns=generated,
                                     received_mono_ns=generated + 10**8, redis_id=f"{100 + index}-0",
                                     redis_sha256=digest, pva_sha256=digest))
    record.update(sequence=record["pulses"][2]["sequence"], received_mono_ns=record["pulses"][2]["received_mono_ns"])
    return record


class RecoveryEvidence(unittest.TestCase):
    identity = {"image": "test.invalid/ioc@sha256:" + "a"*64}

    def check(self, record):
        xrm.validate_xrm(record, self.identity, "early")

    def test_capture_log(self):
        endpoint = "172.18.0.2:4210"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "measured.log"
            for case in ("single", "repeated"):
                log = capture_log(case, endpoint)
                path.write_text(log)
                self.assertEqual(xrm.check_log(path, endpoint), {
                    "retry_delays_ms": xrm.DELAYS[case], "refused_connections": len(xrm.DELAYS[case]) - 1})
                for bad in (log + log, log.replace("262147", "0"), log.replace("4210", "4211"),
                            log.replace("event=retry", "event=status"), log.replace("(EOF)", "")):
                    path.write_text(bad)
                    with self.assertRaises(ValueError):
                        xrm.check_log(path, endpoint)

    def test_fresh_and_boundaries(self):
        for case, limit in (("single", 20), ("repeated", 45)):
            record = valid_xrm(self.identity, "early", case)
            self.check(record)
            deadline = record["restored_mono_ns"] + limit*xrm.NS
            record["end_mono_ns"] = deadline + xrm.NS
            record["pulses"][3].update(generated_mono_ns=deadline + 3, received_mono_ns=deadline + 4)
            record["received_mono_ns"] = record["pulses"][2]["received_mono_ns"] = deadline
            self.check(record)
            record["received_mono_ns"] = record["pulses"][2]["received_mono_ns"] = deadline + 1
            with self.assertRaisesRegex(ValueError, "deadline missed"):
                self.check(record)

    def test_recovery_pipe_wait_uses_restoration_deadline(self):
        for case, arrival_s, limit_s in (("single", 17, 20), ("repeated", 45, 45)):
            record = valid_xrm(self.identity, "early", case)
            restored = record["restored_mono_ns"]
            fresh = record["pulses"][2]
            arrival = restored + arrival_s * xrm.NS
            data = xrm.pulse(fresh["sequence"])
            stream = mock.Mock()
            stream.read1.side_effect = [struct.pack("=Q", arrival), data]
            # The first read for the single fault needs more than 15 seconds.
            # The payload follows the timestamp in a second pipe read.
            times = [fresh["generated_mono_ns"], arrival + xrm.NS]
            with mock.patch.object(xrm, "now", side_effect=times), \
                    mock.patch.object(xrm.select, "select", return_value=([stream], [], [])) as wait:
                received, digest = xrm.monitor_receipt(stream, data, case, restored)
            waits = [call.args[3] for call in wait.call_args_list]
            self.assertGreaterEqual(waits[0], (arrival - times[0]) / xrm.NS)
            self.assertEqual(waits, [(restored + (limit_s + 2) * xrm.NS - t) / xrm.NS for t in times])
            self.assertEqual(received, arrival)
            record.update(received_mono_ns=received, end_mono_ns=arrival + 3*xrm.NS)
            fresh.update(received_mono_ns=received, pva_sha256=digest)
            record["pulses"][3].update(generated_mono_ns=arrival + 2*xrm.NS, received_mono_ns=arrival + 2*xrm.NS + 1)
            self.check(record)

    def test_reject_unproven_recovery(self):
        valid = valid_xrm(self.identity, "early", "repeated")
        for key, value in (("case", "single"), ("phase", "late"), ("image", "latest"), ("image_id", ""),
                           ("ioc_oom_killed", True), ("capture_restarts", 1), ("retry_delays_ms", [1000]),
                           ("restored_mono_ns", valid["connected_mono_ns"] - 1), ("refused_connections", 0),
                           ("unsent_mono_ns", []), ("cut_bytes", 524288), ("gaps", 1), ("processed", 5),
                           ("restored_endpoint", "172.18.0.2:4211"), ("sequence", 2), ("pulses", valid["pulses"][:3])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(dict(valid, **{key: value}))
        for endpoint in ("172.18.0.2:89999", "172.18.0.300:4210", "0.0.0.0:4210"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                self.check(dict(valid, endpoint=endpoint, restored_endpoint=endpoint))
        for key, value in (("sequence", 2), ("generated_mono_ns", valid["restored_mono_ns"] - 1),
                           ("redis_id", "101-0"), ("redis_sha256", "f"*64), ("pva_sha256", "0"*64),
                           ("received_mono_ns", True)):
            record = copy.deepcopy(valid)
            record["pulses"][2][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(record)
        record = copy.deepcopy(valid)
        record["pulses"][2] = record["pulses"][1]
        with self.assertRaises(ValueError):
            self.check(record)


if __name__ == "__main__":
    unittest.main()
