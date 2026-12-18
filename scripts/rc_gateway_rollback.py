"""Exercise the ICM gateway rollback in the qualification workflow's private scope.

The installed ICM build predates the RC. Its local Docker image ID is distinct
from the published 0.9.0 registry digest used by the stock rollback test.
Only the approved workflow creates resources. Verification is offline.
"""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import selectors
import shutil
import subprocess
import time

import qualification_contract as contract
from qualification_contract import integer, require

ICM_TAG = "redis-pvxs-ioc:capture-qualification-298404f261d5"
ICM_ID = "sha256:ac266324b1ba187fc10d788594b2684418a7afe1c483b620abbd4ea55b55ed82"
ICM_REVISION = "298404f261d5f7edff93ec8ad8e802d221b6b9cc"
WORK = "/opt/redis-pvxs-ioc"
FIXTURE = WORK + "/build/xrm_proxy_integration_fixture"
OWNER = "org.fermi-ad.redis-pvxs-ioc.qualification"
DIRECTORY = "gateway-rollback"
PHASES = ("before", "candidate", "restored")
PREFIX = "SL:INST:ICM:XRM:"
ALIAS = PREFIX + "module1:NCHAN"
CANONICAL = PREFIX + "BASE:ACQ2206-097:1:NCHAN"
ENDPOINT = "127.0.0.1:5075"
DISCOVERY = 15076
ALIASES = (
    ("BASE", "ACQ2206-097:0:MODEL", "carrier:MODEL"),
    ("BASE", "ACQ2206-097:0:SERIAL", "carrier:SERIAL"),
    ("BASE", "ACQ2206-097:1:NCHAN", "module1:NCHAN"),
    ("BASE", "ACQ2206-097:2:NCHAN", "module2:NCHAN"),
    ("BASE", "ACQ2206-097:0:WR:TIME_VALID", "timing:WR:TIME_VALID"),
    ("APP", "acq2206_597:SOE_HLD:TAB:Tbl", "application:SOE_HLD:TAB:Tbl"),
    ("APP", "acq2206_597:FMT:TAB:Tbl", "application:FMT:TAB:Tbl"),
)
PUT = ["env", "EPICS_PVA_AUTO_ADDR_LIST=NO", "EPICS_PVA_ADDR_LIST=" + ENDPOINT,
       "EPICS_PVA_NAME_SERVERS=", WORK + "/bin/pvxs/pvxput", "-w", "4", ALIAS, "99"]
PUBLISHED = "xrm-proxy: published 2699 PVs from BASE and APP at 127.0.0.1"


def _pin(image):
    require(image.get("Id") == ICM_ID and ICM_TAG in (image.get("RepoTags") or [])
            and (image.get("Os"), image.get("Architecture")) == ("linux", "amd64")
            and (image.get("Config", {}).get("Labels") or {}).get("org.opencontainers.image.revision") == ICM_REVISION,
            "ICM rollback requires the exact installed Linux amd64 image and revision")


def preflight():
    """Check availability before the 24-hour test. Never pull or rebuild this local image."""
    result = subprocess.run(["docker", "image", "inspect", ICM_TAG], capture_output=True, timeout=15)
    require(result.returncode == 0, "missing installed ICM rollback image " + ICM_TAG)
    image, = contract.parse_json(result.stdout)
    _pin(image)
    return image


def _names(role):
    fixed = ["ENUM", "S64", "WAVEFORM"] if role == "BASE" else ["NESTED"]
    return (fixed + ["IP", "CONTROL", "UNSUPPORTED", "LOST"]
            + [upstream for source, upstream, alias in ALIASES if source == role]
            + ["FILL:" + str(n) for n in range(1340)])


