"""Test startup evidence and the bounded private Redis/PVA startup client."""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import qualification_contract as contract
import rc_burst

IDENTITY = dict(scope="qualification-100-2-aaaaaaaaaaaa", revision="a" * 40,
                version="1.0.0-rc.1", image=contract.IMAGE_REPOSITORY + "@sha256:" + "b" * 64)


def valid_bursts(identity, start_mono_ns=1):
    """Deterministic synthetic input for evidence rejection tests only."""
    records = []
    for trial in range(1, 21):
        for clients in (16, 32, 64):
            number = len(records)
            start = start_mono_ns + number * 10**9
            value = trial * 1000 + clients
            counters = dict(ListenDrops=0, ListenOverflows=0)
            records.append(dict(
                image=identity["image"], image_id="sha256:" + "f" * 64, scope=identity["scope"],
                ioc_container=f"{number + 1000:064x}", redis_container=f"{number + 2000:064x}",
                tools_container=f"{number + 3000:064x}", clients=clients, trial=trial,
                start_mono_ns=start, end_mono_ns=start + 900000000,
                first_publish_ns=start + 100000000, next_publish_ns=start + 500000000,
                first_received_ns=[start + 200000000 + i for i in range(clients)],
                next_received_ns=[start + 600000000 + i for i in range(clients)],
                first_value=value, next_value=value + 1,
                first_values=[value] * clients, next_values=[value + 1] * clients,
                listener_backlog=32, listen_drops=0, listen_overflows=0,
                counters_before=counters.copy(), counters_after=counters.copy()))
    return records


def exercise_client(ioc, client, clients=16):
    """Use only the loopback Redis started by run-with-redis.py."""
    redis_port = int(os.environ["REDIS_PVXS_TEST_REDIS_PORT"])

    def client_info():
        with socket.create_connection(("127.0.0.1", redis_port), timeout=1) as redis:
            redis.sendall(b"INFO clients\r\n")
            with redis.makefile("rb") as response:
                header = response.readline(64)
                contract.require(header.startswith(b"$"), "private Redis rejected INFO clients")
                size = contract.integer(int(header[1:]), "Redis INFO length", 1, 65536)
                return response.read(size).decode()

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind(("127.0.0.1", 0))
        udp = listener.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="startup-burst-") as directory:
        folder = Path(directory)
        config, report, log = folder / "config.json", folder / "transfer.json", folder / "ioc.log"
        config.write_text(json.dumps(rc_burst._config("127.0.0.1", redis_port, "127.0.0.1", 0, udp)))
        with log.open("w") as stream:
            server = subprocess.Popen([ioc, "--config", str(config)], stdout=stream, stderr=subprocess.STDOUT)
            try:
                rc_burst._await_reader(client_info)
                args = [client, "127.0.0.1", str(redis_port), f"127.0.0.1:{udp}", str(clients), "1"]
                subprocess.run([*args, str(report)], check=True, timeout=20)
                transfer = contract.read(folder, report.name)
                contract.require(set(transfer) == rc_burst.TRANSFER_FIELDS, "unexpected transfer fields")
                rc_burst._validate_transfer(transfer, 1, clients)
                initial = max(transfer["first_received_ns"]) - transfer["first_publish_ns"]
                print(f"{clients} monitors received both samples. Last initial value arrived after {initial} ns.")
                retry = subprocess.run([*args, str(folder / "repeat.json")], capture_output=True, text=True, timeout=10)
                contract.require(retry.returncode != 0 and "stream must be empty" in retry.stderr,
                                 "client accepted a pre-existing stream")
                contract.require(server.poll() is None, "IOC exited during startup test")
            except Exception:
                print(log.read_text(), file=sys.stderr)
                if report.is_file():
                    print(report.read_text(), file=sys.stderr)
                raise
            finally:
                server.send_signal(signal.SIGTERM)
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.records = valid_bursts(IDENTITY)

    def test_deadline_is_from_publication_for_every_monitor(self):
        trial = self.records[-1]
        trial["first_received_ns"][-1] = trial["first_publish_ns"] + 5_000_000_000
        trial["next_publish_ns"] += 6_000_000_000
        trial["next_received_ns"] = [trial["next_publish_ns"] + 5_000_000_000] * 64
        trial["end_mono_ns"] = max(trial["next_received_ns"]) + 10
        rc_burst.validate_bursts(self.records, IDENTITY)
        for key in ("first_received_ns", "next_received_ns"):
            trial[key][-1] += 1
            with self.subTest(key=key), self.assertRaises(ValueError):
                rc_burst.validate_bursts(self.records, IDENTITY)
            trial[key][-1] -= 1

    def test_exact_trial_sequence_and_fresh_runtime(self):
        with self.assertRaises(ValueError):
            rc_burst.validate_bursts(self.records[:-1], IDENTITY)
        for key, value in (("trial", True), ("error", "failed"), ("clients", 64), ("scope", "other"), ("image", "candidate:latest"),
                           ("image_id", "sha256:" + "a" * 64), ("start_mono_ns", self.records[0]["end_mono_ns"]),
                           ("ioc_container", ""), ("tools_container", self.records[0]["ioc_container"]),
                           ("redis_container", self.records[0]["redis_container"])):
            with self.subTest(key=key), patch.dict(self.records[1], {key: value}), self.assertRaises(ValueError):
                rc_burst.validate_bursts(self.records, IDENTITY)

    def test_initial_zero_stale_and_missing_samples_are_rejected(self):
        item = self.records[0]
        for key, value in (("first_value", 0), ("first_values", [0] * 16),
                           ("next_values", item["first_values"]), ("first_received_ns", []),
                           ("next_received_ns", item["first_received_ns"]), ("next_publish_ns", item["first_publish_ns"]),
                           ("next_values", item["next_values"][:-1]), ("first_received_ns", [True] * 16)):
            with self.subTest(key=key), patch.dict(item, {key: value}), self.assertRaises(ValueError):
                rc_burst.validate_bursts(self.records, IDENTITY)

    def test_recompute_listener_deltas(self):
        item = self.records[0]
        for key, value in (("listener_backlog", 4), ("listen_drops", False), ("listen_overflows", 1),
                           ("counters_before", dict(ListenDrops=1, ListenOverflows=0)),
                           ("counters_after", dict(ListenDrops=0, ListenOverflows=1)), ("counters_after", {})):
            with self.subTest(key=key), patch.dict(item, {key: value}), self.assertRaises(ValueError):
                rc_burst.validate_bursts(self.records, IDENTITY)


