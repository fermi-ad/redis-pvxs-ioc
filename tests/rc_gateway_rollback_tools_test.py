"""Synthetic ICM rollback evidence. No live images, Docker daemon or PVA peers."""
from contextlib import nullcontext
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import qualification_contract as contract
import rc_gateway_rollback as gateway


def _custom_image():
    return dict(Id=gateway.ICM_ID, RepoTags=[gateway.ICM_TAG], Os="linux", Architecture="amd64",
                Config=dict(Labels={"org.opencontainers.image.revision": gateway.ICM_REVISION}))


def write_gateway_rollback(directory, identity):
    """Create only the supplemental proof under an existing RC fixture."""
    soak = contract.read(directory, "soak/collector.json")
    folder = directory / gateway.DIRECTORY
    folder.mkdir()
    peers = {role: dict(role=role, tcp=port, udp=gateway.DISCOVERY, count=count)
             for role, port, count in (("BASE", 42001, 1352), ("APP", 42002, 1347))}
    sources = gateway._sources(peers)
    revision, catalog = gateway._catalog(sources)
    status = dict(state="ready", pvCount=2699, aliasCount=7, activeRevision=revision, generation=1, lastError="",
                  sources=[dict(name=name, upstream=source[0], server=source[1]) for name, source in sources.items()])
    inputs = gateway._inputs()
    inputs["gateway.yaml"] = catalog
    hashes = {"/fixture/" + name: hashlib.sha256(data).hexdigest() for name, data in inputs.items()}
    hashes["/tmp/discovered.yaml"] = hashes["/fixture/gateway.yaml"]
    for stage in ("saved", *gateway.PHASES):
        (folder / stage).mkdir()
        for name, data in inputs.items():
            (folder / stage / name).write_bytes(data)
    report = dict(identity=identity, custom_image=_custom_image(), peers=peers, discovery=gateway.PUBLISHED,
                  tools_container=soak["tools_container"], redis_container=soak["redis_container"],
                  initial=dict(gets=0, puts=0, mutations=0, control_gets=dict(BASE=0, APP=0)), observations=[])
    value = {gateway.ALIAS: 32, gateway.CANONICAL: 32}
    for index, phase in enumerate(gateway.PHASES):
        candidate = phase == "candidate"
        start = soak["end_mono_ns"] + (20 + index * 10) * 10**9
        rev = identity["revision"] if candidate else gateway.ICM_REVISION
        version = identity["version"] if candidate else "0.9.0"
        labels = {gateway.OWNER: identity["scope"], "org.opencontainers.image.revision": rev}
        info = dict(Id=str(index + 7) * 64, Name="/" + identity["scope"] + "-ioc", RestartCount=0,
            Image=soak["image_id"] if candidate else gateway.ICM_ID, State=dict(Running=True, OOMKilled=False),
            Config=dict(Image=identity["image"] if candidate else gateway.ICM_ID, Labels=labels),
            HostConfig=dict(NetworkMode="container:" + soak["tools_container"], ReadonlyRootfs=True, CapDrop=["ALL"]),
            Args=["--config", "/fixture/config.yaml"],
            Mounts=[dict(Type="bind", Destination="/fixture", RW=False, Source=str(folder / phase))])
        reads = (1, 3, 4)[index]
        record = dict(phase=phase, inspect=info, binary=f"redis-pvxs-ioc {version} ({rev})", hashes=hashes,
            start_mono_ns=start, end_mono_ns=start + 8 * 10**9, proxy=gateway.PUBLISHED,
            aliases=dict(argv=gateway._probe("observe", "--aliases"), result={"passed": "observe"}),
            before=value, after=value,
            put=dict(argv=gateway.PUT, exit_code=1, stderr="RemoteError : access denied"),
            counters=dict(gets=30 * (index + 1), puts=0, mutations=0, control_gets=dict(BASE=reads, APP=reads)))
        if candidate:
            control = gateway.PREFIX + "BASE:CONTROL"
            record["disconnect"] = dict(before=10, stopped_ns=start + 10**9, published_ns=start + 6 * 10**9,
                started_ns=start + 5 * 10**9, received_ns=start + 7 * 10**9,
                base_active=1, app_active=1, app_still_active=1,
                monitors=dict(accepted=2, rejected=0, events=2, waveElements=262144),
                app_before=20, app_published_ns=start + 3 * 10**9, app_received_ns=start + 4 * 10**9,
                app_during=123, restarted=peers["BASE"], after=123,
                failed_get=dict(argv=gateway._probe("get", "--name", control), exit_code=1,
                                stderr="xrm integration fixture: Timeout while GET " + control))
        else:
            record["controls"] = dict(BASE=10, APP=20) if phase == "before" else dict(BASE=123, APP=123)
        report["observations"].append(record)
        (folder / (phase + "-status.json")).write_bytes(gateway._json(status))
    (folder / "report.json").write_bytes(gateway._json(report))


class GatewayRollbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.identity = dict(version=contract.RC1, revision="a" * 40, image=contract.IMAGE_REPOSITORY + "@sha256:" + "b" * 64,
                             scope="qualification-100-2-aaaaaaaaaaaa", run_id=100, run_attempt=2, platform="linux/amd64")
        (self.root / "soak").mkdir()
        soak = dict(self.identity, image_id="sha256:" + "f" * 64, ioc_container="1" * 64, redis_container="2" * 64,
                    tools_container="3" * 64, network_internal=True, end_mono_ns=86400 * 10**9)
        (self.root / "soak/collector.json").write_bytes(gateway._json(soak))
        write_gateway_rollback(self.root, self.identity)
        self.folder = self.root / gateway.DIRECTORY
        self.report = contract.read(self.folder, "report.json")

    def rejected(self, mutate):
        report = copy.deepcopy(self.report)
        mutate(report)
        (self.folder / "report.json").write_bytes(gateway._json(report))
        with self.assertRaises(ValueError):
            gateway.verify(self.root, self.identity)

    def test_valid(self):
        # Computed by the C++ xrm-proxy serializer with these fixed peer ports.
        self.assertIn(b"revision: xrm-127.0.0.1-fe452200f6f1736e\n",
                      (self.folder / "saved/gateway.yaml").read_bytes())
        gateway.verify(self.root, self.identity)

    def test_installed_pin_is_required_without_pulling(self):
        with patch.object(gateway.subprocess, "run") as run:
            for info in (_custom_image(), dict(_custom_image(), Id="sha256:" + "0" * 64), None):
                run.return_value = SimpleNamespace(returncode=int(info is None), stdout=json.dumps([info]))
                if info == _custom_image():
                    self.assertEqual(info, gateway.preflight())
                else:
                    with self.assertRaises(ValueError):
                        gateway.preflight()
                run.assert_called_once_with(["docker", "image", "inspect", gateway.ICM_TAG],
                                            capture_output=True, timeout=15)
                run.reset_mock()

    def test_wrong_scope_baseline_or_sequence(self):
        self.rejected(lambda r: r["identity"].update(run_attempt=1))
        self.rejected(lambda r: r.update(tools_container="4" * 64))
        self.rejected(lambda r: r["custom_image"].update(Architecture="arm64"))
        self.rejected(lambda r: r["custom_image"]["Config"].update(Labels={}))
        self.rejected(lambda r: r["observations"].pop())
        self.rejected(lambda r: r["observations"].reverse())
        self.rejected(lambda r: r["observations"][1].update(start_mono_ns=r["observations"][0]["start_mono_ns"]))
        self.rejected(lambda r: r["observations"][1]["inspect"]["Config"].update(Image="candidate:latest"))
        self.rejected(lambda r: r["observations"][1]["inspect"].update(Image="sha256:" + "1" * 64))
        self.rejected(lambda r: r["observations"][2]["inspect"].update(Image=contract.BASELINE_DIGEST))
        self.rejected(lambda r: r["observations"][2]["inspect"].update(Id=r["observations"][0]["inspect"]["Id"]))
        self.rejected(lambda r: r["observations"][0]["inspect"]["HostConfig"].update(NetworkMode="host"))
        self.rejected(lambda r: r["observations"][1]["inspect"]["Mounts"][0].update(RW=True))

    def test_alias_denial_and_peer_counters_are_mandatory(self):
        for index in range(3):
            self.rejected(lambda r: r["observations"][index]["before"].pop(gateway.ALIAS))
            self.rejected(lambda r: r["observations"][index]["after"].update({gateway.CANONICAL: 99}))
            self.rejected(lambda r: r["observations"][index].update(aliases={}))
            self.rejected(lambda r: r["observations"][index]["put"].update(exit_code=0))
            self.rejected(lambda r: r["observations"][index]["put"].update(stderr="Timeout"))
            self.rejected(lambda r: r["observations"][index]["put"]["argv"].__setitem__(-2, gateway.CANONICAL))
            self.rejected(lambda r: r["observations"][index]["counters"].update(mutations=1))
            self.rejected(lambda r: r["observations"][index]["counters"].update(gets=0))

    def test_native_disconnect_and_fresh_recovery(self):
        self.rejected(lambda r: r["observations"][1].pop("disconnect"))
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(after=10))
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(app_still_active=0))
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(
            published_ns=r["observations"][1]["disconnect"]["stopped_ns"]))
        self.rejected(lambda r: r["observations"][1]["disconnect"].pop("app_during"))
        self.rejected(lambda r: r["observations"][1]["disconnect"]["restarted"].update(tcp=42003))
        self.rejected(lambda r: r["observations"][1]["disconnect"]["failed_get"].update(exit_code=0))

    def test_app_must_publish_and_deliver_new_data_while_base_is_down(self):
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(app_before=123))
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(app_during=20))
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(
            app_published_ns=r["observations"][1]["disconnect"]["stopped_ns"]))
        self.rejected(lambda r: r["observations"][1]["disconnect"].update(
            app_received_ns=r["observations"][1]["disconnect"]["started_ns"]))
        self.rejected(lambda r: r["observations"][1]["counters"]["control_gets"].update(APP=2))
        self.rejected(lambda r: r["observations"][2]["controls"].update(APP=20))
        self.rejected(lambda r: r["observations"][2]["counters"]["control_gets"].update(BASE=3))

    def test_mismatched_catalog_or_policy(self):
        self.rejected(lambda r: r["observations"][1]["hashes"].pop("/tmp/discovered.yaml"))
        self.rejected(lambda r: r["observations"][2]["hashes"].update({"/fixture/access.acf": "0" * 64}))
        (self.folder / "report.json").write_bytes(gateway._json(self.report))
        for name in ("config.yaml", "access.acf", "compat.json", "gateway.yaml"):
            path = self.folder / "restored" / name
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                gateway.verify(self.root, self.identity)
            path.write_bytes(original)
        status = contract.read(self.folder, "candidate-status.json")
        status["sources"][-1]["upstream"] = "wrong"
        (self.folder / "candidate-status.json").write_bytes(gateway._json(status))
        with self.assertRaises(ValueError):
            gateway.verify(self.root, self.identity)

    def test_phase_failure_removes_only_private_ioc(self):
        scope = Mock()
        collector = SimpleNamespace(scope=scope, identity=self.identity, eventually=lambda probe: probe())
        scope.exec.side_effect = ValueError("fixture failure")
        with self.assertRaisesRegex(ValueError, "fixture failure"):
            gateway._observe(collector, "before", self.folder, {})
        scope.create.assert_called_once_with("ioc", gateway.ICM_ID, ["--config", "/fixture/config.yaml"],
            mounts=[(self.folder / "before", "/fixture", True)], network_container="tools")
        scope.remove.assert_called_once_with("ioc")

    def test_collect_uses_three_new_iocs_and_one_private_peer_pair(self):
        folder = self.root / "replay"
        (folder / "soak").mkdir(parents=True)
        soak = contract.read(self.root, "soak/collector.json")
        soak["end_mono_ns"] = 1
        (folder / "soak/collector.json").write_bytes(gateway._json(soak))
        services = {key: soak[key + "_container"] for key in ("tools", "redis")}
        scope = SimpleNamespace(identity=self.identity, name=self.identity["scope"], network="private",
                                containers=services.copy(), folder=folder)
        collector = SimpleNamespace(scope=scope, identity=self.identity, eventually=lambda probe: probe())
        active = {}
        records = self.report["observations"]
        events = []

        def create(role, reference, args, mounts, network_container):
            self.assertEqual(scope.containers, services)
            self.assertEqual((role, network_container), ("ioc", "tools"))
            active.update(records[len(events)])
            self.assertEqual(reference, active["inspect"]["Config"]["Image"])
            self.assertEqual(mounts, [(folder / gateway.DIRECTORY / active["phase"], "/fixture", True)])
            scope.containers[role] = active["inspect"]["Id"]
            return scope.containers[role]

        def own(container):
            if container in services.values():
                return dict(NetworkSettings=dict(Networks={scope.name: dict(NetworkID="private")}),
                            HostConfig={}, State=dict(Running=True), RestartCount=0)
            self.assertEqual(container, scope.containers["ioc"])
            return active["inspect"]

        def execute(role, path, *args, **kwargs):
            if path == "/bin/cat":
                return (self.folder / "saved/gateway.yaml").read_text().strip()
            if path.endswith("/xrm-proxy"):
                self.assertEqual(args[args.index("--ip") + 1], "127.0.0.1")
                return gateway.PUBLISHED
            if path == "/usr/bin/sha256sum":
                return "\n".join(active["hashes"][name] + "  " + name for name in args)
            if path.endswith("/redis-pvxs-ioc"):
                return active["binary"]
            self.assertEqual((role, path), ("tools", gateway.FIXTURE))
            if args[1] == "status":
                return (self.folder / (active["phase"] + "-status.json")).read_text()
            if args[1] == "observe":
                self.assertIn("--aliases", args)
                return '{"passed":"observe"}'
            return str(values[args[-1]])

        def remove(role):
            self.assertEqual(role, "ioc")
            events.append(scope.containers.pop(role))

        values = {gateway.CANONICAL: 32, gateway.ALIAS: 32, gateway.PREFIX + "BASE:CONTROL": 10,
                  gateway.PREFIX + "APP:CONTROL": 20}
        peer_commands = []

        def fixture(scope, folder, name, args):
            def request(command=None):
                if name == "monitors":
                    return records[1]["disconnect"]["monitors"]
                if command in ("stop", "start", "post CONTROL"):
                    peer_commands.append((name, command))
                if command is None or command == "start":
                    return self.report["peers"][name]
                if command == "stats":
                    return dict(pvs={"WAVEFORM": dict(active=1), "NESTED": dict(active=1)})
                if command == "post CONTROL":
                    values[gateway.PREFIX + name + ":CONTROL"] = 123
                return {}
            return nullcontext(request)

        scope.own, scope.create, scope.exec, scope.remove = own, create, execute, remove
        counts = [self.report["initial"]] + [r["counters"] for r in records]
        failures = [records[0]["put"], records[1]["put"], records[1]["disconnect"]["failed_get"], records[2]["put"]]
        with patch.object(gateway, "preflight", return_value=_custom_image()), \
                patch.object(gateway, "_fixture", side_effect=fixture) as fixtures, \
                patch.object(gateway, "_counters", side_effect=counts), \
                patch.object(gateway, "_failure", side_effect=failures):
            gateway.collect(collector)
        self.assertEqual([call.args[2] for call in fixtures.call_args_list], ["BASE", "APP", "monitors"])
        self.assertEqual(events, [r["inspect"]["Id"] for r in records])
        self.assertEqual(peer_commands, [("BASE", "stop"), ("APP", "post CONTROL"),
                                         ("BASE", "start"), ("BASE", "post CONTROL")])
        self.assertEqual(scope.containers, services)


if __name__ == "__main__":
    unittest.main()
