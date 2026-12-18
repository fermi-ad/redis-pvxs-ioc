"""Measure XRM recovery in the isolated RC runtime and verify the pulse evidence.

The tools container runs the TCP simulator and one PVA monitor on the same
CLOCK_MONOTONIC timeline. Only the candidate image runs capture and the IOC.
"""
import argparse
import contextlib
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import runpy
import secrets
import select
import socket
import struct
import subprocess
import time

import qualification_contract as contract

WORK = "/opt/redis-pvxs-ioc"
NS = 10**9
PULSE_BYTES = 524288
CUT_BYTES = 262147  # Within an ADC sample, well after the 32-byte ES header.
LIMITS = {"single": 20, "repeated": 45}
DELAYS = {"single": [1000], "repeated": [1000, 2000, 4000, 8000, 16000, 30000]}


def pulse(sequence):
    """16,383 distinct sample-major frames of 16 packed little-endian int16s."""
    header = struct.pack("<8I", *([0xaa55f154] * 4), *([sequence, sequence + 12345] * 2))
    # Deterministic bytes allow independent replay of every channel and sample.
    return header + hashlib.shake_128(header).digest(PULSE_BYTES - len(header))


def validate_pulses(record):
    case = record.get("case")
    contract.require(isinstance(case, str) and case in LIMITS, "unknown XRM fault")
    delays = record.get("retry_delays_ms")
    contract.require(delays == DELAYS[case] and all(type(d) is int for d in delays),
                     "XRM retry delay sequence differs")
    contract.integer(record.get("refused_connections"), "XRM refused connections", len(delays)-1, len(delays)-1)
    contract.integer(record.get("cut_bytes"), "XRM partial pulse", CUT_BYTES, CUT_BYTES)
    contract.integer(record.get("processed"), "XRM demux pulse count", 4, 4)
    for field in ("gaps", "rejected"):
        contract.integer(record.get(field), "XRM demux " + field, 0, 0)
    contract.require(record.get("endpoint") == record.get("restored_endpoint") and
                     isinstance(record.get("endpoint"), str) and
                     re.fullmatch(r"[0-9.]+:[1-9][0-9]{0,4}", record["endpoint"]),
                     "XRM recovery endpoint changed")
    address, port = record["endpoint"].split(":")
    ip = ipaddress.IPv4Address(address)
    contract.require(not (ip.is_multicast or ip.is_unspecified) and int(port) <= 65535,
                     "invalid XRM endpoint")
    frames = record.get("pulses")
    contract.require(isinstance(frames, list) and len(frames) == 4 and all(isinstance(f, dict) for f in frames),
                     "expected two baseline and two new XRM pulses")
    previous = contract.integer(record.get("start_mono_ns"), "XRM start", 1)
    last_id = (0, 0)
    sequence = contract.integer(frames[0].get("sequence"), "initial XRM pulse", 1, 2**31)
    for index, frame in enumerate(frames):
        if index == 2:
            cut = contract.integer(record.get("disconnect_mono_ns"), "XRM disconnect", previous + 1)
            restored = contract.integer(record.get("restored_mono_ns"), "XRM restoration", cut + 1)
            connected = contract.integer(record.get("connected_mono_ns"), "XRM reconnect", restored + 1)
            # Restore immediately after the final retry starts. Include the
            # backoff in full, allowing up to one second to observe its log.
            contract.require(restored - cut >= sum(delays[:-1]) * 10**6 and
                             connected - cut >= sum(delays) * 10**6 and
                             connected - restored >= (delays[-1] - 1000) * 10**6,
                             "XRM retry delay excluded from recovery")
            ticks = record.get("unsent_mono_ns")
            contract.require(isinstance(ticks, list) and 0 < len(ticks) <= 1024, "missing XRM outage input")
            previous = cut
            for tick in ticks:
                previous = contract.integer(tick, "XRM outage input", previous + 1, min(connected, previous + NS))
            contract.require(connected - previous <= NS, "XRM outage input interrupted")
            previous = connected
            sequence += 1 + len(ticks)  # Truncated pulse and changing disconnected input.
        contract.integer(frame.get("sequence"), "XRM pulse sequence", sequence, sequence)
        expected = hashlib.sha256(pulse(sequence)).hexdigest()
        contract.require(frame.get("redis_sha256") == expected == frame.get("pva_sha256"),
                         "XRM pulse bytes differ between simulator, Redis and PVA")
        cursor = frame.get("redis_id")
        contract.require(isinstance(cursor, str) and re.fullmatch(r"[1-9][0-9]{0,19}-(0|[1-9][0-9]{0,19})", cursor),
                         "missing XRM Redis stream ID")
        current_id = tuple(map(int, cursor.split("-")))
        contract.require(current_id > last_id, "duplicate or reordered XRM stream ID")
        last_id = current_id
        generated = contract.integer(frame.get("generated_mono_ns"), "XRM pulse generation", previous + 1)
        previous = contract.integer(frame.get("received_mono_ns"), "XRM PVA receipt", generated + 1)
        if index == 2:
            contract.integer(record.get("sequence"), "XRM recovery sequence", sequence, sequence)
            contract.integer(record.get("received_mono_ns"), "XRM recovery time", previous, previous)
            contract.require(previous - restored <= LIMITS[case] * NS, "XRM " + case + " recovery deadline missed")
        sequence += 1
    contract.integer(record.get("end_mono_ns"), "XRM end", previous + 1)


