#!/usr/bin/env python3
"""Unrelated backend/alarm edits must preserve cached values and pending puts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser()
    for name in ("ioc", "pvxget", "pvxput"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    redis_port = int(os.environ["REDIS_PVXS_TEST_REDIS_PORT"])

    def command(*fields):
        fields = [item if isinstance(item, bytes) else str(item).encode() for item in fields]
        packet = b"*" + str(len(fields)).encode() + b"\r\n"
        packet += b"".join(b"$" + str(len(item)).encode() + b"\r\n" + item + b"\r\n" for item in fields)
        with socket.create_connection(("127.0.0.1", redis_port), timeout=2) as client:
            client.sendall(packet)
            with client.makefile("rb") as reply:
                def read_reply():
                    header = reply.readline()
                    assert header[:1] != b"-", header
                    if header.startswith(b"$"):
                        return reply.read(int(header[1:]) + 2)[:-2]
                    if header.startswith(b":"):
                        return int(header[1:])
                    if header.startswith(b"*"):
                        return [read_reply() for _ in range(int(header[1:]))]
                    if header.startswith(b"+"):
                        return header[1:-2]
                    raise AssertionError(header)
                return read_reply()

    def publish(base, key, value):
        command("XADD", "{" + base + "}:" + key, "*", "_", struct.pack("=d", value))

    with tempfile.TemporaryDirectory(prefix="redis-pvxs-reload-") as directory:
        directory = Path(directory)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        environment = dict(os.environ, EPICS_PVA_AUTO_ADDR_LIST="NO", EPICS_PVA_ADDR_LIST=f"127.0.0.1:{port}")
        config = dict(
            server=dict(instance="reload", namespace="TEST", interfaces=["127.0.0.1"],
                        tcp_port=port, udp_port=port, auto_beacon=False),
            redis_backends={name: dict(host="127.0.0.1", port=redis_port, base_key="reload-" + name)
                            for name in ("stable", "other")},
            alarms=dict(backend="stable", stream="reload-alarms"), discovery=dict(enabled=False),
            pvs=[dict(name="keep", aliases=["TEST:keepAlias"], type="float64", shape="scalar",
                      read=dict(backend="stable", key="read"), write=dict(backend="stable", key="command"),
                      confirm=dict(backend="stable", key="ack", timeout_ms=10000), initial=-999),
                 dict(name="other", type="float64", shape="scalar", read=dict(backend="other", key="read"))])
        path = directory / "config.json"
        path.write_text(json.dumps(config))
        publish("reload-stable", "read", 4.)
        publish("reload-other", "read", 23.)
        publish("reload-other-next", "read", 42.)
        ioc = pending = None
        with (directory / "ioc.log").open("w") as log:
            try:
                ioc = subprocess.Popen([args.ioc, "--config", str(path)], stdout=log, stderr=subprocess.STDOUT)

                def get(name):
                    result = subprocess.run([args.pvxget, "-w", "1", name], env=environment,
                                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3)
                    if result.returncode:
                        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout)
                    return result.stdout

                def wait_for(predicate, description, timeout=6):
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        if ioc.poll() is not None:
                            raise RuntimeError((directory / "ioc.log").read_text())
                        try:
                            if predicate():
                                return
                        except subprocess.CalledProcessError:
                            pass
                        time.sleep(.02)
                    raise AssertionError(description)

                wait_for(lambda: "value int64_t = 1" in get("SYS:reload:config:generation"), "initial generation")
                assert "value double = 4" in get("TEST:keep")
                assert "value double = 23" in get("TEST:other")
                # Rebuilding the unchanged stable runtime would now lose its last-good value.
                command("DEL", "{reload-stable}:read")
                for generation, value in ((2, 100.), (3, 200.), (4, 300.)):
                    before = command("XLEN", "{reload-stable}:command")
                    pending = subprocess.Popen([args.pvxput, "-w", "12", "TEST:keepAlias", str(value)],
                                               env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    wait_for(lambda: command("XLEN", "{reload-stable}:command") > before, "write dispatched")
                    changed = copy.deepcopy(config)
                    if generation == 2:
                        changed["redis_backends"]["other"]["reader_mode"] = "keyspace"
                    elif generation == 3:
                        changed["redis_backends"]["other"]["base_key"] = "reload-other-next"
                    else:
                        changed["alarms"]["stream"] = "reload-alarms-next"
                    path.write_text(json.dumps(changed))
                    ioc.send_signal(signal.SIGHUP)
                    # The asynchronous executor permits PVA diagnostics while
                    # this operation is still waiting for confirmation.
                    wait_for(lambda: f"value int64_t = {generation}" in get("SYS:reload:config:generation"), "reload committed")
                    assert pending.poll() is None, "reload canceled the unchanged runtime's pending put"
                    publish("reload-stable", "ack", value)
                    output = pending.communicate(timeout=4)[0]
                    assert pending.returncode == 0, output
                    pending = None
                    wait_for(lambda: f"value int64_t = {generation}" in get("SYS:reload:config:generation"), "reload committed")
                    assert "value double = 4" in get("TEST:keep")
                    assert "value double = 4" in get("TEST:keepAlias")
                    assert f"value double = {23 if generation == 2 else 42}" in get("TEST:other")
                    if generation == 2:
                        channel = "__keyspace@0__:{reload-other}:read"
                        wait_for(lambda: command("PUBSUB", "NUMSUB", channel)[1] > 0,
                                 "changed backend uses notification subscription")
                    report = get("SYS:reload:config:reloadStatus")
                    assert 'state string = "committed"' in report, report
                    assert f"recreated uint64_t = {1 if generation in (2, 3) else 0}" in report, report
                    assert f"retained uint64_t = {1 if generation in (2, 3) else 2}" in report, report
                    if generation in (2, 3):
                        assert '"created"' in report and '"retained"' in report, report
                    config = changed
                publish("reload-stable", "read", 9.)
                wait_for(lambda: "value double = 9" in get("TEST:keep"), "reader still receives updates")
                invalid = copy.deepcopy(config)
                invalid["redis_backends"]["other"]["reader_mode"] = "invalid"
                path.write_text(json.dumps(invalid))
                ioc.send_signal(signal.SIGHUP)
                wait_for(lambda: 'state string = "failed"' in get("SYS:reload:config:reloadStatus"),
                         "invalid reader mode rejected")
                assert "value int64_t = 4" in get("SYS:reload:config:generation")
                publish("reload-other-next", "read", 43.)
                wait_for(lambda: "value double = 43" in get("TEST:other"), "old generation survives rejection")

                # Repeatedly resolve and read the retained alias while the
                # other PV's alias changes. Do not retry a failed alias GET.
                wait_for(lambda: "value double = 9" in get("TEST:keepAlias"), "updated alias")
                started = threading.Event()
                finished = threading.Event()

                def read_retained():
                    count = 0
                    while not finished.is_set():
                        output = get("TEST:keepAlias")
                        assert "value double = 9" in output, output
                        count += 1
                        started.set()
                    return count

                with ThreadPoolExecutor(max_workers=1) as pool:
                    reads = pool.submit(read_retained)
                    try:
                        if not started.wait(4):
                            reads.result(timeout=1)
                            raise AssertionError("retained alias reader did not start")
                        for generation in range(5, 10):
                            alias = f"TEST:otherAlias{generation}"
                            config["pvs"][1]["aliases"] = [alias]
                            path.write_text(json.dumps(config))
                            ioc.send_signal(signal.SIGHUP)
                            wait_for(lambda: f"value int64_t = {generation}" in get("SYS:reload:config:generation"),
                                     "alias reload committed")
                            assert "value double = 43" in get(alias)
                            assert "value double = 9" in get("TEST:keep")
                            if reads.done():
                                reads.result()
                    finally:
                        finished.set()
                    count = reads.result()
                    assert count >= 5, count
                    print(f"{count} consecutive retained alias reads across five alias changes")
                print("reader-mode, backend and alarm reloads preserve unchanged cached values, alias puts and readers")
            except Exception as error:
                print((directory / "ioc.log").read_text(), file=sys.stderr)
                if isinstance(error, subprocess.CalledProcessError):
                    print(error.output, file=sys.stderr)
                raise
            finally:
                stop(pending)
                stop(ioc)


if __name__ == "__main__":
    main()
