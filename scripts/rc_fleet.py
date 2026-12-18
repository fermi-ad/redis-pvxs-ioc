#!/usr/bin/env python3
"""Compare sanitized, local installation and migration files offline.

Run: python3 scripts/rc_fleet.py --ioc /path/to/redis-pvxs-ioc fleet.json

The manifest is a nonempty JSON array. Example entries:
  {"id":"sample","evidence":"matched","source":"saved.yaml","target":"v1.yaml",
   "pv_count":10,"gateway_pv_count":0,"rpc_service_count":0}
  {"id":"other","evidence":"unavailable","custom":true}

Use "matched" only for a verified source and complete dependencies. Use
"template" for partial or substitute inputs. "custom" flags nonstandard builds.
Counts describe static definitions. Live RPC methods and aliases require
separate checks. Use trusted, immutable files including referenced manifests
and policies. Run the checker in isolation. Only counts and digests are emitted.
A nonzero exit status means at least one profile still needs review.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


COUNTS = ("pv_count", "gateway_pv_count", "rpc_service_count")
LISTS = ("additions", "removals", "replacements", "metadata_changes", "access_changes",
         "alias_changes", "backend_changes", "rpc_service_changes", "restart_required")
FLAGS = ("gateway_manifest_changed", "alarm_stream_changed", "catalog_metadata_changed")


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def count(value):
    return type(value) is int and value >= 0


def read_manifest(path):
    rows = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty manifest")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ValueError("invalid profile")
        name = row["id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) or name in seen:
            raise ValueError("invalid identifier")
        seen.add(name)
        if type(row.get("custom", False)) is not bool:
            raise ValueError("invalid custom flag")
        required = {"id", "evidence"}
        if row.get("evidence") in ("matched", "template"):
            required.update(("source", "target", *COUNTS))
            if not all(count(row.get(key)) for key in COUNTS):
                raise ValueError("invalid count")
            for key in ("source", "target"):
                value = row.get(key)
                if not isinstance(value, str) or not value or Path(value).is_absolute():
                    raise ValueError("invalid fixture path")
                location = (path.parent / value).resolve()
                location.relative_to(path.parent)
                row[key] = location
        elif row.get("evidence") != "unavailable":
            raise ValueError("unknown evidence")
        if set(row) - {"custom"} != required:
            raise ValueError("unexpected profile fields")
    return rows


def invoke(ioc, args, timeout):
    # Parser errors, summaries and diff lists can contain site data.
    result = subprocess.run([ioc, *args, "--json"], timeout=timeout, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    doc = json.loads(result.stdout, object_pairs_hook=unique)
    if not isinstance(doc, dict):
        raise ValueError("bad response")
    if result.returncode == 1 and doc.get("valid") is False and isinstance(doc.get("error"), str):
        return None
    if result.returncode != 0:
        raise ValueError("command failed")
    return doc


def check(ioc, path, timeout, baseline):
    doc = invoke(ioc, ["--check-config", path], timeout)
    if doc is None:
        return {"valid": False}
    if baseline:
        doc.setdefault("gateway_pv_count", 0)
    if (doc.get("valid") is not True or type(doc.get("legacy_input")) is not bool
            or not count(doc.get("schema_version")) or doc["schema_version"] != 1
            or not all(count(doc.get(key)) for key in COUNTS)):
        raise ValueError("incomplete check")
    return {key: doc[key] for key in ("valid", "legacy_input", *COUNTS)}


def differences(ioc, source, target, timeout, baseline):
    doc = invoke(ioc, ["--diff-config", source, target], timeout)
    if doc is None:
        raise ValueError("diff rejected")
    if baseline:
        doc.setdefault("gateway_manifest_changed", False)
    if (set(doc) != set(LISTS + FLAGS)
            or any(type(doc[k]) is not bool for k in FLAGS)
            or any(not isinstance(doc[k], list) or not all(isinstance(v, str) for v in doc[k])
                   for k in LISTS)):
        raise ValueError("incomplete diff")
    return {key: len(doc[key]) if key in LISTS else doc[key] for key in LISTS + FLAGS if doc[key]}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assess(row, ioc, timeout, baseline=False):
    report = {"id": row["id"], "evidence": row["evidence"],
              "classification": "custom" if row.get("custom") else "unverified"}

    def finish(reason, classification="unverified"):
        if not row.get("custom") and row["evidence"] == "matched":
            report["classification"] = classification
        report["result"] = reason
        return report

    if row["evidence"] == "unavailable":
        return finish("unavailable")
    source, target = row["source"], row["target"]
    try:
        before = (digest(source), digest(target))
        if before[0] == before[1]:
            return finish("identical_inputs")
        report.update(source_sha256=before[0], target_sha256=before[1])
        old = report["source_check"] = check(ioc, source, timeout, baseline)
        new = report["target_check"] = check(ioc, target, timeout, baseline)
        if old["valid"] and new["valid"]:
            report["changes"] = differences(ioc, source, target, timeout, baseline)
        if before != (digest(source), digest(target)):
            return finish("input_changed")
        if not new["valid"]:
            return finish("target_rejected")
        if any(new[key] != row[key] for key in COUNTS):
            return finish("target_count_mismatch")
        if not old["valid"]:
            return finish("source_rejected", "requires migration")
        if any(old[key] != row[key] for key in COUNTS):
            return finish("source_count_mismatch")
        if report["changes"]:
            return finish("differences", "requires migration")
        return finish("unchanged", "compatible")
    except subprocess.TimeoutExpired:
        return finish("timeout")
    except (OSError, ValueError, RecursionError):
        return finish("check_failed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--ioc", required=True, help="trusted executable or local container wrapper")
    parser.add_argument("--timeout", type=int, default=60, help="seconds per command")
    parser.add_argument("--baseline-0.9", dest="baseline", action="store_true",
                        help="accept the 0.9 JSON format without gateway fields for baseline comparisons")
    options = parser.parse_args(argv)
    if options.timeout < 1:
        parser.error("timeout must be positive")
    try:
        rows = read_manifest(options.manifest.resolve())
    except (ValueError, OSError, RecursionError, RuntimeError):
        parser.error("invalid or unreadable fleet manifest")
    reports = [assess(row, options.ioc, options.timeout, options.baseline) for row in rows]
    print(json.dumps({"baseline_0_9": options.baseline, "profiles": reports}, indent=2))
    return int(any(item["classification"] != "compatible" for item in reports))


if __name__ == "__main__":
    sys.exit(main())
