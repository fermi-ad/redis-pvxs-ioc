"""Synthetic RC1 source inventory and matching read-only API responses."""
import base64
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def source_fixture(revision):
    prefix = "repos/fermi-ad/redis-pvxs-ioc/"
    manifest = (ROOT / "patches/pvxs/manifest.json").read_bytes()
    base = dict(url="https://github.com/epics-base/epics-base.git", tag="R7.0.10",
                revision="bf11a0c31c919ba85ba2e23b72bcf0b5f9f62e77")
    pins = {"epics-base": base["revision"], "pvxs": "0512b148cd3537308eb83f87cdd2e8408eb48004",
            "redis-adapter": "5" * 40, "yaml-cpp": "6" * 40}
    modules = [dict(path="third_party/" + name, revision=sha) for name, sha in pins.items()]
    tree = [dict(mode="160000", type="commit", path=module["path"], sha=module["revision"]) for module in modules]
    source = dict(repository="https://github.com/fermi-ad/redis-pvxs-ioc", revision=revision,
                  submodules=modules, epics_base=base, pvxs_patch=json.loads(manifest),
                  pvxs_manifest_sha256=hashlib.sha256(manifest).hexdigest(),
                  dockerfile_sha256=hashlib.sha256((ROOT / "Dockerfile").read_bytes()).hexdigest())
    responses = {prefix + f"git/trees/{revision}?recursive=1": dict(truncated=False, tree=tree)}
    for path in (".gitmodules", "Dockerfile", "patches/pvxs/manifest.json", "patches/pvxs/0001-xrm-proxy-api.patch"):
        responses[prefix + f"contents/{path}?ref={revision}"] = dict(
            encoding="base64", content=base64.b64encode((ROOT / path).read_bytes()).decode())
    return source, responses
