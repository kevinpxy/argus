"""Shared hashing, path and atomic-publication helpers for argus scripts."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "setup-argus/scripts"))
import run_layout  # noqa: E402,F401  run 内路径统一从路径表取


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(values, label):
    require(isinstance(values, list) and all(isinstance(v, str) and v for v in values), label)
    require(len(values) == len(set(values)), "duplicate " + label)
    return set(values)


def path_names(values):
    canonical = [unicodedata.normalize("NFC", v).casefold() for v in values]
    require(len(set(canonical)) == len(canonical), "aliased filesystem paths")
    require(not any(b.startswith(a + "/") for a in canonical for b in canonical if a != b),
            "file and directory overlap")


def safe_path(root, name):
    require(isinstance(name, str) and name, "empty path")
    path = PurePosixPath(name)
    require(not path.is_absolute() and ".." not in path.parts and str(path) == name
            and name != "." and "\\" not in name, "unsafe path: " + name)
    target = root.resolve()
    for part in path.parts:
        target = target / part
        require(not target.is_symlink(), "symlink path: " + name)
    require(target.resolve().is_relative_to(root.resolve()), "path escapes root")
    return target


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish_bytes(target, content):
    """Atomic create; an identical retry is safe, a conflicting write is not."""
    require(not target.is_symlink(), "symlink publication target")
    with tempfile.NamedTemporaryFile(dir=target.parent) as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
        try:
            os.link(output.name, target)
        except FileExistsError:
            require(not target.is_symlink() and target.read_bytes() == content,
                    "publication conflicts with existing artifact: " + str(target))


def write_bytes_atomic(target, content):
    """Atomically write or replace a binary artifact."""
    require(not target.is_symlink(), "symlink write target")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def write_json_atomic(target, payload):
    """Atomically write or replace a JSON artifact."""
    write_bytes_atomic(target, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
