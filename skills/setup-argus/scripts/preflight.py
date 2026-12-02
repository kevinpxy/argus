"""Read-only unified preflight check across setup-argus and all Argus sub-skills."""
import shutil
from pathlib import Path

from bug_questions import DEFINITIONS as BUG_QUESTIONS, format_settled, next_questions as next_bug_questions
from config_schema import agent_settings, load_json
from discovery import detect_bug_channels
from ensure_run import (BUG_STAGES, SETTINGS, TARGET_STAGES, asked, build_config_ui,
                        preset_question, private_files, recommended_patches)
from workspace import workspace_paths


def _effective_skills(stage: str, platform: str | None, skills: tuple[str, ...]) -> tuple[str, ...]:
    merged = set(skills or ())
    if stage == "cases":
        merged.add("cases")
    if stage in TARGET_STAGES:
        if platform in {"web", "both"}:
            merged.add("web")
        if platform in {"mobile", "both"}:
            merged.add("mobile")
    if stage in BUG_STAGES:
        merged.add("bug")
    return tuple(sorted(merged))


def _check_dependencies(skills: tuple[str, ...]) -> list[dict]:
    deps: list[dict] = []
    skill_set = set(skills)

    def add(name: str, skill: str, binaries: tuple[str, ...], doc: str, required: bool = True):
        found = next((shutil.which(b) for b in binaries if shutil.which(b)), None)
        deps.append({
            "name": name,
            "skill": skill,
            "required": required,
            "status": "FOUND_NOT_VERIFIED" if found else "MISSING",
            "path": found,
            "needsAuthorization": found is None,
            "doc": doc,
        })

    if "web" in skill_set:
        add("node", "web-e2e-test", ("node",), "skills/web-e2e-test/references/playwright.md")
        add("npx", "web-e2e-test", ("npx",), "skills/web-e2e-test/references/playwright.md")
    if "mobile" in skill_set:
        add("appium", "mobile-e2e-test", ("appium",), "skills/mobile-e2e-test/references/appium.md")
        add("adb", "mobile-e2e-test", ("adb",), "skills/mobile-e2e-test/references/appium.md", required=False)
        add("go-ios", "mobile-e2e-test", ("ios",), "skills/mobile-e2e-test/references/appium.md", required=False)
    if "performance" in skill_set:
        add("k6", "performance-test", ("k6",), "skills/performance-test/SKILL.md")
        add("sysbench", "performance-test", ("sysbench",), "skills/performance-test/SKILL.md", required=False)
    if "security" in skill_set:
        add("zap", "security-test", ("zap.sh", "zaproxy", "docker"), "skills/security-test/SKILL.md")
    return deps