def _sources(peers):
    require(set(peers) == {"BASE", "APP"}, "both ICM fixture peers required")
    expected = {}
    for role, peer in peers.items():
        port = integer(peer.get("tcp"), "fixture port", 1024, 65535)
        names = _names(role)
        require(port not in (4210, 5075) and peer == dict(role=role, tcp=port, udp=DISCOVERY, count=len(names)),
                "wrong ICM native peer inventory")
        for name in names:
            expected[PREFIX + role + ":" + name] = (name, "127.0.0.1:" + str(port))
    require(len(expected) == 2699 and peers["BASE"]["tcp"] != peers["APP"]["tcp"], "invalid ICM inventory")
    return expected


def _json(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()


def _inputs():
    read = dict(asg="ICMREAD", asl=0)
    config = dict(schema_version=1,
        server=dict(instance="xrm-integration", namespace="", interfaces=["127.0.0.1"],
                    tcp_port=5075, udp_port=5075, auto_beacon=False),
        redis=dict(base_key="icm-rollback", host="redis", port=6379),
        discovery=dict(enabled=False),
        access=dict(enabled=True, file="/fixture/access.acf", watch=dict(enabled=False),
                    defaults=dict(pv=read, admin_read=read, admin_write=dict(asg="DEFAULT", asl=0))),
        pva_gateway=dict(file="/fixture/gateway.yaml", watch=dict(enabled=False)))
    aliases = [dict(role=role, upstream=name, aliases=[PREFIX + alias]) for role, name, alias in ALIASES]
    return {"config.yaml": _json(config), "compat.json": _json(dict(schema_version=1, aliases=aliases)),
            "access.acf": b"ASG(DEFAULT) { RULE(0, NONE) }\nASG(ICMREAD) { RULE(0, READ) }\n"}


def _catalog(sources):
    """Expected ordered YAML from xrm-proxy for these fixture names and endpoints only."""
    aliases = {PREFIX + role + ":" + name: PREFIX + alias for role, name, alias in ALIASES}
    lines = []
    for name, (upstream, endpoint) in sorted(sources.items()):
        lines.extend(["  - name: " + name, "    upstream: " + upstream, "    server: " + endpoint])
        if name in aliases:
            lines.extend(["    aliases:", "      - " + aliases[name]])
    # xrm-proxy uses FNV-1a of the unindented YAML sequence as a change ID.
    # The evidence inventory binds the complete files independently by SHA-256.
    change_id = 14695981039346656037
    for byte in "\n".join(line[2:] for line in lines).encode():
        change_id = (change_id ^ byte) * 1099511628211 & 0xffffffffffffffff
    revision = f"xrm-127.0.0.1-{change_id:016x}"
    header = ["schema_version: 1", "revision: " + revision, "pvs:"]
    return revision, ("\n".join(header + lines) + "\n").encode()


@contextmanager
def _fixture(scope, folder, name, args):
    """Use the lifetime of stdin to control the private fixture and monitor."""
    tools = scope.containers["tools"]
    scope.own(tools)
    argv = ["docker", "exec", "-i", tools, *args]
    with (folder / (name + ".log")).open("xb") as log, subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log) as child:
        def request(command=None):
            if command:
                child.stdin.write((command + "\n").encode())
                child.stdin.flush()
            deadline = time.monotonic() + 15
            data = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while not data.endswith(b"\n"):
                    require(selector.select(max(0, deadline - time.monotonic())), "ICM peer response timed out")
                    chunk = os.read(child.stdout.fileno(), 65536)
                    require(chunk and len(data) < 1024**2, "missing or oversized ICM peer response")
                    data.extend(chunk)
            return contract.parse_json(data)

        try:
            yield request
        finally:
            # EOF stops the fixture. A lost docker exec is fatal and the workflow
            # still removes its own tools container through the ownership journal.
            try:
                child.stdin.close()
                require(child.wait(timeout=8) == 0, "ICM fixture shutdown failed: " + name)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)


def _peer(scope, role, folder):
    return _fixture(scope, folder, role, [FIXTURE, "--serve", "--role", role,
                                         "--udp-port", str(DISCOVERY), "--extra", "1340"])