def validate_xrm(result, identity, phase):
    contract.require(isinstance(result, dict) and phase in ("early", "late") and result.get("phase") == phase
                     and result.get("image") == identity["image"], "XRM qualification identity mismatch")
    image_id = result.get("image_id")
    contract.require(isinstance(image_id, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id),
                     "missing XRM image ID")
    for role in ("ioc", "capture"):
        container = result.get(role + "_container")
        contract.require(isinstance(container, str) and contract.CONTAINER_ID.fullmatch(container),
                         "missing XRM " + role + " container")
        contract.integer(result.get(role + "_restarts"), "XRM " + role + " restarts", 0, 0)
        contract.require(result.get(role + "_oom_killed") is False, "XRM " + role + " out of memory")
    contract.require(result["ioc_container"] != result["capture_container"], "reused XRM container")
    validate_pulses(result)


def configure(folder, device, redis, port, interface="0.0.0.0"):
    """Create a unique stream and expose its complete ES frame as a uint8 array."""
    base = "recover-" + secrets.token_hex(8)
    prefix = "{" + base + "}:"
    raw = prefix + "raw"
    source = dict(stream=raw, checkpoint=prefix + "checkpoint", payload_field="_",
                  format="acq4xx-es-int16-le", layout="sample-major", samples_per_channel=16383,
                  start_id="0-0", retention=8, input_retention=8, timestamp=dict(mode="absent"),
                  channels=[dict(channel=i, raw=prefix + f"counts{i}", volts=prefix + f"volts{i}",
                                 eslo=0.25, eoff=-1) for i in range(1, 17)])
    capture = dict(schema_version=1, source_stream=raw, device=dict(host=device[0], port=device[1]),
                   reconnect=dict(initial_ms=1000, max_ms=30000))
    backend = dict(host=redis[0], port=redis[1])
    demux = dict(schema_version=1, redis=dict(**backend, poll_interval_ms=10), sources=[source])
    ioc = dict(schema_version=1, server=dict(instance="xrm-recovery", namespace="", interfaces=[interface],
                                             tcp_port=port, udp_port=port, auto_beacon=False),
               discovery=dict(enabled=False), redis=dict(**backend, base_key=base),
               pvs=[dict(name="XRM:RECOVERY", type="uint8", shape="array",
                         read=dict(backend="redis", key="raw"), source_time=dict(mode="unavailable"),
                         source_health=dict(required=False, stale_after_ms=0))])
    (folder / "log").mkdir()
    for key, obj in (("ioc", ioc), ("capture", capture), ("demux", demux)):
        (folder / (key + ".json")).write_text(json.dumps(obj) + "\n")
    return [raw, raw + ":capture:lease:v1", source["checkpoint"]] + [
        channel[field] for channel in source["channels"] for field in ("raw", "volts")]


def capture_args(host, folder, manifest):
    return ["--ip", host, "--manifest", str(manifest), "--discovery-port", "15476",
            "--discovery-timeout-ms", "50", "--request-timeout-ms", "50",
            "--capture-config", str(folder / "capture.json"), "--demux-config", str(folder / "demux.json")]


def now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def monitor_receipt(stream, expected, case, restored_mono_ns=None):
    if restored_mono_ns is None:
        deadline = now() + 15 * NS
    else:
        # Allow two seconds to forward the timestamp and payload through
        # the pipe. validate_pulses applies the limit to the PVA receipt.
        deadline = restored_mono_ns + (LIMITS[case] + 2) * NS
    packet = bytearray()
    while len(packet) < 8 + PULSE_BYTES:
        remaining = max(0, deadline - now()) / NS
        contract.require(select.select([stream], [], [], remaining)[0], "XRM monitor timed out")
        chunk = stream.read1(8 + PULSE_BYTES - len(packet))
        contract.require(chunk, "XRM monitor closed before a complete pulse")
        packet.extend(chunk)
    raw = packet[8:]
    contract.require(raw == expected, "stale or corrupt XRM monitor pulse")
    return struct.unpack_from("=Q", packet)[0], hashlib.sha256(raw).hexdigest()


