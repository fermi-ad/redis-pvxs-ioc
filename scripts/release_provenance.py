"""Bind the RC1 dependency inventory to the reviewed source and Git tree."""
import base64
import configparser
import hashlib
import json
from pathlib import PurePosixPath
import re

REPOSITORY = "fermi-ad/redis-pvxs-ioc"
SOURCE = "https://github.com/" + REPOSITORY
BASE = dict(url="https://github.com/epics-base/epics-base.git", tag="R7.0.10",
            revision="bf11a0c31c919ba85ba2e23b72bcf0b5f9f62e77")
PVXS = dict(url="https://github.com/epics-base/pvxs.git", tag="1.5.4",
            revision="0512b148cd3537308eb83f87cdd2e8408eb48004")
MANIFEST = "patches/pvxs/manifest.json"
PATCH = "patches/pvxs/0001-xrm-proxy-api.patch"
FILES = (".gitmodules", "Dockerfile", MANIFEST, PATCH)


def _source_urls(revision):
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("invalid source inventory revision")
    prefix = f"repos/{REPOSITORY}/"
    files = {path: prefix + f"contents/{path}?ref={revision}" for path in FILES}
    return files, prefix + f"git/trees/{revision}?recursive=1"


def source_endpoints(revision):
    """The collector must seal exactly these source responses before the soak."""
    files, tree = _source_urls(revision)
    return {*files.values(), tree}


def _is_hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def source_inventory(revision, modules, contents):
    """Read the same pinned inputs in the checkout and in authenticated API data."""
    pins = {}
    for module in modules:
        path = module["path"]
        if path in pins or not re.fullmatch("[0-9a-f]{40}", module["revision"]):
            raise ValueError("invalid submodule inventory")
        pins[path] = module["revision"]
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(contents[".gitmodules"].decode())
    for name, pin in (("epics-base", BASE), ("pvxs", PVXS)):
        path = "third_party/" + name
        section = f'submodule "{path}"'
        if (pins.get(path) != pin["revision"] or config.get(section, "path", fallback=None) != path
                or config.get(section, "url", fallback=None) != pin["url"]):
            raise ValueError("source must use the official pinned " + name)
    manifest = json.loads(contents[MANIFEST])
    if (any(manifest.get("base_" + field) != value for field, value in PVXS.items())
            or type(manifest.get("api_version")) is not int or manifest["api_version"] != 1
            or manifest.get("patch") != PurePosixPath(PATCH).name
            or manifest.get("patch_sha256") != hashlib.sha256(contents[PATCH]).hexdigest()):
        raise ValueError("PVXS patch checksum, path, API or upstream pin mismatch")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("missing PVXS patch file hashes")
    for path, hashes in files.items():
        if (not re.fullmatch(r"[A-Za-z0-9_./-]+", path)
                or any(part in ("", ".", "..") for part in path.split("/"))
                or not isinstance(hashes, dict) or set(hashes) != {"before_sha256", "after_sha256"}
                or (hashes["before_sha256"] is not None and not _is_hash(hashes["before_sha256"]))
                or not _is_hash(hashes["after_sha256"])):
            raise ValueError("invalid PVXS patch file or hashes: " + path)
    return dict(repository=SOURCE, revision=revision, submodules=modules, epics_base=BASE.copy(),
                pvxs_patch=manifest, pvxs_manifest_sha256=hashlib.sha256(contents[MANIFEST]).hexdigest(),
                dockerfile_sha256=hashlib.sha256(contents["Dockerfile"]).hexdigest())


def validate_source_inputs(source, revision, api):
    """Promotion uses live GitHub data. Collection uses the sealed responses."""
    files, tree_url = _source_urls(revision)
    tree = api(tree_url)
    if tree.get("truncated") is not False:
        raise ValueError("incomplete reviewed source tree")
    links = {item["path"]: item["sha"] for item in tree["tree"]
             if item["type"] == "commit" and item["mode"] == "160000"}
    modules = source["submodules"]
    # Nested submodule revisions are checked recursively in the clean build
    # checkout. The superproject tree contains only its own direct gitlinks.
    direct = {item["path"]: item["revision"] for item in modules
              if not any(item["path"].startswith(parent + "/") for parent in links)}
    if direct != links:
        raise ValueError("candidate submodules differ from reviewed gitlinks")
    contents = {}
    for path, endpoint in files.items():
        result = api(endpoint)
        if result.get("encoding") != "base64":
            raise ValueError("missing reviewed source input: " + path)
        contents[path] = base64.b64decode(result["content"])
    expected = source_inventory(revision, modules, contents)
    # JSON booleans and integers must stay distinct (for example, the API version).
    if json.dumps(source, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("candidate source inventory differs from the reviewed commit")
