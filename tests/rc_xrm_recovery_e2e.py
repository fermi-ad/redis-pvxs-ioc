#!/usr/bin/env python3
"""Exercise the RC recovery simulator on loopback under scripts/run-with-redis.py.

The test uses native binaries. It produces no candidate qualification record.
"""
import argparse
import contextlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rc_xrm_recovery as xrm


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            raise
    if process.returncode:
        raise RuntimeError(f"{process.args[0]} exited with {process.returncode}")


def run(case, build, port):
    host = "127.0.0.1"
    with tempfile.TemporaryDirectory(prefix="xrm-recovery-") as directory:
        folder = Path(directory)
        with socket.socket() as device, socket.socket() as pva:
            device.bind((host, 0))
            pva.bind((host, 0))
            pva_port = pva.getsockname()[1]
            xrm.configure(folder, device.getsockname(), (host, port), pva_port, host)
        environment = dict(os.environ, EPICS_PVA_AUTO_ADDR_LIST="NO", EPICS_PVA_NAME_SERVERS="",
                           EPICS_PVA_ADDR_LIST=f"{host}:{pva_port}")
        with contextlib.ExitStack() as stack:
            def start(name, command, log):
                output = stack.enter_context((folder / log).open("w"))
                process = subprocess.Popen([str(build / name), *command], stdout=output, stderr=output,
                                           env=environment)
                stack.callback(stop, process)

            def capture():
                start("xrm-proxy", xrm.capture_args(host, folder, folder / "gateway.yaml"), "log/capture.log")

            try:
                start("redis-pvxs-ioc", ["--config", str(folder / "ioc.json")], "ioc.log")
                result = xrm.simulate(folder, case, build / "xrm_capture_pva_probe",
                                      f"{host}:{pva_port}", start_capture=capture)
                xrm.validate_pulses(result)
                elapsed = (result["received_mono_ns"] - result["restored_mono_ns"]) / xrm.NS
                print(f"loopback {case} recovered after {elapsed:.6f}s including {result['retry_delays_ms'][-1]}ms retry")
            except Exception:
                for path in folder.rglob("*.log"):
                    print(path.read_text()[-8000:], file=sys.stderr)
                raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", required=True, type=Path)
    parser.add_argument("--case", choices=xrm.LIMITS)
    args = parser.parse_args()
    if "REDIS_PVXS_TEST_REDIS_PORT" not in os.environ:
        parser.error("run with scripts/run-with-redis.py --timeout 180 for an isolated Redis")
    for case in [args.case] if args.case else xrm.LIMITS:
        run(case, args.bin_dir.resolve(), int(os.environ["REDIS_PVXS_TEST_REDIS_PORT"]))