class FakeScope:
    """Model only the existing Scope API. No Docker calls."""
    def __init__(self, folder):
        self.folder, self.identity, self.name = folder, IDENTITY, IDENTITY["scope"]
        self.network = "9" * 64
        self.containers = {"redis": "a" * 64, "tools": "b" * 64}
        self.expected = valid_bursts(IDENTITY)
        self.index = -1
        self.after = False
        self.failure = None
        self.restart = False
        self.listener_drops = 0

    def stop_fixture_services(self):
        self.remove("tools")
        self.remove("redis")

    def start_fixture_services(self):
        self.index += 1
        if self.index == len(self.expected):
            self.containers = {"redis": "c" * 64, "tools": "d" * 64}
        else:
            self.containers = {key: self.expected[self.index][key + "_container"] for key in ("redis", "tools")}

    def create(self, role, image, arguments, mounts):
        if role != "ioc" or image != IDENTITY["image"] or arguments != ["--config", "/fixture/config.json"]:
            raise AssertionError("unexpected IOC creation")
        if mounts != [(self.folder / "bursts/config.json", "/fixture/config.json", True)]:
            raise AssertionError("unexpected mount")
        self.after = False
        self.containers["ioc"] = self.expected[self.index]["ioc_container"]
        return self.containers["ioc"]

    def own(self, identifier):
        if identifier not in self.containers.values():
            raise AssertionError("unowned container")
        labels = {"org.opencontainers.image." + key: IDENTITY[key] for key in ("version", "revision")}
        return dict(Id=identifier, Config=dict(Image=IDENTITY["image"], Labels=labels),
                    Image="sha256:" + "f" * 64, RestartCount=int(self.after and self.restart),
                    State=dict(Running=True, Paused=False, OOMKilled=False),
                    HostConfig=dict(PortBindings={}, ReadonlyRootfs=True, CapDrop=["ALL"],
                                    Memory=512 * 1024**2, NanoCpus=10**9, PidsLimit=128),
                    NetworkSettings=dict(Networks={self.name: dict(NetworkID=self.network)}))

    def remove(self, role):
        del self.containers[role]

    def exec(self, role, command, *argv, timeout=15):
        if role == "redis" and command == "redis-cli":
            return "# Clients\r\nblocked_clients:1\r\n"
        if role == "ioc" and command == "ss":
            return "LISTEN 0 32 0.0.0.0:5075 0.0.0.0:*"
        if role == "ioc" and command == "cat":
            drops = self.listener_drops if self.after else 0
            return f"TcpExt: Other ListenDrops ListenOverflows\nTcpExt: 22 {drops} 0"
        item = self.expected[self.index]
        if (role, command, *argv[:5]) != ("tools", rc_burst.CLIENT, "redis", "6379", "ioc:5076",
                                         str(item["clients"]), str(item["trial"])):
            raise AssertionError("incorrect burst execution")
        self.after = True
        if self.failure:
            raise self.failure
        report = self.folder / argv[5].removeprefix("/evidence/")
        report.write_text(json.dumps({key: item[key] for key in rc_burst.TRANSFER_FIELDS}))


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="startup-burst-tests-")
        self.addCleanup(temporary.cleanup)
        self.scope = FakeScope(Path(temporary.name))

    def test_all_sixty_trials_restart_all_three_services(self):
        result = rc_burst.run_bursts(self.scope, IDENTITY)
        self.assertEqual(result, self.scope.expected)
        self.assertEqual(self.scope.containers, {"redis": "c" * 64, "tools": "d" * 64})
        with self.assertRaises(FileExistsError):
            rc_burst.run_bursts(self.scope, IDENTITY)

    def test_existing_ioc_is_never_reused_or_removed(self):
        self.scope.containers["ioc"] = "e" * 64
        original = self.scope.containers.copy()
        with self.assertRaises(ValueError):
            rc_burst.run_bursts(self.scope, IDENTITY)
        self.assertEqual(self.scope.containers, original)

    def test_interrupt_preserves_partial_evidence_and_removes_own_ioc(self):
        self.scope.failure = KeyboardInterrupt("interrupted")
        with self.assertRaises(KeyboardInterrupt):
            rc_burst.run_bursts(self.scope, IDENTITY)
        self.assertEqual(set(self.scope.containers), {"redis", "tools"})
        partial = contract.read(self.scope.folder, "bursts/progress.jsonl")
        self.assertEqual(partial["error"], "interrupted")
        self.assertEqual(partial["counters_after"], partial["counters_before"])

    def test_restarted_service_invalidates_transfer(self):
        self.scope.restart = True
        with self.assertRaisesRegex(ValueError, "restarted"):
            rc_burst.run_bursts(self.scope, IDENTITY)
        self.assertNotIn("ioc", self.scope.containers)

    def test_failed_cleanup_stops_trials_and_preserves_ownership(self):
        remove = self.scope.remove

        def refuse_changed_owner(role):
            if role == "ioc":
                raise ValueError("container ownership changed")
            remove(role)

        with patch.object(self.scope, "remove", side_effect=refuse_changed_owner), self.assertRaisesRegex(
                ValueError, "ownership changed"):
            rc_burst.run_bursts(self.scope, IDENTITY)
        partial = contract.read(self.scope.folder, "bursts/progress.jsonl")
        self.assertIn("ownership changed", partial["error"])
        self.assertEqual(self.scope.containers["ioc"], partial["ioc_container"])

    def test_listener_drop_invalidates_complete_transfers(self):
        self.scope.listener_drops = 1
        with self.assertRaisesRegex(ValueError, "ListenDrops"):
            rc_burst.run_bursts(self.scope, IDENTITY)
        self.assertNotIn("ioc", self.scope.containers)

    def test_unavailable_counters_are_never_zero(self):
        for raw in ("", "TcpExt: ListenDrops\nTcpExt: 0", "TcpExt: ListenDrops ListenOverflows\nTcpExt: 0"):
            with self.subTest(raw=raw), patch.object(self.scope, "exec", return_value=raw), self.assertRaises(ValueError):
                rc_burst._counters(self.scope)

    def test_reader_readiness_cannot_pass_before_blocking(self):
        states = iter(["blocked_clients:0", "blocked_clients:1"])
        with patch("rc_burst.time.sleep") as sleep:
            rc_burst._await_reader(lambda: next(states))
        sleep.assert_called_once()
        with patch("rc_burst.time.monotonic", side_effect=[1, 12]), self.assertRaises(ValueError):
            rc_burst._await_reader(lambda: "blocked_clients:0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ioc")
    parser.add_argument("--client")
    args = parser.parse_args()
    if args.ioc or args.client:
        if not args.ioc or not args.client:
            parser.error("--ioc and --client must be supplied together")
        exercise_client(args.ioc, args.client)
    unittest.main(argv=[sys.argv[0]])
