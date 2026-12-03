"""run 目录内的文件位置，所有技能脚本从这里取路径；只依赖标准库，harness 在测试 venv 里也能导入。

第 2 版按用途分目录：gates/ 门禁与评审回执，env/ 环境探测，raw/ runner 原始输出，
evidence/<caseId>/ 单条用例的证据，out/ 报告与交付。第 1 版是旧的平铺布局。
旧 run 原样保留：门禁回执的哈希锁定了文件内容及其中的相对路径，搬动会破坏校验。
版本以快照文件名区分：新 run 写 run-config.json，旧 run 仍是 argus-model.json。
"""
from pathlib import Path

LATEST = 2
# key: (第 1 版, 第 2 版)；{case}、{n}、{device}、{ext} 由调用方填入。
FILES = {
    "config": ("argus-model.json", "run-config.json"),
    "designReceipt": ("evidence/design-gate-receipt.json", "gates/design-gate-receipt.json"),
    "caseReviewBaseline": ("evidence/case-review-baseline.json", "gates/case-review-baseline.json"),
    "caseReviewSnapshot": ("evidence/case-review-baseline-cases.json", "gates/case-review-baseline-cases.json"),
    "caseReviewReceipt": ("evidence/case-review-receipt.json", "gates/case-review-receipt.json"),
    "caseReviewDiff": ("evidence/case-review-diff.json", "gates/case-review-diff.json"),
    "interactionReview": ("evidence/interaction-review.json", "gates/interaction-review.json"),
    "probe": ("evidence/probe.json", "env/probe.json"),
    "inventory": ("evidence/mobile-inventory.json", "env/mobile-inventory.json"),
    "capabilities": ("capabilities.json", "env/capabilities.json"),
    "doctor": ("doctor.md", "env/doctor.md"),
    "explorationPlan": ("evidence/exploration-plan.json", "raw/exploration-plan.json"),
    "pageMap": ("evidence/page-map.json", "raw/page-map.json"),
    "appiumResults": ("evidence/appium-results.json", "raw/appium-results.json"),
    "playwrightResults": ("evidence/playwright-results.json", "raw/playwright-results.json"),
    "sessions": ("evidence/sessions", "raw/sessions"),
    "appium": ("evidence/appium", "raw/appium"),
    "wda": ("evidence/wda", "raw/wda"),
    "network": ("evidence/network", "raw/network"),
    "caseEvidenceRoot": ("evidence/cases", "evidence"),
    "caseEvidence": ("evidence/cases/{case}", "evidence/{case}"),
    "precondition": ("evidence/preconditions/{case}.json", "evidence/{case}/precondition.json"),
    "dbAssert": ("evidence/db-assert/{case}.json", "evidence/{case}/db-assert.json"),
    "diagnosis": ("evidence/diagnosis/{case}-{n}.md", "evidence/{case}/diagnosis-{n}.md"),
    "resultTable": ("cases/results{ext}", "out/results{ext}"),
    "report": ("report.md", "out/report.md"),
    "delivery": ("delivery", "out"),
    "localReceipt": ("local-publish.json", "out/local-publish.json"),
    "onlineReceipt": ("publish.json", "out/publish.json"),
}


def version(run_dir):
    """有 run-config.json 快照的是第 2 版，其余按旧布局读写；ensure-run 总是先写快照。"""
    return LATEST if (Path(run_dir) / FILES["config"][1]).is_file() else 1


def rel(run_dir, key, **fields):
    """相对 run 目录的 POSIX 路径，写进 JSON 回执时用它。"""
    return FILES[key][version(run_dir) - 1].format(**fields)


def path(run_dir, key, **fields):
    return Path(run_dir) / rel(run_dir, key, **fields)
