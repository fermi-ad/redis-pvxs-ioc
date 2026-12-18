#!/usr/bin/env python3
"""Synthetic catalog checks and bounded loopback traffic for the RC workloads.

Use --ioc for the full offline checks. Add --pvxget under run-with-redis.py
with --notify-keyspace-events Kt for the separate runtime checks. The latter
sample the two large Redis catalogs and use a single private Redis endpoint.
"""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time

from discovery_e2e import Receiver, free_port
from xrm_capture_integration import Redis, eventually


# Number of ordinary Redis PVs and logical backends. The gateway manifest is
# additional to the 37 local PVs. XRM has its own server and its own streams.
PROFILES = {"MCH": (9234, 4), "BPM": (3452, 52), "ICM": (37, 1), "XRM": (229, 1)}
GATEWAY_COUNT = 2699
XRM_SAMPLES = 16383  # ADC counts after the event header in the 512 KiB capture profile.
ALIAS_INDICES = tuple(i * (GATEWAY_COUNT - 1) // 6 for i in range(7))
MODES = ("blocking", "keyspace")


def profile(kind, mode, port=1, upstream_port=1):
    count, backend_count = PROFILES[kind]
    backends = {
        f"b{i:02}": dict(host="127.0.0.1", port=port, base_key=f"scale-{kind}-{i:02}",
                        workers=1, readers=1, reader_mode=mode)
        for i in range(backend_count)
    }
    pvs = []
    for i in range(count):
        # Reuse subkeys on different backends to detect incorrect routing.
        pv = dict(name=f"v{i:04}", type="float64", shape="scalar",
                  read=dict(backend=f"b{i % backend_count:02}", key=f"value-{i // backend_count}"))
        if kind == "XRM":
            pv.update(type="int16", shape="array", source_time=dict(
                mode="unix-nanoseconds-v1", field="acquisition_time_ns", valid_field="acquisition_time_valid"))
        pvs.append(pv)
    config = dict(schema_version=1, server=dict(instance=f"scale-{kind}", namespace=f"SCALE:{kind}",
                  interfaces=["127.0.0.1"], tcp_port=0, udp_port=0, auto_beacon=False),
                  discovery=dict(bind_address="127.0.0.1", udp_port=0, max_holdoff_ms=0),
                  access=dict(enabled=True), redis_backends=backends, alarms=dict(backend="b00"), pvs=pvs)
    if kind == "ICM":
        selected = [dict(name=f"gw{i:04}", upstream=f"SIM:v{i:04}", server=f"127.0.0.1:{upstream_port}")
                    for i in range(GATEWAY_COUNT)]
        for i in ALIAS_INDICES:
            selected[i]["aliases"] = [f"LEGACY:gw{i:04}"]
        config["pva_gateway"] = dict(pvs=selected)
    return config


def gateways(config):
    return config.get("pva_gateway", {}).get("pvs", [])


def name(config, pv):
    return config["server"]["namespace"] + ":" + pv["name"]


def write_config(path, config, revision="base"):
    if gateways(config):
        manifest = path.parent / f"gateway-{revision}.json"
        manifest.write_text(json.dumps(dict(schema_version=1, revision=revision, pvs=gateways(config))))
        config = dict(config, pva_gateway=dict(file=manifest.name))
    path.write_text(json.dumps(config))
    return path


def fixture_timeout(seconds):
    # Sanitized native jobs instrument the parser and scan large catalogs at exit.
    # These are process timeouts, independent of the release timing checks.
    return seconds * 2 if os.environ.get("ASAN_OPTIONS") or os.environ.get("UBSAN_OPTIONS") else seconds


def invoke(ioc, *args, valid=True):
    started = time.monotonic()
    result = subprocess.run([ioc, *args, "--json"], capture_output=True, text=True, timeout=fixture_timeout(60))
    print(f"  {args[0]} {' '.join(path.name for path in args[1:])} in {time.monotonic() - started:.3f}s", flush=True)
    if result.returncode != (0 if valid else 1):
        raise AssertionError(f"{args}: exit {result.returncode}\n{result.stdout[-1000:]}\n{result.stderr[-1000:]}")
    return json.loads(result.stdout)


def check_summary(config, result):
    if (result["valid"] is not True or result["schema_version"] != 1 or result["legacy_input"] is not False
            or result["pv_count"] != len(config["pvs"]) or result["gateway_pv_count"] != len(gateways(config))
            or result["rpc_service_count"] != 0):
        raise AssertionError("incorrect configuration counts or schema")
    # The checker appends the policy fingerprint to the final summary line.
    lines = result["summary"].split(" access_fingerprint=", 1)[0].splitlines()
    actual = [line for line in lines if line.startswith(("- ", "backend["))]
    expected = [f"backend[{key}]=127.0.0.1:{backend['port']} base_key={backend['base_key']}"
                for key, backend in config["redis_backends"].items()]
    expected += [f"- gateway {name(config, pv)} <- {pv['upstream']} @ {pv['server']}" for pv in gateways(config)]
    for pv in config["pvs"]:
        route = pv["read"]
        expected.append(f"- {name(config, pv)} [{pv['shape']} {pv['type']}] "
                        f"read={route['backend']}:{route['key']} access=DEFAULT:ASL0")
    if sorted(actual) != sorted(expected):
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        raise AssertionError(f"incorrect routes: missing {missing[:3]}, extra {extra[:3]}")


def check_diff(report, **expected):
    changes = {key: value for key, value in report.items() if value}
    if changes != expected:
        raise AssertionError(f"unexpected diff: {str(changes)[:500]} vs {str(expected)[:500]}")


def offline(ioc, kind, folder):
    started = time.monotonic()
    print(f"Checking {kind} configuration", flush=True)
    paths = {}
    for mode in MODES:
        config = profile(kind, mode)
        paths[mode] = write_config(folder / f"{mode}.json", config)
        check_summary(config, invoke(ioc, "--check-config", paths[mode]))

    blocking = paths["blocking"]
    check_diff(invoke(ioc, "--diff-config", blocking, paths["keyspace"]),
               backend_changes=sorted(config["redis_backends"]),
               replacements=sorted(name(config, pv) for pv in config["pvs"]))

    legacy = profile(kind, "blocking")
    del legacy["schema_version"]
    for backend in legacy["redis_backends"].values():
        del backend["reader_mode"]
    check_diff(invoke(ioc, "--diff-config", write_config(folder / "legacy.json", legacy), blocking))

    # Place faults at the end of each full profile to detect truncated checks.
    last = config["pvs"][-1]
    if kind == "MCH":
        last["name"] = config["pvs"][0]["name"]
        error = "duplicate served PV name"
    elif kind == "BPM":
        last["read"]["backend"] = "b52"
        error = "unknown redis backend"
    elif kind == "XRM":
        last["shape"] = "scalar"
        error = "require a read-only numeric array"
    else:
        owners = []
        for pv in gateways(legacy):
            if "aliases" in pv:
                owners.append(name(legacy, pv))
                del pv["aliases"]
        removed = write_config(folder / "removed.json", legacy, "no-aliases")
        check_diff(invoke(ioc, "--diff-config", blocking, removed),
                   gateway_manifest_changed=True, alias_changes=owners)
        gateways(config)[-1]["aliases"] = [name(config, last)]
        error = "duplicate served PV name"
    invalid = write_config(folder / "invalid.json", config, "invalid")
    rejected = invoke(ioc, "--check-config", invalid, valid=False)
    if rejected["valid"] is not False or error not in rejected["error"]:
        raise AssertionError(f"wrong {kind} rejection: {str(rejected)[:500]}")
    print(f"{kind}: {len(config['pvs'])} Redis PVs, {len(config['redis_backends'])} backends, "
          f"{len(gateways(config))} gateway PVs, both modes and migration checked in "
          f"{time.monotonic() - started:.3f}s", flush=True)


def samples(config):
    """Keep both ends of each large catalog's per-backend range, 13 backends at most."""
    keys = list(config["redis_backends"])
    for offset in range(0, len(keys), 13):
        backends = {key: config["redis_backends"][key] for key in keys[offset:offset + 13]}
        pvs = []
        for key in backends:
            routes = [pv for pv in config["pvs"] if pv["read"]["backend"] == key]
            pvs.extend((routes[0], routes[-1]))
        yield dict(config, pvs=pvs, redis_backends=backends, alarms=dict(backend=keys[offset]))


def check_catalog(config, records):
    expected = {name(config, pv) for pv in config["pvs"] + gateways(config)}
    actual = {key for key, record in records.items() if record["type"] != "pvxs:diagnostic"}
    if actual != expected:
        raise AssertionError(f"catalog mismatch: {sorted(expected ^ actual)[:3]}")
    for pv in config["pvs"] + gateways(config):
        key = name(config, pv)
        record = records[key]
        if "upstream" in pv:
            typename = "pvxs:gateway"
            fields = dict(upstream=pv["upstream"], upstream_server=pv["server"])
        else:
            typename = "epics:nt/NTScalarArray:1.0" if pv["shape"] == "array" else "epics:nt/NTScalar:1.0"
            fields = dict(type=pv["type"], shape=pv["shape"])
        if (record["type"] != typename or sorted(record["aliases"]) != sorted(pv.get("aliases", []))
                or not fields.items() <= record["properties"].items()):
            raise AssertionError(f"catalog metadata or aliases differ for {key}")


def stream_key(config, pv):
    route = pv["read"]
    return "{" + config["redis_backends"][route["backend"]]["base_key"] + "}:" + route["key"]


@contextmanager
def running(ioc, config, redis, mode):
    instance = config["server"]["instance"]
    with tempfile.TemporaryDirectory(prefix="scale-runtime-") as directory:
        folder = Path(directory)
        pva_port = free_port(socket.SOCK_DGRAM)
        config["server"]["udp_port"] = pva_port
        discovery_port = free_port(socket.SOCK_DGRAM)
        while discovery_port == pva_port:
            discovery_port = free_port(socket.SOCK_DGRAM)
        config["discovery"]["udp_port"] = discovery_port
        path = write_config(folder / "config.json", config)
        env = {k: v for k, v in os.environ.items() if not k.startswith("EPICS_PVA")}
        env.update(EPICS_PVA_AUTO_ADDR_LIST="NO", EPICS_PVA_ADDR_LIST=f"127.0.0.1:{pva_port}",
                   EPICS_PVA_NAME_SERVERS="", EPICS_PVAS_AUTO_BEACON_ADDR_LIST="NO")
        log = folder / "ioc.log"
        with closing(Receiver(discovery_port)) as receiver, log.open("w") as output:
            started = time.monotonic()
            process = subprocess.Popen([ioc, "--config", path], stdout=output, stderr=subprocess.STDOUT, env=env)
            try:
                def connect():
                    if process.poll() is not None:
                        raise RuntimeError(f"{instance} exited during startup")
                    return receiver.connect()

                connection = eventually(connect, "catalog connection", timeout=fixture_timeout(30))
                records, identity = receiver.catalog(connection)
                if identity["IOCNAME"] != instance or identity["CONFIG_GENERATION"] != "1":
                    raise AssertionError(f"unexpected {instance} identity or generation")
                check_catalog(config, records)
                channels = ["__keyspace@0__:" + stream_key(config, pv) for pv in config["pvs"]]
                wanted = [int(mode == "keyspace")] * len(channels)
                eventually(lambda: redis.command("PUBSUB", "NUMSUB", *channels)[1::2] == wanted,
                           f"{instance} {mode} subscription counts", timeout=fixture_timeout(10))
                print(f"{instance} {mode}: {len(config['pvs'])} Redis PVs, {len(config['redis_backends'])} backends, "
                      f"{len(gateways(config))} gateway PVs, catalog and subscriptions in "
                      f"{time.monotonic() - started:.3f}s", flush=True)
                yield env, int(identity["PVAS_SERVER_PORT"])
                if process.poll() is not None:
                    raise RuntimeError(f"{instance} exited before shutdown")
            except Exception:
                print(log.read_text()[-2000:], file=sys.stderr)
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=fixture_timeout(20))
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                        raise
            if process.returncode:
                raise RuntimeError(f"{instance} shutdown failed: {log.read_text()[-2000:]}")


