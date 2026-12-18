"""Collect and verify RC1 startup and XRM measurements in the private runtime.

The soak collector measures Redis recovery against its running producer. Its
outage events and the measurements here use the same Linux monotonic clock.
"""
import json
import re
import time

import qualification_contract as contract


NS = 10**9
PHASES = ("startup", "early", "late")
LIMITS = dict(startup_clients=[16, 32, 64], trials_per_count=20,
              startup_seconds=5, redis_seconds=20, xrm_seconds=20, xrm_repeated_seconds=45)


def validate_policy(policy):
    """The reviewed policy cannot lower the trial count or extend a deadline."""
    timing = policy.get("timing")
    contract.require(policy.get("version") == contract.RC1 and timing == LIMITS
                     and all(type(n) is int for n in timing["startup_clients"])
                     and all(type(timing[k]) is int for k in LIMITS if k != "startup_clients"),
                     "invalid RC1 timing policy")


def _check_identity(identity):
    contract.immutable_image(identity.get("image"))
    run = contract.integer(identity.get("run_id"), "timing run ID", 1)
    attempt = contract.integer(identity.get("run_attempt"), "timing run attempt", 1)
    revision, scope = identity.get("revision"), identity.get("scope")
    contract.require(identity.get("version") == contract.RC1 and identity.get("platform") == "linux/amd64"
                     and isinstance(revision, str) and contract.SHA.fullmatch(revision)
                     and isinstance(scope, str) and re.fullmatch(f"qualification-{run}-{attempt}-[0-9a-f]{{12}}", scope),
                     "invalid timing candidate or private scope")


def _path(phase):
    contract.require(phase in PHASES, "unknown timing phase")
    return f"timing/{phase}.json"


def collect(scope, identity, policy, phase):
    """Run each phase once. Keep failed measurements for workflow diagnostics."""
    validate_policy(policy)
    _check_identity(identity)
    entry = _path(phase)
    roles = {"redis", "tools"} if phase == "startup" else {"redis", "tools", "ioc"}
    contract.require(scope.identity == identity and scope.name == identity["scope"]
                     and set(scope.containers) == roles, "unexpected private timing runtime")
    path = scope.folder / entry
    path.parent.mkdir(exist_ok=True)
    contract.require(not path.parent.is_symlink(), "unsafe timing directory")
    with path.open("x") as stream:
        start = time.monotonic_ns()
        if phase == "startup":
            import rc_burst
            records = rc_burst.run_bursts(scope, identity)
        else:
            import rc_xrm_recovery
            records = rc_xrm_recovery.run_xrm(scope, identity, phase)
        report = dict(schema=1, identity=identity, phase=phase, start_mono_ns=start,
                      end_mono_ns=time.monotonic_ns(), records=records)
        json.dump(report, stream, allow_nan=False)
        stream.write("\n")
    _validate_phase(scope.folder, entry, identity, phase)
    return entry


def _validate_phase(directory, entry, identity, phase):
    contract.require(entry == _path(phase), "wrong timing evidence path")
    report = contract.read(directory, entry)
    contract.require(isinstance(report, dict) and type(report.get("schema")) is int
                     and report["schema"] == 1 and report.get("identity") == identity
                     and report.get("phase") == phase, "timing evidence identity or phase mismatch")
    _check_identity(report["identity"])
    start = contract.integer(report.get("start_mono_ns"), "timing start", 1)
    end = contract.integer(report.get("end_mono_ns"), "timing end", start + 1)
    records = report.get("records")
    count = len(LIMITS["startup_clients"]) * LIMITS["trials_per_count"] if phase == "startup" else 2
    contract.require(isinstance(records, list) and len(records) == count and all(isinstance(r, dict) for r in records),
                     "incomplete " + phase + " timing measurements")
    if phase == "startup":
        import rc_burst
        rc_burst.validate_bursts(records, identity)
        for record in records:
            name = f"bursts/{record['trial']:02d}-{record['clients']}.json"
            transfer = contract.read(directory, name)
            contract.require(transfer == {field: record[field] for field in rc_burst.TRANSFER_FIELDS},
                             "startup timing differs from the PVA client report")
    else:
        import rc_xrm_recovery
        contract.require([r.get("case") for r in records] == ["single", "repeated"],
                         "XRM timing needs one single disconnect and one repeated failure")
        for record in records:
            rc_xrm_recovery.validate_xrm(record, identity, phase)
            # The capture worker can log another disconnect when the simulator
            # exits. Replay the log through the last measured pulse.
            folder = f"timing/xrm-{phase}-{record['case']}/log/"
            measured = contract.evidence_path(directory, folder + "measured.log")
            capture = contract.evidence_path(directory, folder + "capture.log")
            contract.require(capture.read_bytes().startswith(measured.read_bytes()),
                             "XRM measurement differs from the capture log")
            logged = rc_xrm_recovery.check_log(measured, record["endpoint"])
            contract.require(logged["retry_delays_ms"] == record["retry_delays_ms"]
                             and logged["refused_connections"] == record["refused_connections"],
                             "XRM retry evidence differs from the capture log")
    previous = start
    for record in records:
        first = contract.integer(record.get("start_mono_ns"), "timing trial start", previous, end)
        previous = contract.integer(record.get("end_mono_ns"), "timing trial end", first + 1, end)
    return report


def validate_run(directory, entries, identity, policy, manifest, run_info):
    """Bind all executions to the authenticated run and the uninterrupted soak."""
    validate_policy(policy)
    _check_identity(identity)
    contract.require(isinstance(entries, dict) and set(entries) == set(PHASES),
                     "missing or extra RC1 timing phases")
    start = manifest["start_mono_ns"]
    # The sealed preflight precedes the image pull. Project its wall time onto
    # the monotonic timeline using the soak's authenticated UTC start.
    captured = contract.timestamp(contract.read(directory, "ci/github-preflight.json")["captured_at"])
    started = contract.timestamp(manifest["started_at"])
    contract.require(contract.timestamp(run_info["run_started_at"]) <= captured <= started,
                     "RC1 preflight outside qualification run")
    # Use the same first and last scheduled hours as the Redis fault checks.
    # The last journal sample can finish a few seconds after hour 24.
    hour = 3600 * NS
    windows = {"startup": (start - round((started - captured) * NS), start),
               "early": (start, start + hour),
               "late": (start + 23 * hour, min(start + 24 * hour, manifest["end_mono_ns"]))}
    seen = {manifest[k] for k in ("ioc_container", "redis_container", "tools_container")}
    image_id = manifest.get("image_id")
    contract.require(isinstance(image_id, str) and re.fullmatch("sha256:[0-9a-f]{64}", image_id),
                     "missing candidate Docker image ID")
    for phase in PHASES:
        report = _validate_phase(directory, entries[phase], identity, phase)
        lower, upper = windows[phase]
        contract.require(lower <= report["start_mono_ns"] and report["end_mono_ns"] <= upper,
                         phase + " timing outside its qualification window")
        roles = ("ioc", "redis", "tools") if phase == "startup" else ("ioc", "capture")
        for record in report["records"]:
            contract.require(record.get("image") == identity["image"] and record.get("image_id") == image_id,
                             "timing used a different candidate image")
            for role in roles:
                container = record.get(role + "_container")
                contract.require(isinstance(container, str) and contract.CONTAINER_ID.fullmatch(container)
                                 and container not in seen, "missing or reused timing container")
                seen.add(container)
