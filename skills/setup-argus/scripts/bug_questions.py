#!/usr/bin/env python3
"""Return the next blocking Bug-table questions; the host must call its real input tool."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from config_schema import ConfigError
from discovery import detect_bug_channels

DEFINITIONS = json.loads((Path(__file__).resolve().parents[1] / "references/bug-questions.json").read_text())["questions"]


def format_settled(publisher):
    """旧版问答把 CSV 排在首位，未经当前问答确认的 csv 视为待重选。"""
    return publisher.get("localFormat") == "xlsx" or publisher.get("csvConfirmed") is True


def format_choice(value):
    return {"localFormat": value, "csvConfirmed": True} if value == "csv" else {"localFormat": value}


def is_url(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"https", "http"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def _strip_recommended(label):
    for suffix in ("（推荐）", "（已检测到可用）"):
        if label.endswith(suffix):
            return label[:-len(suffix)]
    return label


def dynamic_options(key, available_channels):
    """按本机探测到的在线通道动态排序选项与推荐标记。"""
    options = [dict(o) for o in DEFINITIONS[key]["options"]]
    if key == "bug_destination":
        if available_channels:
            order = ("online", "local", "both")
            by_val = {o["value"]: o for o in options}
            ordered = [by_val[v] for v in order if v in by_val]
            ordered[0]["label"] = f"{_strip_recommended(ordered[0]['label'])}（推荐）"
            return ordered
        order = ("local", "online", "both")
        by_val = {o["value"]: o for o in options}
        ordered = [by_val[v] for v in order if v in by_val]
        ordered[0]["label"] = f"{_strip_recommended(ordered[0]['label'])}（推荐）"
        if "online" in by_val:
            by_val["online"]["description"] = "未检测到已安装的飞书/企微 CLI，需先配置对应 CLI 或 MCP。"
        return ordered
    if key == "online_platform" and available_channels:
        detected = set(available_channels)
        ordered = sorted(options, key=lambda o: (0 if o["value"] in detected else 1))
        for idx, opt in enumerate(ordered):
            if opt["value"] in detected:
                opt["description"] = opt["description"].rstrip("。") + "（已检测到可用）。"
                if idx == 0:
                    opt["label"] = f"{_strip_recommended(opt['label'])}（推荐）"
        return ordered
    return options


def _resolve_label_map(key, options):
    mapping = {}
    for o in DEFINITIONS[key]["options"]:
        mapping[o["label"]] = o["value"]
        mapping[_strip_recommended(o["label"])] = o["value"]
    for o in options:
        mapping[o["label"]] = o["value"]
        mapping[_strip_recommended(o["label"])] = o["value"]
    return mapping


def next_questions(state):
    if state.get("schemaVersion") != 1 or not isinstance(state.get("answers"), dict):
        raise ConfigError("invalid wizard state")
    available = detect_bug_channels(state.get("availableChannels"))
    answers = dict(state["answers"])
    rendered_options = {key: dynamic_options(key, available) for key in DEFINITIONS}
    for key in DEFINITIONS:
        value = answers.get(key)
        if isinstance(value, str):
            answers[key] = _resolve_label_map(key, rendered_options[key]).get(value, value)
    pending = []

    def choice(key):
        value = answers.get(key)
        if not value:
            pending.append(key)
            return None
        if not isinstance(value, str) or value not in {o["value"] for o in DEFINITIONS[key]["options"]}:
            raise ConfigError("invalid choice: " + key)
        return value

    destination = choice("bug_destination")
    overrides = {"schemaVersion": 1, "delivery": {"mode": destination, "requiresReadback": True}}
    publisher = {}
    if destination in {"online", "both"}:
        platform, action, fallback = choice("online_platform"), choice("table_action"), choice("failure_policy")
        if platform:
            publisher.update(provider="feishu" if platform == "feishu_cli" else "wecom", method="cli", enabled=True)
        overrides["delivery"]["onFailure"] = fallback
        if action == "existing" and answers.get("target_url") == "create":
            action = "create"
        publisher["tableAction"] = action
        if action == "existing":
            if is_url(answers.get("target_url")):
                publisher["targetUrl"] = answers["target_url"]
            else:
                pending.append("target_url")
        if action in {"create", "import"}:
            name = answers.get("table_name")
            if isinstance(name, str) and name.strip() and name not in {"custom", "paste"}:
                publisher["tableName"] = state.get("suggestedTableName", "Argus Bug 记录") if name == "suggested" else name.strip()
            else:
                pending.append("table_name")
        # Ask dependent target details only after platform/action/fallback have been answered.
        if not any(k in pending for k in ["online_platform", "table_action", "failure_policy"]):
            summary = choice("summary_location")
            if summary == "separate" and answers.get("summary_url") == "same_document":
                summary = "same_document"
            publisher["summaryLocation"] = summary
            if summary == "separate":
                if is_url(answers.get("summary_url")):
                    publisher["summaryUrl"] = answers["summary_url"]
                else:
                    pending.append("summary_url")
            publisher["evidencePolicy"] = choice("evidence_policy")
    if (destination in {"local", "both"} or publisher.get("tableAction") == "import"
            or overrides["delivery"].get("onFailure") == "local"):
        publisher.update(format_choice(choice("local_format")))
        if destination == "local":
            publisher.update(provider="local", method="local", tableAction="create", enabled=True)
    if pending:
        ids = list(dict.fromkeys(pending))[:3]
        questions, values = [], {}
        for key in ids:
            definition = DEFINITIONS[key]
            opts = rendered_options[key]
            prompt = definition["question"]
            if key == "table_name":
                prompt += " 建议名称：" + str(state.get("suggestedTableName", "Argus Bug 记录"))
            item = {"id": key, "header": definition["header"], "question": prompt,
                    "options": [{"label": o["label"], "description": o["description"]} for o in opts]}
            if "inputType" in definition:
                item["inputType"] = definition["inputType"]
            questions.append(item)
            values[key] = {o["label"]: o["value"] for o in opts}
        return {"schemaVersion": 1, "status": "AWAITING_USER", "questions": questions, "choiceValues": values,
                "detectedChannels": available}
    overrides["bugPublisher"] = publisher
    return {"schemaVersion": 1, "status": "CHOICES_COMPLETE", "projectOverrides": overrides,
            "capabilityStatus": "NOT_VERIFIED", "detectedChannels": available}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("state", type=Path, help="Private JSON with schemaVersion=1 and answers keyed by question ID")
    args = p.parse_args()
    try:
        result = next_questions(json.loads(args.state.read_text()))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "errorType": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