def listen(endpoint):
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(endpoint)
    server.listen(1)
    return server


def check_log(path, endpoint):
    events = [line for line in path.read_text().splitlines() if line.startswith("xrm-proxy: capture ")]
    contract.require(all(" endpoint=" + endpoint + " " in line for line in events), "capture target changed")
    disconnects = [line for line in events if " event=disconnect " in line]
    contract.require(disconnects and "(EOF)" in disconnects[0] and
                     all("acquisition connect failed: Connection refused" in line for line in disconnects[1:]),
                     "missing XRM mid-pulse disconnect or connection failures")
    contract.require(any(" state=backoff " in line and " received=2 " in line and
                         f" discardedBytes={CUT_BYTES} " in line for line in events),
                     "XRM capture did not discard the intended partial pulse")
    contract.require(sum(" event=recovery " in line and "reason=validated_complete_pulse" in line
                         for line in events) == 1, "missing or duplicate XRM pulse recovery")
    delays = [int(line.partition("delay_ms=")[2]) for line in events if " event=retry " in line]
    transitions = [line.partition(" event=")[2].split(" ")[0] for line in events if " event=status " not in line]
    contract.require(transitions == ["disconnect", "retry"] * len(delays) + ["recovery"],
                     "unexpected XRM capture event or event order")
    return dict(retry_delays_ms=delays, refused_connections=len(disconnects)-1)


def match_redis(redis, source, pulses):
    raw = redis.command("XRANGE", source["stream"], "-", "+", "COUNT", 5)
    contract.require(len(raw) == len(pulses), "missing or extra Redis XRM pulses")
    for frame, (stream_id, fields) in zip(pulses, raw):
        contract.require(len(fields) == 2 and fields[0] == b"_", "unexpected XRM stream fields")
        frame.update(redis_id=stream_id.decode(), redis_sha256=hashlib.sha256(fields[1]).hexdigest())
    deadline = now() + 5 * NS
    while now() < deadline:
        processed, gaps, rejected, last = redis.command("HMGET", source["checkpoint"],
                                                       "processed", "gaps", "rejected", "last_id")
        if last == raw[-1][0]:
            return dict(processed=int(processed), gaps=int(gaps), rejected=int(rejected))
        time.sleep(0.05)
    raise ValueError("XRM demux did not process the final raw pulse")


def simulate(folder, case, probe, pva, start_capture=None):
    """Run only on the simulator host. Both sockets use the same private endpoint."""
    config = contract.read(folder, "capture.json")
    demux = contract.read(folder, "demux.json")
    source = demux["sources"][0]
    device = config["device"]
    endpoint = device["host"], device["port"]
    log = folder / "log/capture.log"
    result = dict(case=case, start_mono_ns=now(), pulses=[], unsent_mono_ns=[], cut_bytes=CUT_BYTES)
    sequence = secrets.randbelow(2**30) + 1
    Redis = runpy.run_path(str(Path(__file__).with_name("qualification-traffic.py")))["Redis"]
    with contextlib.ExitStack() as stack:
        redis = Redis(demux["redis"]["host"], port=demux["redis"]["port"])
        stack.callback(redis.close)
        contract.require(redis.command("EXISTS", source["stream"]) == 0, "XRM stream not empty")
        listener = stack.enter_context(listen(endpoint))
        result["endpoint"] = "%s:%s" % listener.getsockname()
        if start_capture:
            start_capture()
        else:
            (folder / "ready").touch(exist_ok=False)
        listener.settimeout(15)
        first = stack.enter_context(listener.accept()[0])
        listener.close()
        monitor = subprocess.Popen([str(probe), "--monitor-raw", pva, "XRM:RECOVERY"], stdout=subprocess.PIPE)
        stack.enter_context(monitor)
        stack.callback(monitor.kill)

        def generate():
            nonlocal sequence
            sequence += 1
            return now(), pulse(sequence)

        def deliver(connection, restored_mono_ns=None):
            generated, data = generate()
            connection.settimeout(3)
            connection.sendall(data)
            arrival, digest = monitor_receipt(monitor.stdout, data, case, restored_mono_ns)
            result["pulses"].append(dict(sequence=sequence, generated_mono_ns=generated,
                                         received_mono_ns=arrival, pva_sha256=digest))

        deliver(first)
        deliver(first)
        first.sendall(generate()[1][:CUT_BYTES])
        result["disconnect_mono_ns"] = now()
        first.shutdown(socket.SHUT_WR)
        first.close()
        # Continue producing changing pulses while the connection is down.
        # With no listening socket the real worker gets ECONNREFUSED.
        if case == "repeated":
            deadline = now() + 42 * NS
            while " delay_ms=30000\n" not in log.read_text():
                contract.require(now() < deadline, "XRM never reached maximum backoff")
                result["unsent_mono_ns"].append(generate()[0])
                time.sleep(0.1)
        # Include the listen call in the measurement. A queued connection
        # cannot start the recovery clock late.
        result["restored_mono_ns"] = now()
        listener = stack.enter_context(listen(endpoint))
        result["restored_endpoint"] = "%s:%s" % listener.getsockname()
        while not select.select([listener], [], [], 0.1)[0]:
            contract.require(now() - result["restored_mono_ns"] <= 50 * NS, "XRM reconnect timed out")
            result["unsent_mono_ns"].append(generate()[0])
        second = stack.enter_context(listener.accept()[0])
        result["connected_mono_ns"] = now()
        deliver(second, result["restored_mono_ns"])
        result.update(sequence=sequence, received_mono_ns=result["pulses"][-1]["received_mono_ns"])
        deliver(second)
        contract.require(monitor.wait(timeout=5) == 0, "XRM PVA monitor failed")
        result.update(match_redis(redis, source, result["pulses"]))
        # Closing the last connection causes an intentional teardown EOF.
        measured = folder / "log/measured.log"
        measured.write_bytes(log.read_bytes())
        result.update(check_log(measured, result["endpoint"]))
        result["end_mono_ns"] = now()
        return result


