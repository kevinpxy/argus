"""Read-only unified preflight check across setup-argus and all Argus sub-skills."""
import shutil
from pathlib import Path

from ensure_run import TARGET_STAGES, build_config_ui, private_files
from workspace import workspace_paths


def _check_dependencies(stage: str, platform: str | None) -> list[dict]:
    deps: list[dict] = []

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

    if stage not in TARGET_STAGES:
        return deps
    if platform in {"web", "both"}:
        add("node", "web-e2e-test", ("node",), "skills/web-e2e-test/references/playwright.md")
        add("npx", "web-e2e-test", ("npx",), "skills/web-e2e-test/references/playwright.md")
    if platform in {"mobile", "both"}:
        add("appium", "mobile-e2e-test", ("appium",), "skills/mobile-e2e-test/references/appium.md")
        add("adb", "mobile-e2e-test", ("adb",), "skills/mobile-e2e-test/references/appium.md", required=False)
        add("go-ios", "mobile-e2e-test", ("ios",), "skills/mobile-e2e-test/references/appium.md", required=False)
    return deps


def run_preflight(project: Path, host: str, stage: str, platform: str | None = None,
                  runtime_dir: Path | None = None, state_dir: Path | None = None,
                  project_id: str | None = None) -> dict:
    """只读汇总本阶段缺项：私有文件与基础工具。偏好不提问，未保存的项按默认值生效。"""
    paths = workspace_paths(project, host, runtime_dir, state_dir, project_id, allocate=False)
    pid = paths["projectId"]
    priv_files = private_files(paths["projectDir"], stage, platform, create_templates=False)
    incomplete_blocking = [f for f in priv_files if f["blocking"] and f["status"] != "FILLED"]
    deps = _check_dependencies(stage, platform)
    missing_req_deps = [d for d in deps if d["required"] and d["status"] == "MISSING"]

    reasons = []
    if incomplete_blocking:
        reasons.append("incomplete_private_files")
    if missing_req_deps:
        reasons.append("missing_dependencies")

    project_exists = not paths["projectDir"].is_symlink() and paths["projectDir"].is_dir()
    ui_info = build_config_ui(project, host, stage, platform, pid if project_exists else None,
                              runtime_dir, state_dir, reasons)

    if incomplete_blocking:
        action = {
            "mode": "web-form",
            "reason": "测试地址或账号未填，拉起本机配置页填写；受限时降级为终端向导",
            "webFormCommand": ui_info["webFormCommand"],
            "wizardCommand": ui_info["wizardCommand"],
        }
    elif missing_req_deps:
        action = {
            "mode": "authorize-dependencies",
            "reason": "配置已就绪，请就缺失依赖向用户取得安装授权",
            "missingDependencies": [d["name"] for d in missing_req_deps],
        }
    else:
        action = {"mode": "ready", "reason": "当前阶段所需私有文件与基础工具均已就绪"}

    return {
        "schemaVersion": 1,
        "status": "READY" if action["mode"] == "ready" else "NEEDS_INPUT",
        "host": host,
        "stage": stage,
        "platform": platform,
        "projectId": pid,
        "projectDir": str(paths["projectDir"]),
        "configPath": str(paths["configPath"]) if paths["configPath"] else None,
        "summary": {
            "incompletePrivateFilesCount": len(incomplete_blocking),
            "missingDependenciesCount": len(missing_req_deps),
        },
        "privateFiles": priv_files,
        "dependencies": deps,
        "configUi": ui_info,
        "recommendedAction": action,
    }