def run_preflight(project: Path, host: str, stage: str, platform: str | None = None,
                  runtime_dir: Path | None = None, state_dir: Path | None = None,
                  project_id: str | None = None, skills: tuple[str, ...] = (),
                  available_channels=None, case_format: str | None = None) -> dict:
    """只读汇总本阶段及所选子技能的全部缺项：设置、私有文件、依赖与推荐交互通道。"""
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=False)
    pid = paths["projectId"]
    saved = agent_settings(load_json(paths["configPath"])) if paths["configPath"] else {"schemaVersion": 1, "projects": {}}
    runtime = {k: v for k, v in saved.items() if k != "projects"}
    project_entry = saved["projects"].get(pid, {})
    eff_skills = _effective_skills(stage, platform, skills)
    detected_channels = detect_bug_channels(available_channels)

    questions = []
    for definition in SETTINGS:
        key = definition["id"]
        if (stage not in definition["stages"]
                or not definition.get("applies", lambda _: True)(project)
                or definition["answered"](runtime, project_entry)
                or (key == "case_format" and case_format is not None)):
            continue
        questions.append(asked(definition))
    if stage in BUG_STAGES and "mode" not in project_entry.get("delivery", {}):
        bug_answers = {}
        if format_settled(project_entry.get("bugPublisher", {})):
            bug_answers["local_format"] = project_entry["bugPublisher"]["localFormat"]
        bug = next_bug_questions({"schemaVersion": 1, "suggestedTableName": f"{pid} Bug 记录",
                                  "availableChannels": detected_channels, "answers": bug_answers})
        if bug["status"] == "AWAITING_USER":
            questions.extend(bug["questions"])
    elif stage in BUG_STAGES and "mode" in project_entry.get("delivery", {}):
        publisher = project_entry.get("bugPublisher", {})
        if (project_entry["delivery"]["mode"] in {"local", "both"}
                or publisher.get("tableAction") == "import"
                or project_entry["delivery"].get("onFailure") == "local") and not format_settled(publisher):
            questions.append(asked({"id": "local_format", **BUG_QUESTIONS["local_format"]}))

    priv_files = private_files(paths["projectDir"], stage, platform, create_templates=False, skills=eff_skills)
    incomplete_blocking = [f for f in priv_files if f["blocking"] and f["status"] != "FILLED"]
    deps = _check_dependencies(eff_skills)
    missing_req_deps = [d for d in deps if d["required"] and d["status"] == "MISSING"]

    reasons = []
    if questions:
        reasons.append("missing_settings")
    if incomplete_blocking:
        reasons.append("incomplete_private_files")
    if missing_req_deps:
        reasons.append("missing_dependencies")

    project_exists = not paths["projectDir"].is_symlink() and paths["projectDir"].is_dir()
    ui_info = build_config_ui(
        project, host, stage, platform, pid if project_exists else None,
        runtime_dir, state_dir, reasons, skills=eff_skills,
    )
    _, summary_parts = recommended_patches(project, stage, runtime, project_entry, case_format)
    use_preset = (len(questions) > 3
                  or (stage in BUG_STAGES and "mode" not in project_entry.get("delivery", {}) and len(questions) >= 3)
                  or (bool(incomplete_blocking) and len(questions) >= 2))

    if not questions and not incomplete_blocking and not missing_req_deps:
        action = {"mode": "ready", "reason": "当前阶段所需配置、私有文件与基础工具均已就绪"}
    elif incomplete_blocking or use_preset or any(s in eff_skills for s in ("performance", "security")):
        action = {
            "mode": "web-form",
            "reason": "存在需本机安全填写的私有文件或多项待配置，优先拉起本地配置页一次完成；受限时降级为终端向导或宿主问答",
            "webFormCommand": ui_info["webFormCommand"],
            "wizardCommand": ui_info["wizardCommand"],
        }
    elif questions:
        action = {
            "mode": "ask-user",
            "reason": "仅缺少量非敏感偏好，直接用宿主问答工具一轮确认",
            "questions": questions[:3],
            "webFormCommand": ui_info["webFormCommand"],
            "wizardCommand": ui_info["wizardCommand"],
        }
    else:
        action = {
            "mode": "authorize-dependencies",
            "reason": "配置已就绪，请就缺失依赖向用户取得安装授权",
            "missingDependencies": [d["name"] for d in missing_req_deps],
        }

    return {
        "schemaVersion": 1,
        "status": "READY" if action["mode"] == "ready" else "NEEDS_INPUT",
        "host": host,
        "stage": stage,
        "platform": platform,
        "skills": list(eff_skills),
        "projectId": pid,
        "projectDir": str(paths["projectDir"]),
        "configPath": str(paths["configPath"]) if paths["configPath"] else None,
        "summary": {
            "missingSettingsCount": len(questions),
            "incompletePrivateFilesCount": len(incomplete_blocking),
            "missingDependenciesCount": len(missing_req_deps),
        },
        "detectedCapabilities": {"onlineBugChannels": detected_channels},
        "settings": {
            "status": "NEEDS_INPUT" if questions else "READY",
            "questions": [asked(preset_question(summary_parts, bool(incomplete_blocking)))] if use_preset else questions[:3],
            "allMissingIds": [q["id"] for q in questions],
            "presetAvailable": use_preset,
        },
        "privateFiles": priv_files,
        "dependencies": deps,
        "configUi": ui_info,
        "recommendedAction": action,
    }
