"""Shared hashing, path and atomic-publication helpers for argus scripts."""
import hashlib
import json
import os
from pathlib import PurePosixPath
import tempfile
import unicodedata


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
