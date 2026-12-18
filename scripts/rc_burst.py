"""Run fresh, simultaneous PVA startup trials in the qualification scope."""
import json
import re
import time

from qualification_contract import CONTAINER_ID, immutable_image, integer, read, require

PLAN = [(trial, clients) for trial in range(1, 21) for clients in (16, 32, 64)]
LIMIT_NS = 5_000_000_000
CLIENT = "/opt/redis-pvxs-ioc/build/startup_burst"
COUNTERS = {"ListenDrops": "listen_drops", "ListenOverflows": "listen_overflows"}
ROLES = ("ioc", "redis", "tools")
TRANSFER_FIELDS = {
    "clients", "trial", "start_mono_ns", "end_mono_ns", "first_publish_ns", "next_publish_ns",
    "first_received_ns", "next_received_ns", "first_value", "next_value", "first_values", "next_values",
}
RECORD_FIELDS = TRANSFER_FIELDS | {
    "scope", "image", "image_id", "ioc_container", "redis_container", "tools_container",
    "listener_backlog", "listen_drops", "listen_overflows", "counters_before", "counters_after",
}


def _validate_transfer(record, trial, clients):
    require(integer(record.get("trial"), "startup trial") == trial and
            integer(record.get("clients"), "startup client count") == clients,
            "wrong startup trial or client count")
    start = integer(record.get("start_mono_ns"), "startup start", 1)
    end = integer(record.get("end_mono_ns"), "startup end", start + 1)
    earliest = start
    for step, prefix in enumerate(("first", "next")):
        expected = trial * 1000 + clients + step
        require(integer(record.get(prefix + "_value"), "startup publication") == expected,
                "wrong startup sequence")
        sent = integer(record.get(prefix + "_publish_ns"), "startup publication time", earliest, end)
        times = record.get(prefix + "_received_ns")
        values = record.get(prefix + "_values")
        require(isinstance(times, list) and isinstance(values, list) and len(times) == len(values) == clients,
                "missing startup monitor observations")
        for arrival, value in zip(times, values):
            integer(arrival, "startup reception time", sent, min(sent + LIMIT_NS, end))
            require(integer(value, "startup payload") == expected, "startup payload mismatch")
        earliest = max(times) + 1


def _validate_record(record, identity, trial, clients):
    require(isinstance(record, dict) and set(record) == RECORD_FIELDS, "invalid startup trial fields")
    require(record["image"] == identity["image"] and record["scope"] == identity["scope"],
            "startup runtime identity mismatch")
    require(isinstance(record.get("image_id"), str) and re.fullmatch(r"sha256:[0-9a-f]{64}", record["image_id"]),
            "invalid startup image ID")
    _validate_transfer(record, trial, clients)
    require(integer(record.get("listener_backlog"), "startup listener backlog") == 32,
            "unexpected Linux PVA listener backlog")
    before, after = record.get("counters_before"), record.get("counters_after")
    require(isinstance(before, dict) and isinstance(after, dict), "missing Linux listener counters")
    for name, delta in COUNTERS.items():
        difference = integer(after.get(name), name) - integer(before.get(name), name)
        require(integer(record.get(delta), delta) == difference == 0, "startup listener " + name + " changed")


def validate_bursts(records, identity):
    """Recompute each deadline and require fresh, disjoint runtimes in trial order."""
    immutable_image(identity["image"])
    require(isinstance(records, list) and len(records) == len(PLAN), "need all 60 startup trials")
    seen = set()
    previous = 0
    for record, (trial, clients) in zip(records, PLAN):
        _validate_record(record, identity, trial, clients)
        require(record["image_id"] == records[0]["image_id"], "startup image changed across trials")
        require(record["start_mono_ns"] > previous, "overlapping startup trials")
        previous = record["end_mono_ns"]
        for role in ROLES:
            identifier = record.get(role + "_container")
            require(isinstance(identifier, str) and CONTAINER_ID.fullmatch(identifier) and identifier not in seen,
                    "missing or reused startup container")
            seen.add(identifier)


def _counters(scope):
    rows = [row.split()[1:] for row in scope.exec("ioc", "cat", "/proc/net/netstat").splitlines()
            if row.startswith("TcpExt:")]
    require(len(rows) == 2 and len(rows[0]) == len(rows[1]), "malformed Linux TcpExt counters")
    fields, counts = rows
    require(all(fields.count(name) == 1 for name in COUNTERS), "missing or ambiguous Linux listener counters")
    return {name: integer(int(counts[fields.index(name)]), name) for name in COUNTERS}


def _listener(scope, wait=False):
    deadline = time.monotonic() + (10 if wait else 0)
    while True:
        rows = [line.split() for line in scope.exec("ioc", "ss", "-ltn").splitlines()]
        listeners = [int(row[2]) for row in rows if len(row) >= 4 and row[0] == "LISTEN" and row[3].endswith(":5075")]
        if listeners or time.monotonic() >= deadline:
            require(len(listeners) == 1, "expected one PVA listener on port 5075")
            return listeners[0]
        time.sleep(0.1)