def publish(redis, config, sequence):
    expected = {}
    for pv in config["pvs"]:
        value = sequence * 10000 + int(pv["name"][1:])
        key = stream_key(config, pv)
        if pv["shape"] == "array":
            values = [((value + 5 * i) & 0xffff) - 32768 for i in range(XRM_SAMPLES)]
            valid = sequence == 1
            redis.command("XADD", key, "*", "_", struct.pack(f"={XRM_SAMPLES}h", *values),
                          "acquisition_time_ns", 1700000000000000000 + value, "acquisition_time_valid", int(valid))
            fields = {f"value int16_t[] = {{{XRM_SAMPLES}}}{values}",
                      "timeStamp.secondsPastEpoch int64_t = 1700000000",
                      f"timeStamp.nanoseconds int32_t = {value}", f"alarm.severity int32_t = {0 if valid else 3}"}
        else:
            redis.command("XADD", key, "*", "_", struct.pack("=d", value))
            fields = {f"value double = {value}"}
        expected[name(config, pv)] = fields
    return expected


def check_values(text, expected):
    # pvxget completes concurrent GETs in arbitrary order. Match by PV name.
    found = {}
    current = None
    for line in text.splitlines():
        item = line.strip()
        if item in expected:
            if item in found:
                raise AssertionError(f"repeated result for {item}")
            current = found[item] = set()
        elif current is not None:
            current.add(item)
    for key, fields in expected.items():
        missing = fields - found.get(key, set())
        if missing:
            raise AssertionError(f"{key} missing or stale fields {[field[:100] for field in sorted(missing)]}")