def _probe(mode, *args):
    return [FIXTURE, "--client", mode, "--endpoint", ENDPOINT, "--prefix", PREFIX, *args]


def _failure(scope, role, argv):
    container = scope.containers[role]
    scope.own(container)
    result = subprocess.run(["docker", "exec", container, *argv], timeout=12, capture_output=True, text=True)
    require(result.returncode == 1 and 0 < len(result.stderr) <= 4096 and not result.stdout.strip(),
            "expected an explicit PVA failure for " + argv[-1])
    return dict(argv=argv, exit_code=result.returncode, stderr=result.stderr.strip())


def _interrupt(collector, peers, get, folder):
    base, app = peers["BASE"], peers["APP"]
    control = PREFIX + "BASE:CONTROL"
    app_control = PREFIX + "APP:CONTROL"
    fault = dict(before=get(control), app_before=get(app_control))
    # Load mode keeps one native monitor on each peer until stdin closes.
    with _fixture(collector.scope, folder, "monitors", _probe("load", "--monitors", "2")) as monitors:
        fault["monitors"] = monitors()
        fault["base_active"] = base("stats")["pvs"]["WAVEFORM"]["active"]
        fault["app_active"] = app("stats")["pvs"]["NESTED"]["active"]
        require(base("stop") == {}, "ICM BASE did not stop")
        fault["stopped_ns"] = time.monotonic_ns()
        fault["failed_get"] = _failure(collector.scope, "tools", _probe("get", "--name", control))
        require(app("post CONTROL") == {}, "ICM APP update failed during BASE outage")
        fault["app_published_ns"] = time.monotonic_ns()
        fault["app_during"] = get(app_control)
        fault["app_received_ns"] = time.monotonic_ns()
        fault["app_still_active"] = app("stats")["pvs"]["NESTED"]["active"]
        fault["restarted"] = base("start")
        fault["started_ns"] = time.monotonic_ns()
        require(base("post CONTROL") == {}, "ICM BASE update failed")
        fault["published_ns"] = time.monotonic_ns()
        fault["after"] = collector.eventually(lambda: get(control))
        fault["received_ns"] = time.monotonic_ns()
    return fault


def _counters(peers):
    counters = dict(gets=0, puts=0, mutations=0)
    controls = {}
    for role, peer in peers.items():
        stats = peer("stats")["pvs"]
        require(set(stats) == set(_names(role)), "ICM peer inventory changed")
        controls[role] = stats["CONTROL"]["gets"]
        for fields in stats.values():
            for key in counters:
                counters[key] += integer(fields.get(key), "ICM upstream " + key)
    return dict(counters, control_gets=controls)


def _observe(collector, phase, folder, peers):
    scope = collector.scope
    reference = collector.identity["image"] if phase == "candidate" else ICM_ID
    start = time.monotonic_ns()
    mount = folder / phase
    container = scope.create("ioc", reference, ["--config", "/fixture/config.yaml"],
                             mounts=[(mount, "/fixture", True)], network_container="tools")

    def probe(mode, *args):
        return contract.parse_json(scope.exec("tools", *_probe(mode, *args), timeout=25))

    def get(name):
        return probe("get", "--name", name)

    try:
        status = collector.eventually(lambda: probe("status"))
        (folder / (phase + "-status.json")).write_bytes(_json(status))
        # Use the sidecar in the running image. Compare its independent directed
        # discovery with the saved manifest mounted read-only into that IOC.
        proxy = scope.exec("ioc", WORK + "/bin/xrm-proxy", *_proxy_args("/fixture/compat.json"))
        hashes = scope.exec("ioc", "/usr/bin/sha256sum", *["/fixture/" + name for name in _inputs()],
                            "/fixture/gateway.yaml", "/tmp/discovered.yaml")
        observation = dict(phase=phase, start_mono_ns=start, proxy=proxy,
            hashes={line.split()[1]: line.split()[0] for line in hashes.splitlines()},
            binary=scope.exec("ioc", WORK + "/bin/redis-pvxs-ioc", "--version"),
            aliases=dict(argv=_probe("observe", "--aliases"), result=probe("observe", "--aliases")),
            before={name: get(name) for name in (ALIAS, CANONICAL)})
        observation["put"] = _failure(scope, "ioc", PUT)
        observation["after"] = {name: get(name) for name in (ALIAS, CANONICAL)}
        if phase == "candidate":
            observation["disconnect"] = _interrupt(collector, peers, get, folder)
        else:
            # Keep both peers alive across rollback. Only the gateway restarts.
            observation["controls"] = {role: get(PREFIX + role + ":CONTROL") for role in peers}
        observation["inspect"] = scope.own(container)
    finally:
        scope.remove("ioc")
    observation["counters"] = _counters(peers)
    observation["end_mono_ns"] = time.monotonic_ns()
    return observation


