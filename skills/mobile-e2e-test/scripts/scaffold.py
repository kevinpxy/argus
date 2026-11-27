#!/usr/bin/env python3
"""Create the Python + pytest + Appium harness in <runDir>/harness; existing files are kept.

Usage: python3 scaffold.py <runDir>
"""
import json
from pathlib import Path
import shutil
import sys

TEMPLATE = Path(__file__).resolve().parent / "harness"
FILES = ("conftest.py", "mobile_kit.py", "pytest.ini")


def scaffold(run_dir):
    harness = run_dir / "harness"
    (harness / "tests").mkdir(parents=True, exist_ok=True, mode=0o700)
    created, kept, differing = [], [], []
    settings = {"argusScripts": str(TEMPLATE.parents[2] / "argus/scripts"),
                "mobileScripts": str(TEMPLATE.parent)}
    for name in FILES:
        target = harness / name
        if target.exists():
            kept.append(name)
            if target.read_bytes() != (TEMPLATE / name).read_bytes():
                differing.append(name)
        else:
            shutil.copyfile(TEMPLATE / name, target)
            created.append(name)
    config = harness / "harness.json"
    if config.exists():
        kept.append(config.name)
    else:
        config.write_text(json.dumps(settings, indent=2) + "\n")
        created.append(config.name)
    return {"status": "READY", "harness": str(harness), "created": created, "kept": kept,
            "differsFromTemplate": differing}


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print("usage: scaffold.py <runDir>", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(scaffold(Path(sys.argv[1]).resolve())))
