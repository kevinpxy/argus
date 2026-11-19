#!/usr/bin/env python3
"""Argus 按需形式化验证执行器：探测/安装 TLC、运行 SANY+TLC 模型检查、
提取反例轨迹并同步补充到用例与待确认事项。

用法：
  tlc_runner.py doctor [--state-dir DIR]
  tlc_runner.py install [--state-dir DIR] [--url URL] [--sha256 HEX] [--force]
  tlc_runner.py run <runDir> --spec SPEC.tla [--config SPEC.cfg] [--check-id ID]
                    [--ac-ids AC-1,AC-2] [--scenario-ids SCN-1]
                    [--fault-spec FAULT.tla] [--timeout 120]
  tlc_runner.py sync-cases <runDir> [--emit-scenarios] [--emit-notes] [--auto-match]
                           [--mark-covered FIND_ID=CASE-1,CASE-2 ...]
                           [--reused FIND_ID=CASE-1 ...]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TLA2TOOLS_VERSION = "1.7.4"
TLA2TOOLS_URL = (
    f"https://github.com/tlaplus/tlaplus/releases/download/v{TLA2TOOLS_VERSION}/tla2tools.jar"
)
TLA2TOOLS_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"

EC_INV_INITIAL = 2107
EC_PROP_INITIAL = 2108
EC_INV_BEHAVIOR = 2110
EC_ACT_PROP_BEHAVIOR = 2112
EC_DEADLOCK = 2114
EC_TEMPORAL = 2116
EC_BACK_TO_STATE = 2122
EC_INIT1 = 2190
EC_INIT2 = 2191
EC_STATS = 2199
EC_STATE_PRINT2 = 2217
EC_STATE_PRINT3 = 2218

START_MSG_RE = re.compile(r"@!@!@STARTMSG (\d+):(\d+) @!@!@$")
END_MSG_RE = re.compile(r"^@!@!@ENDMSG \d+ @!@!@$")
JAVA_VER_RE = re.compile(r'version "(\d+)(?:\.(\d+))?')
STATE_ACTION_RE = re.compile(r"^(\d+):\s*(?:Back to state:\s*)?<([^>\n]+)>")
STUTTER_RE = re.compile(r"^(\d+):\s*Stuttering\b")
DISTINCT_RE = re.compile(r"(\d+)\s+distinct states?\s+(?:generated|found)")
GENERATED_RE = re.compile(r"(\d+)\s+states?\s+generated")
DEPTH_RE = re.compile(r"depth of the complete state graph search is (\d+)")

SMOKE_SPEC = """---- MODULE ArgusSmoke ----
EXTENDS Naturals
VARIABLE x
Init == x = 0
Next == (x = 0 /\\ x' = 1) \\/ (x = 1 /\\ UNCHANGED x)
TypeOK == x \\in {0, 1}
====
"""
SMOKE_CFG = "INIT Init\nNEXT Next\nINVARIANT TypeOK\n"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: Path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def resolve_state_root(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        return state_dir.expanduser().resolve()
    env_home = os.environ.get("ARGUS_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    xdg = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return (Path(xdg).expanduser() / "argus").resolve()


def default_jar_path(state_dir: Path | None = None) -> Path:
    return resolve_state_root(state_dir) / "tools" / "tla2tools.jar"


def _parse_java_major(stderr_text: str) -> int | None:
    m = JAVA_VER_RE.search(stderr_text or "")
    if not m:
        return None
    first = int(m.group(1))
    if first == 1 and m.group(2):
        return int(m.group(2))
    return first


def _find_java() -> dict:
    candidates = []
    if os.environ.get("JAVA"):
        candidates.append(os.environ["JAVA"])
    which_java = shutil.which("java")
    if which_java:
        candidates.append(which_java)
    if sys.platform == "darwin" and Path("/usr/libexec/java_home").is_file():
        res = subprocess.run(["/usr/libexec/java_home"], capture_output=True, text=True)
        if res.returncode == 0 and res.stdout.strip():
            candidates.append(str(Path(res.stdout.strip()) / "bin/java"))

    for cand in candidates:
        path = Path(cand).expanduser()
        if not (path.is_file() or shutil.which(cand)):
            continue
        try:
            proc = subprocess.run([str(cand), "-version"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        output = (proc.stderr or "") + "\n" + (proc.stdout or "")
        major = _parse_java_major(output)
        if proc.returncode == 0 and major is not None and major >= 11:
            return {"status": "READY", "path": str(cand), "major": major, "raw": output.strip().splitlines()[0]}
        if proc.returncode == 0:
            return {
                "status": "UNSUPPORTED",
                "path": str(cand),
                "major": major,
                "reason": f"Java 版本过低（需 >= 11，当前 {major}）",
            }
    return {"status": "NOT_INSTALLED", "path": None, "reason": "未找到 Java 11+ 运行时"}


def _find_tla2tools(state_dir: Path | None = None) -> dict:
    candidates: list[tuple[str, Path]] = []
    if os.environ.get("TLA2TOOLS"):
        candidates.append(("env:TLA2TOOLS", Path(os.environ["TLA2TOOLS"]).expanduser()))
    candidates.append(("argus-tools", default_jar_path(state_dir)))

    for source, jar in candidates:
        if jar.is_file():
            return {"status": "FOUND", "source": source, "path": str(jar.resolve())}
    return {
        "status": "NOT_INSTALLED",
        "source": None,
        "path": str(default_jar_path(state_dir)),
        "reason": f"未找到 tla2tools.jar（默认缓存位置：{default_jar_path(state_dir)}）",
    }


def probe_toolchain(state_dir: Path | None = None) -> dict:
    java_info = _find_java()
    jar_info = _find_tla2tools(state_dir)
    tlc_version = None
    tlc_ok = False
    reason = None

    if java_info["status"] != "READY":
        status = "UNAVAILABLE"
        reason = java_info.get("reason")
    elif jar_info["status"] != "FOUND":
        status = "NOT_INSTALLED"
        reason = jar_info.get("reason")
    else:
        try:
            proc = subprocess.run(
                [java_info["path"], "-cp", jar_info["path"], "tlc2.TLC", "-h"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            m = re.search(r"Version\s+([0-9]+\.[0-9]+[^\n]*)", combined)
            if m:
                tlc_version = m.group(1).strip()
            tlc_ok = proc.returncode == 0 or "Version" in combined
            status = "READY" if tlc_ok else "UNAVAILABLE"
            if not tlc_ok:
                reason = f"TLC 帮助命令失败（exit {proc.returncode}）"
        except (OSError, subprocess.SubprocessError) as exc:
            status = "UNAVAILABLE"
            reason = f"TLC 调用异常：{exc}"

    return {
        "schemaVersion": 1,
        "status": status,
        "reason": reason,
        "java": java_info,
        "tla2tools": {**jar_info, "verified": tlc_ok, "tlcVersion": tlc_version},
    }


def _run_smoke_check(java_bin: str, jar_path: Path) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory(prefix="argus-tlc-smoke-") as tmp:
        tmp_dir = Path(tmp)
        spec = tmp_dir / "ArgusSmoke.tla"
        cfg = tmp_dir / "ArgusSmoke.cfg"
        spec.write_text(SMOKE_SPEC, encoding="utf-8")
        cfg.write_text(SMOKE_CFG, encoding="utf-8")
        proc = subprocess.run(
            [
                java_bin,
                f"-Djava.io.tmpdir={tmp_dir}",
                "-cp",
                str(jar_path),
                "tlc2.TLC",
                "-workers",
                "1",
                "-deadlock",
                "-metadir",
                str(tmp_dir / "meta"),
                "-config",
                str(cfg),
                str(spec),
            ],
            cwd=tmp_dir,
            capture_output=True,
            text=True,
            timeout=30,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return proc.returncode == 0 and "No error has been found" in out, out[-500:]


def _download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "argus-tlc-installer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, dest.open("wb") as out:
            shutil.copyfileobj(resp, out)
        return
    except Exception:
        if not url.startswith(("http://", "https://")) or not shutil.which("curl"):
            raise
    proc = subprocess.run(
        ["curl", "-fL", "--retry", "2", "--max-time", "120", "-o", str(dest), url],
        capture_output=True,
        text=True,
        timeout=130,
    )
    if proc.returncode != 0:
        raise OSError(f"下载失败（curl exit {proc.returncode}）：{proc.stderr.strip()}")


def install_tlc(
    state_dir: Path | None = None,
    url: str = TLA2TOOLS_URL,
    expected_sha256: str = TLA2TOOLS_SHA256,
    force: bool = False,
) -> dict:
    java_info = _find_java()
    if java_info["status"] != "READY":
        return {"schemaVersion": 1, "status": "BLOCKED", "reason": java_info.get("reason"), "java": java_info}

    dest = default_jar_path(state_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    downloaded = False

    if not dest.is_file() or force or (expected_sha256 and _sha256_file(dest) != expected_sha256):
        fd, tmp_name = tempfile.mkstemp(prefix=".tla2tools.", suffix=".jar.tmp", dir=dest.parent)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            _download_file(url, tmp_path)
            actual_hash = _sha256_file(tmp_path)
            if expected_sha256 and actual_hash != expected_sha256:
                raise ValueError(f"SHA-256 校验失败：期望 {expected_sha256}，实际 {actual_hash}")
            tmp_path.replace(dest)
            downloaded = True
        finally:
            tmp_path.unlink(missing_ok=True)

    smoke_ok, smoke_tail = _run_smoke_check(java_info["path"], dest)
    if not smoke_ok:
        return {
            "schemaVersion": 1,
            "status": "BLOCKED",
            "reason": "tla2tools.jar 已下载但冒烟运行失败",
            "jarPath": str(dest),
            "smokeTail": smoke_tail,
        }
    probe = probe_toolchain(state_dir)
    return {
        "schemaVersion": 1,
        "status": "READY",
        "downloaded": downloaded,
        "jarPath": str(dest),
        "sha256": _sha256_file(dest),
        "smokePassed": True,
        "tlcVersion": probe["tla2tools"].get("tlcVersion"),
        "java": java_info,
    }


def parse_tlc_tool_output(text: str) -> dict:
    """解析 TLC `-tool` 输出，提取状态数、违规性质与完整反例轨迹。"""
    messages: list[tuple[int, int, str]] = []
    stack: list[tuple[int, int, list[str]]] = []
    plain_lines: list[str] = []

    for line in (text or "").splitlines():
        m_start = START_MSG_RE.search(line)
        if m_start:
            if m_start.start() > 0:
                prefix = line[: m_start.start()]
                if stack:
                    stack[-1][2].append(prefix)
                else:
                    plain_lines.append(prefix)
            stack.append((int(m_start.group(1)), int(m_start.group(2)), []))
            continue
        if END_MSG_RE.match(line):
            if stack:
                code, level, body = stack.pop()
                msg_text = "\n".join(body).strip()
                if not stack:
                    messages.append((code, level, msg_text))
                else:
                    stack[-1][2].append(msg_text)
            continue
        if stack:
            stack[-1][2].append(line)
        else:
            plain_lines.append(line)

    distinct = 0
    generated = 0
    depth = None
    violated = None
    trace: list[dict] = []
    errors: list[str] = []

    for code, level, body in messages:
        if m := DISTINCT_RE.search(body):
            distinct = max(distinct, int(m.group(1)))
        if m := GENERATED_RE.search(body):
            generated = max(generated, int(m.group(1)))
        if m := DEPTH_RE.search(body):
            depth = int(m.group(1))
        if level == 1 or level == 2:
            errors.append(body)

        if violated is None:
            if code == EC_DEADLOCK:
                violated = {"kind": "deadlock", "name": "Deadlock"}
            elif code == EC_TEMPORAL:
                violated = {"kind": "temporal", "name": "TemporalProperty"}
            elif code in (EC_INV_INITIAL, EC_INV_BEHAVIOR):
                m_inv = re.search(r"Invariant\s+([^\s]+)\s+is violated", body)
                violated = {"kind": "invariant", "name": m_inv.group(1) if m_inv else "Invariant"}
            elif code in (EC_PROP_INITIAL, EC_ACT_PROP_BEHAVIOR):
                m_prop = re.search(r"(?:Action )?[Pp]roperty\s+([^\s]+)\s+is violated", body)
                violated = {"kind": "property", "name": m_prop.group(1) if m_prop else "Property"}

        if code in (EC_STATE_PRINT2, EC_STATE_PRINT3, EC_INV_INITIAL, EC_PROP_INITIAL):
            lines = body.splitlines()
            if code in (EC_INV_INITIAL, EC_PROP_INITIAL):
                # 初始状态违规时状态变量紧跟在 "state:" 之后
                state_lines = [ln for ln in lines if ln.strip().startswith("/\\") or "=" in ln]
                if state_lines:
                    trace.append({"step": 1, "action": "Init", "state": "\n".join(state_lines).strip()})
            else:
                header = lines[0] if lines else ""
                m_act = STATE_ACTION_RE.match(header)
                m_stut = STUTTER_RE.match(header)
                if m_act:
                    step_num = int(m_act.group(1))
                    action = m_act.group(2).strip()
                    state_body = "\n".join(ln for ln in lines[1:] if ln.strip()).strip()
                    trace.append({"step": step_num, "action": action, "state": state_body})
                elif m_stut:
                    trace.append({"step": int(m_stut.group(1)), "action": "Stuttering", "state": ""})
        elif code == EC_BACK_TO_STATE:
            m_back = re.search(r"Back to state\s+(\d+):\s*<([^>]+)>", body)
            if m_back:
                trace.append(
                    {
                        "step": int(m_back.group(1)),
                        "action": f"LoopBack({m_back.group(2).strip()})",
                        "state": "",
                    }
                )

    # 兼容非 -tool 纯文本回退解析
    if distinct == 0 and (m := DISTINCT_RE.search(text)):
        distinct = int(m.group(1))
    if generated == 0 and (m := GENERATED_RE.search(text)):
        generated = int(m.group(1))

    return {
        "statesDistinct": distinct,
        "statesGenerated": generated,
        "searchDepth": depth,
        "violatedRule": violated,
        "trace": trace,
        "errors": errors,
    }


def _invoke_tlc_single(
    java_bin: str,
    jar_path: str,
    spec: Path,
    cfg: Path,
    timeout_sec: int,
) -> dict:
    spec_dir = spec.resolve().parent
    module = spec.stem
    with tempfile.TemporaryDirectory(prefix="argus-tlc-") as tmp:
        tmp_dir = Path(tmp)
        sany_cmd = [
            java_bin,
            f"-Djava.io.tmpdir={tmp_dir}",
            f"-DTLA-Library={spec_dir}",
            "-cp",
            jar_path,
            "tla2sany.SANY",
            str(spec.resolve()),
        ]
        sany_proc = subprocess.run(sany_cmd, cwd=spec_dir, capture_output=True, text=True, timeout=60)
        sany_out = (sany_proc.stdout or "") + "\n" + (sany_proc.stderr or "")
        if sany_proc.returncode != 0 or "Semantic errors" in sany_out or "Parse Error" in sany_out:
            return {
                "status": "ERROR",
                "stage": "SANY",
                "sanyExitCode": sany_proc.returncode,
                "tlcExitCode": None,
                "rawOutput": sany_out,
                "parsed": {"statesDistinct": 0, "statesGenerated": 0, "violatedRule": None, "trace": [], "errors": [sany_out.strip()]},
            }

        tlc_cmd = [
            java_bin,
            f"-Djava.io.tmpdir={tmp_dir}",
            f"-DTLA-Library={spec_dir}",
            "-cp",
            jar_path,
            "tlc2.TLC",
            "-tool",
            "-workers",
            "1",
            "-fp",
            "0",
            "-lncheck",
            "final",
            "-metadir",
            str(tmp_dir / "meta"),
            "-config",
            str(cfg.resolve()),
            module,
        ]
        started = time.monotonic()
        try:
            tlc_proc = subprocess.run(tlc_cmd, cwd=spec_dir, capture_output=True, text=True, timeout=timeout_sec)
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            partial = (exc.stdout or "") + "\n" + (exc.stderr or "")
            return {
                "status": "UNVERIFIED",
                "stage": "TLC",
                "sanyExitCode": 0,
                "tlcExitCode": None,
                "durationMs": elapsed_ms,
                "command": " ".join(tlc_cmd),
                "rawOutput": partial,
                "reason": f"TLC 运行超时（>{timeout_sec}s）",
                "parsed": parse_tlc_tool_output(partial),
            }
        elapsed_ms = int((time.monotonic() - started) * 1000)
        raw_out = (tlc_proc.stdout or "") + "\n" + (tlc_proc.stderr or "")
        parsed = parse_tlc_tool_output(raw_out)

        if tlc_proc.returncode == 0 and parsed["violatedRule"] is None:
            status = "PASSED"
        elif parsed["violatedRule"] is not None or tlc_proc.returncode in (10, 11, 12, 13):
            status = "COUNTEREXAMPLE"
        else:
            status = "ERROR"

        return {
            "status": status,
            "stage": "TLC",
            "sanyExitCode": 0,
            "tlcExitCode": tlc_proc.returncode,
            "durationMs": elapsed_ms,
            "command": " ".join(tlc_cmd),
            "rawOutput": raw_out,
            "parsed": parsed,
        }


def _update_manifest_formal_gate(run_dir: Path, results: dict) -> None:
    manifest_path = run_dir / "manifest.json"
    manifest = _read_json(manifest_path)
    if not isinstance(manifest, dict):
        return
    checks = results.get("checks") or []
    unverified = [c for c in checks if c.get("status") in ("UNVERIFIED", "ERROR")]
    uncovered = [
        c for c in checks
        if c.get("status") == "COUNTEREXAMPLE" and c.get("coverageStatus") != "COVERED"
    ]
    if unverified:
        reasons = "; ".join(f"{c['checkId']}: {c.get('reason') or c['status']}" for c in unverified)
        gate = {"status": "BLOCKED", "reason": f"形式化验证未验证：{reasons}", "evidenceRef": "formal/results.json"}
    elif uncovered:
        ids = ", ".join(c["checkId"] for c in uncovered)
        gate = {"status": "BLOCKED", "reason": f"形式化反例待合入用例：{ids}", "evidenceRef": "formal/results.json"}
    elif checks:
        total_states = sum(int(c.get("statesDistinct") or 0) for c in checks)
        gate = {
            "status": "PASSED",
            "reason": f"TLA+/TLC 检查完成并闭环（{len(checks)} 项检查，共 {total_states} 个去重状态）",
            "evidenceRef": "formal/results.json",
        }
    else:
        return
    manifest.setdefault("gates", {})["formalVerification"] = gate
    _write_json_atomic(manifest_path, manifest)


def _upsert_notes_for_formal(run_dir: Path, results: dict, findings: list[dict]) -> int:
    notes_path = run_dir / "cases/notes.json"
    notes_doc = _read_json(notes_path)
    if not isinstance(notes_doc, dict) or not isinstance(notes_doc.get("notes"), list):
        notes_doc = {"schemaVersion": 1, "notes": []}
    notes = notes_doc["notes"]
    existing_keys = {
        (n.get("category"), tuple(n.get("sourceRefs") or []), n.get("question"))
        for n in notes if isinstance(n, dict)
    }
    added = 0
    for chk in results.get("checks") or []:
        if chk.get("status") in ("UNVERIFIED", "ERROR"):
            question = f"形式化验证「{chk['checkId']}」未完成（未验证）：{chk.get('reason') or chk['status']}，是否继续或补充环境后重跑？"
            key = ("形式化未验证", ("formal/results.json",), question)
            if key not in existing_keys:
                notes.append({
                    "category": "形式化未验证",
                    "disposition": "needs_confirmation",
                    "question": question,
                    "evidence": f"formal/results.json ({chk['checkId']} status={chk['status']})",
                    "impact": f"受影响 AC：{', '.join(chk.get('acIds') or ['未绑定'])}；相关并发/交错路径当前标记为「未验证」",
                    "action": "安装/修复 TLC 环境后重跑，或人工确认风险后放行",
                    "sourceRefs": ["formal/results.json"],
                })
                existing_keys.add(key)
                added += 1
    for item in findings:
        if item.get("disposition") == "pending_case" and item.get("status") == "COUNTEREXAMPLE":
            question = f"TLC 反例 {item['findingId']}（破坏 {item.get('violatedRule')}）尚未合入正式测试用例，请确认补充或复用既有覆盖。"
            key = ("形式化反例待确认", ("formal/results.json", "cases/formal/findings.json"), question)
            if key not in existing_keys:
                notes.append({
                    "category": "形式化反例待确认",
                    "disposition": "needs_confirmation",
                    "question": question,
                    "evidence": f"formal/{item['checkId']}/counterexample.md",
                    "impact": f"受影响 AC：{', '.join(item.get('acIds') or ['未绑定'])}",
                    "action": "将反例操作序列写入测试用例，或通过 sync-cases 关联复用用例",
                    "sourceRefs": ["formal/results.json", "cases/formal/findings.json"],
                })
                existing_keys.add(key)
                added += 1
    if added or notes_path.is_file():
        _write_json_atomic(notes_path, notes_doc)
    return added


def _render_counterexample_md(entry: dict) -> str:
    lines = [
        f"# 形式化检查：{entry['checkId']}",
        "",
        f"- 状态：`{entry['status']}`",
        f"- 模型：`{entry['specPath']}` (`sha256:{entry['specHash'][:12]}`)",
        f"- 去重状态数：`{entry.get('statesDistinct', 0)}`（生成 `{entry.get('statesGenerated', 0)}`）",
        f"- 耗时：`{entry.get('durationMs', 0)} ms`",
    ]
    if entry.get("acIds"):
        lines.append(f"- 关联 AC：`{', '.join(entry['acIds'])}`")
    if entry.get("violatedRule"):
        rule = entry["violatedRule"]
        lines.append(f"- 破坏性质：`{rule.get('kind')}:{rule.get('name')}`")
    if entry.get("reason"):
        lines.append(f"- 说明：{entry['reason']}")
    if entry.get("faultCalibration"):
        fc = entry["faultCalibration"]
        lines.append(f"- 故障校准：`faultCaught={fc.get('faultCaught')}` ({fc.get('violatedRule')})")
    trace = entry.get("trace") or []
    if trace:
        lines.extend(["", "## 反例操作轨迹（时序步骤）", ""])
        for step in trace:
            lines.append(f"### Step {step['step']}: `{step['action']}`")
            if step.get("state"):
                lines.extend(["```tla", step["state"], "```"])
    lines.append("")
    return "\n".join(lines)


def run_check(
    run_dir: Path,
    spec: Path,
    config: Path | None = None,
    check_id: str | None = None,
    ac_ids: list[str] | None = None,
    scenario_ids: list[str] | None = None,
    fault_spec: Path | None = None,
    timeout_sec: int = 120,
    state_dir: Path | None = None,
) -> tuple[int, dict]:
    run_dir = run_dir.resolve()
    spec = spec.resolve()
    cfg = (config or spec.with_suffix(".cfg")).resolve()
    cid = check_id or spec.stem
    ac_list = [x.strip() for x in (ac_ids or []) if x.strip()]
    scn_list = [x.strip() for x in (scenario_ids or []) if x.strip()]

    if not spec.is_file():
        raise FileNotFoundError(f"找不到 TLA+ 模型文件：{spec}")
    if not cfg.is_file():
        raise FileNotFoundError(f"找不到 TLC 配置文件：{cfg}")

    probe = probe_toolchain(state_dir)
    manifest = _read_json(run_dir / "manifest.json") or {}
    results_path = run_dir / "formal/results.json"
    results = _read_json(results_path) or {
        "schemaVersion": 1,
        "runId": manifest.get("runId") or run_dir.name,
        "checks": [],
    }
    findings_path = run_dir / "cases/formal/findings.json"
    findings_doc = _read_json(findings_path) or {"schemaVersion": 1, "findings": []}

    spec_hash = _sha256_file(spec)
    cfg_hash = _sha256_file(cfg)
    check_dir = run_dir / "formal" / cid
    check_dir.mkdir(parents=True, exist_ok=True)

    if probe["status"] != "READY":
        entry = {
            "checkId": cid,
            "status": "UNVERIFIED",
            "reason": probe.get("reason") or "TLC 工具链不可用",
            "specPath": str(spec),
            "configPath": str(cfg),
            "specHash": spec_hash,
            "configHash": cfg_hash,
            "acIds": ac_list,
            "scenarioIds": scn_list,
            "tlcExitCode": None,
            "statesDistinct": 0,
            "statesGenerated": 0,
            "checkedAt": _utc_now(),
            "coverageStatus": "UNVERIFIED",
            "coveredByCaseIds": [],
        }
        (check_dir / "counterexample.md").write_text(_render_counterexample_md(entry), encoding="utf-8")
        results["checks"] = [c for c in results["checks"] if c.get("checkId") != cid] + [entry]
        _write_json_atomic(results_path, results)
        _update_manifest_formal_gate(run_dir, results)
        _upsert_notes_for_formal(run_dir, results, findings_doc["findings"])
        return 2, {"status": "UNVERIFIED", "check": entry, "resultsPath": str(results_path)}

    java_bin = probe["java"]["path"]
    jar_path = probe["tla2tools"]["path"]
    outcome = _invoke_tlc_single(java_bin, jar_path, spec, cfg, timeout_sec)
    (check_dir / "tlc.out").write_text(outcome.get("rawOutput") or "", encoding="utf-8")

    fault_cal = None
    if fault_spec is not None and fault_spec.is_file():
        fault_res = _invoke_tlc_single(java_bin, jar_path, fault_spec.resolve(), cfg, timeout_sec)
        fault_cal = {
            "tested": True,
            "faultSpecPath": str(fault_spec.resolve()),
            "faultSpecHash": _sha256_file(fault_spec.resolve()),
            "faultCaught": fault_res["status"] == "COUNTEREXAMPLE",
            "violatedRule": (fault_res.get("parsed") or {}).get("violatedRule"),
        }

    parsed = outcome.get("parsed") or {}
    cov_status = "NOT_NEEDED" if outcome["status"] == "PASSED" else (
        "PENDING_CASE" if outcome["status"] == "COUNTEREXAMPLE" else "UNVERIFIED"
    )
    entry = {
        "checkId": cid,
        "status": outcome["status"],
        "reason": outcome.get("reason"),
        "specPath": str(spec),
        "configPath": str(cfg),
        "specHash": spec_hash,
        "configHash": cfg_hash,
        "acIds": ac_list,
        "scenarioIds": scn_list,
        "tool": "tlc2.TLC",
        "tlcVersion": probe["tla2tools"].get("tlcVersion"),
        "command": outcome.get("command"),
        "sanyExitCode": outcome.get("sanyExitCode"),
        "tlcExitCode": outcome.get("tlcExitCode"),
        "durationMs": outcome.get("durationMs"),
        "statesDistinct": parsed.get("statesDistinct", 0),
        "statesGenerated": parsed.get("statesGenerated", 0),
        "searchDepth": parsed.get("searchDepth"),
        "violatedRule": parsed.get("violatedRule"),
        "trace": parsed.get("trace") or [],
        "errors": parsed.get("errors") or [],
        "faultCalibration": fault_cal,
        "rawOutputRef": f"formal/{cid}/tlc.out",
        "reportRef": f"formal/{cid}/counterexample.md",
        "checkedAt": _utc_now(),
        "coverageStatus": cov_status,
        "coveredByCaseIds": [],
    }
    (check_dir / "counterexample.md").write_text(_render_counterexample_md(entry), encoding="utf-8")

    results["checks"] = [c for c in results["checks"] if c.get("checkId") != cid] + [entry]
    _write_json_atomic(results_path, results)

    findings = [f for f in findings_doc.get("findings") or [] if f.get("checkId") != cid]
    if entry["status"] == "COUNTEREXAMPLE":
        rule = entry.get("violatedRule") or {}
        rule_name = rule.get("name") or "Invariant"
        trace_steps = entry.get("trace") or []
        action_chain = " -> ".join(s["action"] for s in trace_steps if s.get("action")) or "见反例轨迹"
        finding_id = f"FV-{cid}"
        findings.append({
            "findingId": finding_id,
            "checkId": cid,
            "status": "COUNTEREXAMPLE",
            "violatedRule": rule_name,
            "violatedKind": rule.get("kind") or "invariant",
            "acIds": ac_list,
            "scenarioIds": scn_list or [f"SCN-{finding_id}"],
            "summary": f"TLC 检出破坏 {rule_name} 的反例（{len(trace_steps)} 步：{action_chain}）",
            "steps": trace_steps,
            "suggestedPreconditions": [f"构造使模型到达 {trace_steps[0]['action'] if trace_steps else 'Init'} 的业务前置数据"],
            "suggestedSteps": [f"步骤 {s['step']}：执行动作 {s['action']}（状态：{s['state'].replace(chr(10), '; ')}）" for s in trace_steps],
            "suggestedAssertions": [f"断言业务不变量 {rule_name} 不应被破坏，核对持久化状态与副作用次数"],
            "evidenceRef": f"formal/{cid}/counterexample.md",
            "disposition": "pending_case",
            "coveredByCaseIds": [],
        })
    findings_doc["findings"] = findings
    _write_json_atomic(findings_path, findings_doc)

    _update_manifest_formal_gate(run_dir, results)
    if entry["status"] in ("UNVERIFIED", "ERROR"):
        _upsert_notes_for_formal(run_dir, results, findings)

    exit_code = 0 if entry["status"] == "PASSED" else (1 if entry["status"] == "COUNTEREXAMPLE" else 2)
    return exit_code, {
        "status": entry["status"],
        "check": entry,
        "resultsPath": str(results_path),
        "findingsPath": str(findings_path),
    }


def _parse_kv_bindings(pairs: list[str] | None) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ValueError(f"参数格式应为 FINDING_ID=CASE-1,CASE-2：{pair}")
        fid, raw_cases = pair.split("=", 1)
        fid = fid.strip()
        case_ids = [c.strip() for c in raw_cases.split(",") if c.strip()]
        if not fid or not case_ids:
            raise ValueError(f"参数缺失 findingId 或 caseIds：{pair}")
        mapping[fid] = case_ids
    return mapping


def sync_cases(
    run_dir: Path,
    emit_scenarios: bool = False,
    emit_notes: bool = False,
    auto_match: bool = False,
    mark_covered: list[str] | None = None,
    reused: list[str] | None = None,
) -> tuple[int, dict]:
    run_dir = run_dir.resolve()
    results_path = run_dir / "formal/results.json"
    findings_path = run_dir / "cases/formal/findings.json"
    results = _read_json(results_path) or {"schemaVersion": 1, "checks": []}
    findings_doc = _read_json(findings_path) or {"schemaVersion": 1, "findings": []}
    findings = findings_doc.get("findings") or []

    cases_path = run_dir / "cases/cases.json"
    raw_cases = _read_json(cases_path)
    cases_list = raw_cases.get("cases") if isinstance(raw_cases, dict) else (raw_cases if isinstance(raw_cases, list) else [])
    cases_by_id = {c.get("caseId"): c for c in cases_list if isinstance(c, dict) and c.get("caseId")}

    covered_map = _parse_kv_bindings(mark_covered)
    reused_map = _parse_kv_bindings(reused)

    if emit_scenarios:
        scn_path = run_dir / "cases/scenarios.json"
        scenarios = _read_json(scn_path)
        if not isinstance(scenarios, list):
            scenarios = []
        known_sids = {s.get("scenarioId") for s in scenarios if isinstance(s, dict)}
        for item in findings:
            for sid in item.get("scenarioIds") or []:
                if sid not in known_sids:
                    scenarios.append({
                        "schemaVersion": 1,
                        "scenarioId": sid,
                        "title": item.get("summary") or f"形式化反例场景 {sid}",
                        "expected": "; ".join(item.get("suggestedAssertions") or ["满足模型不变量"]),
                        "baselineVersion": "formal-tlc",
                        "acIds": item.get("acIds") or [],
                        "preconditions": item.get("suggestedPreconditions") or [],
                        "formalFindingId": item.get("findingId"),
                    })
                    known_sids.add(sid)
        _write_json_atomic(scn_path, scenarios)

    for item in findings:
        fid = item.get("findingId")
        target_disposition = None
        bound_ids: list[str] | None = None
        if fid in covered_map:
            bound_ids = covered_map[fid]
            target_disposition = "new_case_added"
        elif fid in reused_map:
            bound_ids = reused_map[fid]
            target_disposition = "reused_existing"
        elif auto_match and cases_by_id:
            sids = set(item.get("scenarioIds") or [])
            cid = item.get("checkId")
            matched = []
            for case_id, case in cases_by_id.items():
                case_sids = set(case.get("scenarioIds") or [])
                refs_blob = json.dumps(
                    [case.get("steps"), case.get("assertions"), case.get("evidenceRefs")],
                    ensure_ascii=False,
                )
                if (sids & case_sids) or fid in refs_blob or (cid and cid in refs_blob):
                    matched.append(case_id)
            if matched:
                bound_ids = sorted(set(matched))
                target_disposition = "reused_existing" if item.get("disposition") == "reused_existing" else "new_case_added"

        if bound_ids is not None:
            missing_cases = [c for c in bound_ids if c not in cases_by_id]
            if missing_cases:
                raise ValueError(f"{fid} 引用的 caseId 不存在于 cases/cases.json：{missing_cases}")
            empty_cases = [
                c for c in bound_ids
                if not (cases_by_id[c].get("steps") and cases_by_id[c].get("assertions"))
            ]
            if empty_cases:
                raise ValueError(f"{fid} 引用的用例缺少步骤或断言：{empty_cases}")
            item["coveredByCaseIds"] = bound_ids
            item["disposition"] = target_disposition

    by_check = {item.get("checkId"): item for item in findings}
    for chk in results.get("checks") or []:
        cid = chk.get("checkId")
        if chk.get("status") == "COUNTEREXAMPLE":
            f_item = by_check.get(cid)
            if f_item and f_item.get("disposition") in ("new_case_added", "reused_existing") and f_item.get("coveredByCaseIds"):
                chk["coverageStatus"] = "COVERED"
                chk["disposition"] = f_item["disposition"]
                chk["coveredByCaseIds"] = f_item["coveredByCaseIds"]
            else:
                chk["coverageStatus"] = "PENDING_CASE"

    _write_json_atomic(findings_path, findings_doc)
    _write_json_atomic(results_path, results)
    _update_manifest_formal_gate(run_dir, results)

    notes_added = 0
    if emit_notes:
        notes_added = _upsert_notes_for_formal(run_dir, results, findings)

    pending = [f["findingId"] for f in findings if f.get("disposition") == "pending_case"]
    unverified = [c["checkId"] for c in results.get("checks") or [] if c.get("status") in ("UNVERIFIED", "ERROR")]
    all_closed = not pending and not unverified
    return (0 if all_closed else 2), {
        "status": "PASSED" if all_closed else "BLOCKED",
        "pendingFindings": pending,
        "unverifiedChecks": unverified,
        "notesAdded": notes_added,
        "findings": findings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="探测 Java 与 tla2tools.jar 状态")
    p_doc.add_argument("--state-dir", type=Path)

    p_inst = sub.add_parser("install", help="下载并缓存 tla2tools.jar 到 Argus 全局工具目录并做冒烟检查")
    p_inst.add_argument("--state-dir", type=Path)
    p_inst.add_argument("--url", default=TLA2TOOLS_URL)
    p_inst.add_argument("--sha256", default=TLA2TOOLS_SHA256)
    p_inst.add_argument("--force", action="store_true")

    p_run = sub.add_parser("run", help="运行 SANY + TLC 模型检查并提取反例轨迹")
    p_run.add_argument("run_dir", type=Path)
    p_run.add_argument("--spec", type=Path, required=True)
    p_run.add_argument("--config", type=Path)
    p_run.add_argument("--check-id")
    p_run.add_argument("--ac-ids", default="")
    p_run.add_argument("--scenario-ids", default="")
    p_run.add_argument("--fault-spec", type=Path)
    p_run.add_argument("--timeout", type=int, default=120)
    p_run.add_argument("--state-dir", type=Path)

    p_sync = sub.add_parser("sync-cases", help="将 TLC 反例或未验证状态同步到场景、用例与待确认事项")
    p_sync.add_argument("run_dir", type=Path)
    p_sync.add_argument("--emit-scenarios", action="store_true")
    p_sync.add_argument("--emit-notes", action="store_true")
    p_sync.add_argument("--auto-match", action="store_true")
    p_sync.add_argument("--mark-covered", action="append", default=[])
    p_sync.add_argument("--reused", action="append", default=[])

    args = parser.parse_args()
    try:
        if args.cmd == "doctor":
            rep = probe_toolchain(args.state_dir)
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0 if rep["status"] == "READY" else 2
        if args.cmd == "install":
            rep = install_tlc(args.state_dir, args.url, args.sha256, args.force)
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0 if rep["status"] == "READY" else 2
        if args.cmd == "run":
            code, rep = run_check(
                args.run_dir,
                args.spec,
                args.config,
                args.check_id,
                args.ac_ids.split(",") if args.ac_ids else [],
                args.scenario_ids.split(",") if args.scenario_ids else [],
                args.fault_spec,
                args.timeout,
                args.state_dir,
            )
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return code
        if args.cmd == "sync-cases":
            code, rep = sync_cases(
                args.run_dir,
                emit_scenarios=args.emit_scenarios,
                emit_notes=args.emit_notes,
                auto_match=args.auto_match,
                mark_covered=args.mark_covered,
                reused=args.reused,
            )
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return code
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "ERROR", "reason": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