def _proxy_args(aliases):
    return ["--once", "--ip", "127.0.0.1", "--discovery-port", str(DISCOVERY), "--prefix", PREFIX,
            "--manifest", "/tmp/discovered.yaml", "--compat-aliases", aliases,
            "--discovery-timeout-ms", "1000", "--request-timeout-ms", "2500"]


def collect(collector):
    """Run after the stock rollback and producer shutdown, before scope cleanup."""
    scope, identity = collector.scope, collector.identity
    require(scope.identity == identity and scope.name == identity["scope"] and identity["version"] == contract.RC1
            and set(scope.containers) == {"tools", "redis"}, "unexpected private ICM rollback scope")
    contract.immutable_image(identity["image"])
    for role in ("tools", "redis"):
        info = scope.own(scope.containers[role])
        networks = info["NetworkSettings"]["Networks"]
        require(len(networks) == 1 and networks[scope.name]["NetworkID"] == scope.network
                and not info["HostConfig"].get("PortBindings") and info["State"]["Running"] is True
                and info["RestartCount"] == 0, "unexpected ICM rollback service or network")
    folder = scope.folder / DIRECTORY
    folder.mkdir()
    saved = folder / "saved"
    saved.mkdir()
    for name, data in _inputs().items():
        (saved / name).write_bytes(data)
    report = dict(identity=identity, custom_image=preflight(), tools_container=scope.containers["tools"],
                  redis_container=scope.containers["redis"], observations=[])
    with _peer(scope, "BASE", folder) as base, _peer(scope, "APP", folder) as app:
        peers = dict(BASE=base, APP=app)
        report["peers"] = {role: request() for role, request in peers.items()}
        sources = _sources(report["peers"])
        report["discovery"] = scope.exec("tools", WORK + "/build/xrm-proxy",
            *_proxy_args("/evidence/" + DIRECTORY + "/saved/compat.json"))
        catalog = scope.exec("tools", "/bin/cat", "/tmp/discovered.yaml")
        (saved / "gateway.yaml").write_text(catalog + "\n")
        _check_catalog(folder, sources)
        report["initial"] = _counters(peers)
        for phase in PHASES:
            shutil.copytree(saved, folder / phase)
            report["observations"].append(_observe(collector, phase, folder, peers))
            (folder / "report.json").write_bytes(_json(report))
    verify(scope.folder, identity)


