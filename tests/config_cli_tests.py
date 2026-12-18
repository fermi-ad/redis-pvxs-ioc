#!/usr/bin/env python3
"""Exercise strict, compatible offline checking and semantic configuration diffs."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    executable = sys.argv[1]
    base = dict(server=dict(instance="offline", namespace="C"),
                redis=dict(base_key="offline", host="127.0.0.1", port=1),
                pvs=[dict(name="value", type="float64", shape="scalar", read=dict(key="value"), initial=1,
                          aliases=["A:one", "A:two"])])
    with tempfile.TemporaryDirectory(prefix="redis-pvxs-config-") as directory:
        directory = Path(directory)
        old, new = directory / "old.json", directory / "new.json"
        old.write_text(json.dumps(base))

        def invoke(*args, valid=True):
            process = subprocess.run([executable, *map(str, args), "--json"], text=True, capture_output=True, timeout=4)
            assert process.returncode == (0 if valid else 1), process.stdout + process.stderr
            return json.loads(process.stdout)

        def check(value, valid=True):
            new.write_text(value if isinstance(value, str) else json.dumps(value))
            result = invoke("--check-config", new, valid=valid)
            assert result["valid"] == valid
            return result

        def diff(value):
            new.write_text(json.dumps(value))
            return invoke("--diff-config", old, new)

        def unchanged(result):
            assert all(not value for value in result.values()), result

        result = check(base)
        assert result["schema_version"] == 1 and result["legacy_input"] is True and result["pv_count"] == 1
        selected = copy.deepcopy(base)
        selected["pva_gateway"] = dict(pvs=[dict(name="camera", upstream="DEVICE:camera", server="127.0.0.1:15075")])
        checked = check(selected)
        assert checked["pv_count"] == 1 and checked["gateway_pv_count"] == 1
        assert diff(selected)["additions"] == ["C:camera"]
        del selected["pvs"]
        checked = check(selected)
        assert checked["pv_count"] == 0 and checked["gateway_pv_count"] == 1
        manifest_path = directory / "gateway.json"
        manifest_path.write_text(json.dumps(dict(schema_version=1, revision="r1", pvs=[
            dict(name="remote", upstream="DEVICE:remote", server="127.0.0.1:15075", aliases=["LEGACY:remote"])])))
        external = copy.deepcopy(base)
        external["pva_gateway"] = dict(file=str(manifest_path), watch=dict(enabled=True, interval_ms=100, settle_ms=0))
        assert check(external)["gateway_pv_count"] == 1
        report = diff(external)
        assert report["gateway_manifest_changed"] and report["additions"] == ["C:remote"]
        injected = json.loads(manifest_path.read_text())
        injected["pvs"][0]["access"] = dict(asg="WRITE_ANYTHING")
        manifest_path.write_text(json.dumps(injected))
        assert "unknown key" in check(external, False)["error"]
        cached = directory / "last-good.json"
        cached.write_text(json.dumps(dict(schema_version=1, revision="cached", pvs=[
            dict(name="cached", upstream="DEVICE:cached", server="127.0.0.1:15075")])))
        external_cached = copy.deepcopy(external)
        external_cached["pva_gateway"]["cache_file"] = str(cached)
        assert check(external_cached)["gateway_pv_count"] == 1
        manifest_path.unlink()
        assert check(external)["gateway_pv_count"] == 0
        manifest_path.write_text(json.dumps(dict(schema_version=1, revision="r1", pvs=[])))
        assert check(dict(base, access=dict(enabled=True)))["valid"]
        check(dict(base, access=dict(enabled=True, watch=dict(enabled=True))), False)
        versioned = dict(base, schema_version=1)
        assert check(versioned)["legacy_input"] is False
        unchanged(diff(versioned))
        explicit_blocking = copy.deepcopy(base)
        explicit_blocking["redis"]["reader_mode"] = "blocking"
        unchanged(diff(explicit_blocking))
        keyspace = copy.deepcopy(base)
        keyspace["redis"]["reader_mode"] = "keyspace"
        check(keyspace)
        mode_change = diff(keyspace)
        assert mode_change["backend_changes"] == ["default"], mode_change
        assert not mode_change["restart_required"], mode_change
        for mode in ("", "KEYSPACE", "unknown", None, ["keyspace"], {"value": "keyspace"}):
            invalid_mode = copy.deepcopy(base)
            invalid_mode["redis"]["reader_mode"] = mode
            check(invalid_mode, False)
        defaults = dict(write_workers=4, queued_writes_per_pv=16, queued_write_bytes=67108864,
                        max_payload_bytes=33554432, alarm_queue_entries=1024, alarm_state_bytes=67108864)
        unchanged(diff(dict(base, limits=defaults)))
        check(dict(base, limits=defaults))
        assert diff(dict(base, limits=dict(defaults, operation_timeout_ms=2000)))["restart_required"] == ["limits"]
        assert diff(dict(base, limits=dict(defaults, alarm_queue_entries=8)))["restart_required"] == ["limits"]
        assert diff(dict(base, limits=dict(defaults, alarm_state_bytes=8388608)))["restart_required"] == ["limits"]
        check(dict(base, limits=dict(alarm_queue_entries=1, alarm_state_bytes=4096)))
        for invalid in (dict(write_workers=0), dict(queued_writes_per_pv=0), dict(queued_write_bytes=1023),
                        dict(max_payload_bytes=0), dict(operation_timeout_ms=0), dict(unknown=1),
                        dict(alarm_queue_entries=0), dict(alarm_state_bytes=1023),
                        dict(alarm_queue_entries=1, alarm_state_bytes=1024),
                        dict(alarm_queue_entries=8, alarm_state_bytes=4096)):
            check(dict(base, limits=invalid), False)
        reordered = copy.deepcopy(versioned)
        reordered["pvs"][0]["aliases"].reverse()
        unchanged(diff(reordered))
        check(dict(base, schema_version=2), False)
        check(dict(base, unexpected=True), False)
        check('{"server": {"instance":"x", "instance":"y"}}', False)
        assert "recursive" in check('server: &self {instance: *self}', False)["error"]

        for type_name, valid_values, invalid_values in [
            ("int8", [-128, 127], [-129, 128, 300]),
            ("uint8", [0, 255], [-1, 256]),
            ("int16", [-32768, 32767], [-32769, 32768]),
            ("uint16", [0, 65535], [-1, 65536]),
            ("uint64", [0, 18446744073709551615], [-1, 18446744073709551616]),
            ("float32", [1.5], [1e100]),
        ]:
            for initial in valid_values + invalid_values:
                value = copy.deepcopy(base)
                value["pvs"][0].update(type=type_name, initial=initial)
                check(value, initial in valid_values)

        for section, settings in [
            ("redis", dict(workers=0)), ("redis", dict(readers=257)),
            ("redis", dict(port=-1)), ("server", dict(tcp_port=65536)),
            ("redis", dict(unrecognized=1)), ("server", dict(unrecognized=1)),
        ]:
            value = copy.deepcopy(base)
            value[section].update(settings)
            check(value, False)
        for field, value in [
            ("unknown", 1), ("read", dict(key="x", unknown=1)),
            ("metadata", dict(display=dict(low=2, high=1))),
            ("metadata", dict(control=dict(unknown=1))),
            ("alarm", dict(low_alarm=10, high_alarm=1)),
            ("alarm", dict(hysteresis=-1)),
            ("transform", dict(scale=0)), ("transform", dict(scale=1e-320)),
            ("transform", dict(offset=float("inf"))),
            ("initial", float("nan")),
        ]:
            config = copy.deepcopy(base)
            config["pvs"][0][field] = value
            check(config, False)

        # Full unknown/duplicate coverage extends to free-form maps.
        text = json.dumps(base)[:-1] + ',"channelfinder":{"properties":{"tag":"one","tag":"two"}}}'
        error = check(text, False)["error"]
        assert "duplicate" in error or "unique" in error
        changed = copy.deepcopy(base)
        changed["pvs"][0]["metadata"] = dict(description="Changed", control=dict(low=0, high=10, min_step=0.1))
        report = diff(changed)
        assert report["metadata_changes"] == ["C:value"] and not report["replacements"]
        assert not report["restart_required"]
        check(changed)
        # Preserve existing scalar metadata and direct-key backend forms.
        compatible = copy.deepcopy(base)
        compatible["redis"]["base_key"] = ""
        compatible["pvs"][0]["metadata"] = dict(precision=-1)
        check(compatible)

        changed = copy.deepcopy(base)
        changed["pvs"][0]["read"]["key"] = "new-key"
        assert diff(changed)["replacements"] == ["C:value"]
        changed = copy.deepcopy(base)
        changed["pvs"][0]["aliases"] = ["A:new"]
        report = diff(changed)
        assert report["alias_changes"] == ["C:value"] and not report["replacements"]
        changed["pvs"][0]["metadata"] = dict(description="retained metadata and alias change")
        report = diff(changed)
        assert report["metadata_changes"] == ["C:value"] and not report["replacements"]
        changed = copy.deepcopy(base)
        changed["pvs"][0]["name"] = "renamed"
        report = diff(changed)
        assert report["removals"] == ["C:value"] and report["additions"] == ["C:renamed"]

        changed = copy.deepcopy(base)
        changed["redis"]["password"] = "secret-that-must-not-appear"
        report = diff(changed)
        assert report["backend_changes"] == ["default"] and report["replacements"] == ["C:value"]
        assert "secret-that-must-not-appear" not in json.dumps(report)
        assert "secret-that-must-not-appear" not in json.dumps(check(changed))
        # File inputs resolve relative to the config, preserve spaces, support
        # projected-secret symlinks and never expose contents through JSON.
        secret = directory / "password.secret"
        secret.write_bytes(b" secret-that-must-not-appear \r\n")
        alias = directory / "password-link"
        alias.symlink_to(secret.name)
        changed = copy.deepcopy(base)
        changed["redis"]["password_file"] = alias.name
        assert "secret-that-must-not-appear" not in json.dumps(check(changed))
        inline = copy.deepcopy(base)
        inline["redis"]["password"] = " secret-that-must-not-appear "
        old.write_text(json.dumps(inline))
        unchanged(diff(changed))
        conflict = copy.deepcopy(changed)
        conflict["redis"]["password"] = "secret-that-must-not-appear"
        assert "mutually exclusive" in check(conflict, False)["error"]
        # File authentication and source-health probing share the same strict
        # backend parser in both legacy and named-backend configurations.
        user = directory / "user.secret"
        user.write_text("fixture-user\n")
        coupled = copy.deepcopy(changed)
        coupled["redis"]["user_file"] = user.name
        coupled["pvs"][0]["source_health"] = dict(required=False, stale_after_ms=1000)
        for named in (False, True):
            value = copy.deepcopy(coupled)
            backend = value["redis"]
            if named:
                value["redis_backends"] = {"primary": value.pop("redis")}
                value["pvs"][0]["read"]["backend"] = "primary"
            for interval in (0, 100, 60000):
                backend["reader_probe_ms"] = interval
                report = check(value)
                assert "secret-that-must-not-appear" not in json.dumps(report)
            for interval in (-1, 99, 60001, 1.5):
                backend["reader_probe_ms"] = interval
                assert "reader_probe_ms" in check(value, False)["error"]
            backend["reader_probe_ms"] = 1000
            backend["reader_probe_mz"] = 1000
            error = check(value, False)["error"]
            assert "reader_probe_mz" in error and "unknown key" in error
            del backend["reader_probe_mz"]
            backend["user"] = "fixture-user"
            assert "mutually exclusive" in check(value, False)["error"]
        for content in (b"", b"\n", b"secret-that-must-not-appear\x00", b"one\ntwo", b"x" * 16385):
            secret.write_bytes(content)
            report = check(changed, False)
            assert "secret-that-must-not-appear" not in json.dumps(report)
        secret.write_bytes(b"x" * 16384 + b"\r\n")
        check(changed)
        secret.unlink()
        assert "cannot open secret file" in check(changed, False)["error"]
        secret.mkdir()
        assert "regular file" in check(changed, False)["error"]
        secret.rmdir()
        os.mkfifo(secret)
        assert "regular file" in check(changed, False)["error"]  # must not block on FIFO
        secret.unlink()
        # Restore the unrelated baseline for the remaining difference checks.
        old.write_text(json.dumps(base))
        changed = copy.deepcopy(base)
        changed["pvs"][0]["aliases"] = ["SYS:offline:config:lastDiff"]
        check(changed, False)
        changed["pvs"][0]["aliases"] = ["SYS:offline:config:reloadStatus"]
        check(changed, False)
        changed = copy.deepcopy(base)
        changed["server"]["tcp_port"] = 5100
        assert diff(changed)["restart_required"] == ["server.tcp_port"]
        changed = copy.deepcopy(base)
        changed["discovery"] = dict(enabled=False)
        assert diff(changed)["restart_required"] == ["discovery"]
        restrictive = Path(__file__).resolve().parents[1] / "demo" / "config.access.restrictive.yaml"
        assert invoke("--check-config", restrictive)["valid"]
    print("compatible schema, strict unsafe-input rejection, secret-safe JSON check and offline config diff passed")


if __name__ == "__main__":
    main()