def _await_reader(info):
    # This private Redis has one blocking reader. Writing during IOC setup can
    # turn the first publication into a retained, disconnected startup snapshot.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if "blocked_clients:1" in info().splitlines():
            return
        time.sleep(0.05)
    raise ValueError("startup Redis reader did not block on the empty stream")


def _check_container(scope, role, identity):
    info = scope.own(scope.containers[role])
    state, host = info["State"], info["HostConfig"]
    require(state["Running"] is True and state["Paused"] is False and state["OOMKilled"] is False
            and info["RestartCount"] == 0, "startup service stopped or restarted: " + role)
    networks = info["NetworkSettings"]["Networks"]
    require(len(networks) == 1 and next(iter(networks.values()))["NetworkID"] == scope.network
            and not host.get("PortBindings") and host["ReadonlyRootfs"] is True and host["CapDrop"] == ["ALL"]
            and host["Memory"] > 0 and host["NanoCpus"] > 0 and host["PidsLimit"] > 0,
            "startup service isolation or limits changed: " + role)
    if role == "ioc":
        labels = info["Config"]["Labels"]
        require(info["Config"]["Image"] == identity["image"] and all(
            labels.get("org.opencontainers.image." + key) == identity[key] for key in ("version", "revision")),
            "startup candidate image or revision mismatch")
    return info


def _config(host="redis", port=6379, interface="0.0.0.0", tcp=5075, udp=5076):
    return dict(server=dict(instance="burst", namespace="BURST", interfaces=[interface],
                            tcp_port=tcp, udp_port=udp, auto_beacon=False),
                discovery=dict(enabled=False), redis=dict(host=host, port=port, base_key="startup-burst"),
                pvs=[dict(name="value", type="uint32", shape="scalar", read=dict(key="data"))])


def _measure(scope, identity, trial, clients, record):
    for role in ROLES:
        info = _check_container(scope, role, identity)
        record[role + "_container"] = info["Id"]
        if role == "ioc":
            record.update(image=info["Config"]["Image"], image_id=info["Image"])
    record["listener_backlog"] = _listener(scope, wait=True)
    _await_reader(lambda: scope.exec("redis", "redis-cli", "--raw", "INFO", "clients", timeout=3))
    record["counters_before"] = _counters(scope)
    path = f"bursts/{trial:02d}-{clients}.json"
    try:
        scope.exec("tools", CLIENT, "redis", "6379", "ioc:5076", str(clients), str(trial),
                   "/evidence/" + path, timeout=25)
        transfer = read(scope.folder, path)
        require(isinstance(transfer, dict) and set(transfer) == TRANSFER_FIELDS, "invalid startup transfer fields")
        record.update(transfer)
    finally:
        after = record["counters_after"] = _counters(scope)
        for name, delta in COUNTERS.items():
            record[delta] = after[name] - record["counters_before"][name]
    require(_listener(scope) == record["listener_backlog"], "PVA listener changed during startup")
    for role in ROLES:
        info = _check_container(scope, role, identity)
        require(info["Id"] == record[role + "_container"], "startup service changed during trial")
    _validate_record(record, identity, trial, clients)


def run_bursts(scope, identity):
    """Use the collector's private service lifecycle, including its cleanup journal."""
    immutable_image(identity["image"])
    require(scope.identity == identity and scope.name == identity["scope"] and scope.network
            and set(scope.containers) == {"redis", "tools"}, "unexpected startup scope")
    directory = scope.folder / "bursts"
    directory.mkdir()
    config = directory / "config.json"
    config.write_text(json.dumps(_config(), indent=2) + "\n")
    records = []
    # Preserve completed trials and the last partial record even if collection
    # stops. The client also writes partial arrivals on a missed deadline.
    with (directory / "progress.jsonl").open("x") as journal:
        for trial, clients in PLAN:
            record = dict(scope=scope.name, trial=trial, clients=clients)
            try:
                scope.stop_fixture_services()
                scope.start_fixture_services()
                try:
                    scope.create("ioc", identity["image"], ["--config", "/fixture/config.json"],
                                 mounts=[(config, "/fixture/config.json", True)])
                    _measure(scope, identity, trial, clients, record)
                finally:
                    if "ioc" in scope.containers:
                        scope.remove("ioc")
            except BaseException as error:
                record["error"] = str(error)
                raise
            finally:
                journal.write(json.dumps(record, allow_nan=False) + "\n")
                journal.flush()
            records.append(record)
    # The next phase cannot inherit even the last trial's stream or clients.
    scope.stop_fixture_services()
    scope.start_fixture_services()
    validate_bursts(records, identity)
    return records
