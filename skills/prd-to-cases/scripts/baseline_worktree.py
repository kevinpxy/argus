#!/usr/bin/env python3
"""Add one detached worktree at a frozen commit. The same path and SHA is reused."""
import argparse
import json
import re
import subprocess
from pathlib import Path

SHA = re.compile(r"^[0-9a-f]{40}$")


def git(args, cwd):
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(detail or "git failed")
    return result.stdout.strip()


def resolve_baseline(repo, requested_ref=None):
    """Resolve the local production branch, even from another checkout."""
    repo = Path(repo).resolve()
    if requested_ref not in (None, "main", "refs/heads/main"):
        raise ValueError("source baseline must be refs/heads/main")
    sha = git(["git", "rev-parse", "--verify", "refs/heads/main^{commit}"], repo)
    if not SHA.fullmatch(sha):
        raise ValueError("resolved baseline is not a full 40-hex commit")
    return {"ref": "main", "sha": sha, "explicit": requested_ref is not None}


def add(repo, sha, dest, ref=None, shared_root=None):
    repo = Path(repo).resolve()
    dest = Path(dest)
    dest_parent = dest.parent.resolve()
    dest_link = dest_parent / dest.name
    if not SHA.fullmatch(sha):
        raise ValueError("SHA must be the full 40-hex commit")
    if git(["git", "rev-parse", "--verify", f"{sha}^{{commit}}"], repo) != sha:
        raise ValueError("ref is not that commit")
    if shared_root is not None:
        shared_dir = Path(shared_root).resolve() / sha
        if shared_dir.exists():
            if git(["git", "-C", str(shared_dir), "rev-parse", "HEAD"], repo) != sha:
                raise ValueError("shared worktree exists at a different commit")
            created = False
        else:
            shared_dir.parent.mkdir(parents=True, exist_ok=True)
            git(["git", "worktree", "add", "--detach", str(shared_dir), sha], repo)
            created = True
        if dest_link.is_symlink():
            if dest_link.resolve() != shared_dir:
                raise ValueError("worktree symlink points to a different commit")
        elif dest_link.exists():
            if git(["git", "-C", str(dest_link.resolve()), "rev-parse", "HEAD"], repo) != sha:
                raise ValueError("worktree exists at a different commit")
            return {"path": str(dest_link.resolve()), "ref": ref or sha, "sha": sha, "created": False, "shared": False}
        else:
            dest_parent.mkdir(parents=True, exist_ok=True)
            dest_link.symlink_to(shared_dir)
        return {"path": str(dest_link), "target": str(shared_dir), "ref": ref or sha,
                "sha": sha, "created": created, "shared": True}
    dest = dest_link.resolve()
    if dest.exists():
        if git(["git", "-C", str(dest), "rev-parse", "HEAD"], repo) != sha:
            raise ValueError("worktree exists at a different commit")
        return {"path": str(dest), "ref": ref or sha, "sha": sha, "created": False}
    dest.parent.mkdir(parents=True, exist_ok=True)
    git(["git", "worktree", "add", "--detach", str(dest), sha], repo)
    return {"path": str(dest), "ref": ref or sha, "sha": sha, "created": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("ref", nargs="?", default=None,
                        help="仅接受 main 或 refs/heads/main；默认 main")
    parser.add_argument("--shared-root", type=Path, default=None,
                        help="共享只读基线根目录（如 <projectDir>/baselines），同 SHA 直接软链复用")
    args = parser.parse_args()
    try:
        baseline = resolve_baseline(args.repo, args.ref)
        shared_root = args.shared_root
        if shared_root is None and args.dest.resolve().parent.parent.name == "runs":
            shared_root = args.dest.resolve().parent.parent.parent / "baselines"
        result = add(args.repo, baseline["sha"], args.dest, baseline["ref"], shared_root=shared_root)
        result.update({"baselineRef": baseline["ref"], "explicitRef": baseline["explicit"]})
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"BLOCKED: {exc}\n")


if __name__ == "__main__":
    main()