def _runtime(observation, identity, soak, seen):
    candidate = observation["phase"] == "candidate"
    revision = identity["revision"] if candidate else ICM_REVISION
    version = identity["version"] if candidate else "0.9.0"
    info = observation.get("inspect", {})
    config, host, state = info.get("Config", {}), info.get("HostConfig", {}), info.get("State", {})
    labels = config.get("Labels") or {}
    container = info.get("Id", "")
    require(contract.CONTAINER_ID.fullmatch(container) and container not in seen
            and info.get("Name") == "/" + identity["scope"] + "-ioc" and labels.get(OWNER) == identity["scope"]
            and labels.get("org.opencontainers.image.revision") == revision
            and config.get("Image") == (identity["image"] if candidate else ICM_ID)
            and info.get("Image") == (soak["image_id"] if candidate else ICM_ID)
            and observation.get("binary") == f"redis-pvxs-ioc {version} ({revision})",
            "ICM rollback container, image or binary mismatch")
    seen.add(container)
    mounts = [mount for mount in info.get("Mounts") or []
              if not (mount.get("Destination") == "/tmp" and mount.get("Type") == "tmpfs")]
    require(state.get("Running") is True and state.get("OOMKilled") is False
            and integer(info.get("RestartCount"), "ICM restart count") == 0
            and host.get("NetworkMode") == "container:" + soak["tools_container"]
            and not host.get("PortBindings") and host.get("ReadonlyRootfs") is True
            and host.get("CapDrop") == ["ALL"] and info.get("Args") == ["--config", "/fixture/config.yaml"]
            and len(mounts) == 1 and mounts[0].get("Type") == "bind" and mounts[0].get("RW") is False
            and mounts[0].get("Destination") == "/fixture"
            and mounts[0].get("Source", "").endswith("/" + DIRECTORY + "/" + observation["phase"]),
            "ICM rollback runtime was not private, healthy and read-only")


def _disconnect(fault, peer, start, end):
    stopped = integer(fault.get("stopped_ns"), "ICM stop", start + 1, end)
    app_sent = integer(fault.get("app_published_ns"), "ICM APP publication", stopped + 1, end)
    app_received = integer(fault.get("app_received_ns"), "ICM APP receipt", app_sent + 1, end)
    started = integer(fault.get("started_ns"), "ICM restart", app_received + 1, end)
    published = integer(fault.get("published_ns"), "ICM fresh publication", started + 1, end)
    integer(fault.get("received_ns"), "ICM receipt", published + 1, end - 1)
    failed = fault.get("failed_get", {})
    target = PREFIX + "BASE:CONTROL"
    for field in ("base_active", "app_active", "app_still_active"):
        integer(fault.get(field), "ICM " + field, 1, 1)
    require(fault.get("monitors") == dict(accepted=2, rejected=0, events=2, waveElements=262144)
            and failed.get("argv") == _probe("get", "--name", target)
            and integer(failed.get("exit_code"), "disconnected GET status") == 1
            and failed.get("stderr", "").endswith(" while GET " + target)
            and any(text in failed["stderr"] for text in ("Timeout", "deadline exceeded", "upstream disconnected"))
            and fault.get("restarted") == peer
            and (fault.get("before"), fault.get("app_before"), fault.get("app_during"),
                 fault.get("after")) == (10, 20, 123, 123),
            "ICM outage, surviving APP traffic or fresh BASE recovery missing")


def _status(folder, phase, sources, revision):
    status = contract.read(folder, phase + "-status.json")
    entries = status.get("sources", [])
    require(integer(status.get("generation"), "ICM gateway generation", 1)
            and status.get("state") == "ready" and status.get("lastError") == ""
            and status.get("pvCount") == len(entries) == 2699 and status.get("aliasCount") == 7
            and status.get("activeRevision") == revision
            and {row["name"]: (row["upstream"], row["server"]) for row in entries} == sources,
            "ICM gateway did not activate the exact saved catalog")


def _check_catalog(folder, sources):
    saved = contract.evidence_path(folder, "saved/gateway.yaml").read_bytes()
    revision, expected = _catalog(sources)
    require(saved == expected, "saved ICM gateway manifest differs from simulated peers")
    return revision, saved