def get_values(pvxget, env, expected, batch=32):
    keys = list(expected)
    for offset in range(0, len(keys), batch):
        group = {key: expected[key] for key in keys[offset:offset + batch]}

        def read():
            command = [pvxget, "-w", str(fixture_timeout(3)), "-#", str(XRM_SAMPLES), *group]
            output = subprocess.run(command, env=env, capture_output=True, text=True, timeout=fixture_timeout(6))
            if output.returncode:
                raise AssertionError(output.stderr[-500:])
            check_values(output.stdout, group)
            return True

        eventually(read, "PVA sample", timeout=fixture_timeout(12))


def runtime(args, redis, port, mode):
    started = time.monotonic()
    for kind in ("MCH", "BPM", "XRM"):
        full = profile(kind, mode, port)
        for config in [full] if kind == "XRM" else samples(full):
            with running(args.ioc, config, redis, mode) as (env, _):
                for sequence in (1, 2):
                    get_values(args.pvxget, env, publish(redis, config, sequence))

    # Bring up only the seven simulated upstreams used for forwarded GETs.
    # Verify all 2,699 mappings and all seven alias owners in the wire catalog.
    upstream = profile("ICM", mode, port)
    del upstream["pva_gateway"]
    upstream["server"].update(instance="scale-simulator", namespace="SIM")
    upstream["redis_backends"]["b00"]["base_key"] = "scale-simulator"
    upstream["pvs"] = [dict(name=f"v{i:04}", type="float64", shape="scalar",
                            read=dict(backend="b00", key=f"sim-{i}")) for i in ALIAS_INDICES]
    with running(args.ioc, upstream, redis, mode) as (_, tcp_port):
        config = profile("ICM", mode, port, tcp_port)
        with running(args.ioc, config, redis, mode) as (env, _):
            for sequence in (1, 2):
                get_values(args.pvxget, env, publish(redis, config, sequence))
                values = publish(redis, upstream, sequence)
                forwarded = {}
                for pv in gateways(config):
                    if "aliases" in pv:
                        for key in [name(config, pv), *pv["aliases"]]:
                            forwarded[key] = values[pv["upstream"]]
                get_values(args.pvxget, env, forwarded, batch=7)
    print(f"{mode}: two updates per sampled route and forwarded alias passed in "
          f"{time.monotonic() - started:.3f}s", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ioc", required=True)
    parser.add_argument("--pvxget", help="run loopback traffic under scripts/run-with-redis.py")
    args = parser.parse_args()
    if args.pvxget:
        port = int(os.environ["REDIS_PVXS_TEST_REDIS_PORT"])
        with closing(Redis(port)) as redis:
            for mode in MODES:
                runtime(args, redis, port, mode)
    else:
        with tempfile.TemporaryDirectory(prefix="scale-offline-") as folder:
            for kind in PROFILES:
                offline(args.ioc, kind, Path(folder))


if __name__ == "__main__":
    main()