def private_ip(scope, role):
    networks = scope.own(scope.containers[role])["NetworkSettings"]["Networks"]
    contract.require(len(networks) == 1, "XRM fixture requires one isolated network")
    network = next(iter(networks.values()))
    contract.require(network["NetworkID"] == scope.network, "XRM fixture network mismatch")
    return str(ipaddress.IPv4Address(network["IPAddress"]))


def run_xrm(scope, identity, phase):
    contract.require(phase in ("early", "late"), "unknown XRM timing phase")
    host = private_ip(scope, "tools")
    backend = private_ip(scope, "redis")
    results = []
    for case in LIMITS:
        folder = scope.folder / "timing" / ("xrm-" + phase + "-" + case)
        folder.mkdir()
        keys = configure(folder, (host, 4210), (backend, 6379), 5075)
        fixture = [(folder, "/fixture", True)]
        # Redirect capture to a regular file. A non-root worker may be unable
        # to reopen Docker's stderr FIFO with its private nonblocking flags.
        launch = ('while [ ! -f /fixture/ready ]; do sleep 0.05; done\n'
                  'exec ' + WORK + '/bin/xrm-proxy "$@" 2>/capture-log/capture.log')
        try:
            ioc = scope.create("xrm", identity["image"], ["--config", "/fixture/ioc.json"], mounts=fixture)
            capture = scope.create("capture", identity["image"],
                                   ["-c", launch, "xrm-proxy"] + capture_args(host, Path("/fixture"), "/tmp/gateway.yaml"),
                                   mounts=fixture + [(folder / "log", "/capture-log", False)])
            output = scope.exec("tools", "/usr/bin/python3", WORK + "/scripts/rc_xrm_recovery.py",
                                phase, case, timeout=145)
            result = contract.parse_json(output)
            result.update(phase=phase, image=identity["image"], ioc_container=ioc, capture_container=capture)
            for role, container in (("ioc", ioc), ("capture", capture)):
                info = scope.own(container)
                contract.require(info["Config"]["Image"] == identity["image"] and info["State"]["Running"]
                                 and result.setdefault("image_id", info["Image"]) == info["Image"],
                                 "XRM candidate image changed or stopped")
                result[role + "_restarts"] = info["RestartCount"]
                result[role + "_oom_killed"] = info["State"]["OOMKilled"]
            # Keep a completed trial if the next trial or cleanup fails.
            (folder / "result.json").write_text(json.dumps(result, allow_nan=False) + "\n")
            results.append(result)
        finally:
            for role in ("capture", "xrm"):
                if role in scope.containers:
                    scope.remove(role)
            scope.exec("redis", "redis-cli", "DEL", *keys)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("early", "late"))
    parser.add_argument("case", choices=LIMITS)
    args = parser.parse_args()
    folder = Path("/evidence/timing") / ("xrm-" + args.phase + "-" + args.case)
    print(json.dumps(simulate(folder, args.case, WORK + "/build/xrm_capture_pva_probe", "xrm:5075")))