def verify(directory, identity):
    """Bind all three observations to one authenticated RC, soak and private scope."""
    contract.immutable_image(identity.get("image"))
    soak = contract.read(directory, "soak/collector.json")
    folder = directory / DIRECTORY
    report = contract.read(folder, "report.json")
    require(identity.get("version") == contract.RC1 and identity.get("platform") == "linux/amd64"
            and contract.SHA.fullmatch(identity.get("revision", "")) and report.get("identity") == identity
            and all(soak.get(k) == identity[k] for k in ("image", "revision", "run_id", "run_attempt", "scope"))
            and soak.get("network_internal") is True and soak.get("image_id") != ICM_ID
            and re.fullmatch("sha256:[0-9a-f]{64}", soak.get("image_id", ""))
            and all(report.get(key) == soak[key] for key in ("tools_container", "redis_container")),
            "ICM rollback did not use the private RC qualification runtime")
    _pin(report.get("custom_image", {}))
    sources = _sources(report.get("peers", {}))
    controls = dict(BASE=0, APP=0)
    require(report.get("discovery") == PUBLISHED
            and report.get("initial") == dict(gets=0, puts=0, mutations=0, control_gets=controls),
            "ICM discovery missing or executed native operations")
    expected = _inputs()
    revision, expected["gateway.yaml"] = _check_catalog(folder, sources)
    hashes = {"/fixture/" + name: hashlib.sha256(data).hexdigest() for name, data in expected.items()}
    hashes["/tmp/discovered.yaml"] = hashes["/fixture/gateway.yaml"]
    for stage in ("saved", *PHASES):
        for name, data in expected.items():
            require(contract.evidence_path(folder, stage + "/" + name).read_bytes() == data,
                    f"ICM {stage} changed {name}")
    observations = report.get("observations")
    require(isinstance(observations, list) and [o.get("phase") for o in observations] == list(PHASES),
            "ICM rollback requires custom image, candidate and restored custom image in order")
    seen = {soak[key] for key in ("ioc_container", "tools_container", "redis_container")}
    previous = integer(soak.get("end_mono_ns"), "soak end", 1)
    gets = 0
    for observation in observations:
        phase = observation["phase"]
        start = integer(observation.get("start_mono_ns"), "ICM phase start", previous + 1)
        previous = integer(observation.get("end_mono_ns"), "ICM phase end", start + 1)
        _runtime(observation, identity, soak, seen)
        _status(folder, phase, sources, revision)
        require(observation.get("hashes") == hashes and observation.get("proxy") == PUBLISHED,
                "mounted ICM inputs or independently discovered catalog differ")
        put = observation.get("put", {})
        require(observation.get("aliases") == dict(argv=_probe("observe", "--aliases"), result={"passed": "observe"})
                and observation.get("before") == observation.get("after") == {ALIAS: 32, CANONICAL: 32}
                and put.get("argv") == PUT and integer(put.get("exit_code"), "ICM PUT status") == 1
                and "RemoteError" in put.get("stderr", "") and "access denied" in put["stderr"],
                "ICM alias read, denied PUT or unchanged readback missing")
        counters = observation.get("counters", {})
        # Observe compares all seven alias/canonical pairs plus eight native GETs.
        # Four explicit readbacks bracket the denied operation in each phase.
        # Both peers publish 123. Check that the reads reached each distinct
        # upstream CONTROL route before, during and after rollback.
        reads = 2 if phase == "candidate" else 1
        for role in controls:
            controls[role] = integer(counters.get("control_gets", {}).get(role), role + " CONTROL reads",
                                     controls[role] + reads)
        gets = integer(counters.get("gets"), "ICM forwarded reads", gets + 26 + 2 * reads)
        for name in ("puts", "mutations"):
            require(integer(counters.get(name), "ICM upstream " + name) == 0, "denied ICM PUT reached a peer")
        if phase == "candidate":
            _disconnect(observation.get("disconnect", {}), report["peers"]["BASE"], start, previous)
        else:
            expected_controls = dict(BASE=10, APP=20) if phase == "before" else dict(BASE=123, APP=123)
            require(observation.get("controls") == expected_controls, "ICM peer values differ across rollback")
