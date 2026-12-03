#!/usr/bin/env python3
"""Upsert private bug/run tables and deliver the selected CSV or Excel format."""
import argparse
import csv
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import sys
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError
from datetime import datetime, timezone
from urllib.parse import urlparse
from urllib.request import url2pathname

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "setup-argus" / "scripts"))
from layout import is_run_location
import run_layout
from publication_config import resolve_publication

BUG_COLUMNS = {"priority": "优先级", "module": "模块", "title": "标题描述",
               "reproduction": "操作步骤", "evidence": "证据（截图）", "expected": "期望"}
BUG_COLUMN_WIDTHS = {"priority": 10, "module": 22, "title": 34,
                     "reproduction": 40, "evidence": 36, "expected": 34}
# 旧版累计表含序号、实际结果列；读取时兼容，下次写入即迁移为新表头。
LEGACY_BUG_HEADER = ["序号", "模块", "标题描述", "操作步骤", "证据（截图）", "期望", "实际结果", "优先级"]
THUMBNAIL_HEIGHT = 240  # 截图在单元格内的显示高度（像素），原图分辨率保留在工作簿中
RUN_COLUMNS = {"featureOverview": "测试功能概述", "caseCount": "用例数",
               "coverage": "覆盖率", "passRate": "通过率", "bugCount": "测试bug数",
               "incompleteCases": "未执行或失败的用例", "executor": "执行人",
               "executedAt": "执行时间"}
RUN_COLUMN_WIDTHS = {"featureOverview": 36, "caseCount": 10, "coverage": 18,
                     "passRate": 18, "bugCount": 12, "incompleteCases": 56,
                     "executor": 22, "executedAt": 26}
# 这些状态的用例不计入已执行，其余（含 failed、flaky）都算已执行。
UNEXECUTED = {"blocked", "skipped", "cancelled", "error"}
STATUS_LABELS = {"failed": "失败", "flaky": "不稳定", "blocked": "阻塞", "skipped": "跳过",
                 "cancelled": "取消", "error": "执行出错"}
# 失败用例的最终归因；脚本问题（test）须修复重跑，不能作为失败交付。
ATTRIBUTION_LABELS = {"product": "产品缺陷", "environment": "环境问题", "data": "数据问题", "unknown": "待复现"}
RAW_REASON_MARKER = re.compile(
    r"(?i)\b(?:missing\s+(?:capability|verified\s+slot|precondition\s+evidence)|"
    r"evidence_missing|blockedReason|AssertionError|TimeoutError|NoSuchElementException|WebDriverException)\b"
)
RAW_CAPABILITY_SLUG = re.compile(r"(?<![A-Za-z0-9_./@-])[a-z]{2,}(?:-[a-z0-9]{2,})+(?![A-Za-z0-9_./@-])")
CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")


def cell(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else str(value)
    if text.lstrip(" \t\r\n")[:1] in {"=", "+", "-", "@"} or text[:1] in {"\t", "\r", "\n"}:
        text = "'" + text
    return text


def read_bugs(path, metadata_path):
    if not path.exists() and not metadata_path.exists():
        return {}
    if not path.exists() or not metadata_path.exists():
        raise ValueError("bug table or private index is missing; preserve and review")
    records = json.loads(metadata_path.read_text())
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames not in (list(BUG_COLUMNS.values()), LEGACY_BUG_HEADER):
            raise ValueError("existing table header differs; preserve and review instead of overwriting")
        rows = list(reader)
    if len(rows) != len(records):
        raise ValueError("bug table and private index differ; preserve and review")
    result = {}
    for record, row in zip(records, rows):
        if None in row or any(value is None for value in row.values()):
            raise ValueError("malformed existing CSV row")
        if record["title"] != row[BUG_COLUMNS["title"]]:
            raise ValueError("bug rows were reordered or identifiers changed; preserve and review")
        fingerprint = record["fingerprint"]
        if not fingerprint or fingerprint in result:
            raise ValueError("duplicate or missing bug fingerprint")
        record.update({key: row[label] for key, label in BUG_COLUMNS.items()})
        result[fingerprint] = record
    return result


def write_bugs(path, metadata_path, rows):
    fd, temporary = tempfile.mkstemp(prefix="." + metadata_path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(list(rows.values()), stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, metadata_path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(BUG_COLUMNS.values()))
            writer.writeheader()
            for row in rows.values():
                writer.writerow({label: row[key] for key, label in BUG_COLUMNS.items()})
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    if read_bugs(path, metadata_path) != rows:
        raise ValueError("bug table readback mismatch")


def read_runs(path, metadata_path):
    if not path.exists() and not metadata_path.exists():
        return {}
    if not path.exists() or not metadata_path.exists():
        raise ValueError("run table or private index is missing; preserve and review")
    records = json.loads(metadata_path.read_text())
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != list(RUN_COLUMNS.values()):
            raise ValueError("existing run table header differs; preserve and review instead of overwriting")
        rows = list(reader)
    if len(rows) != len(records):
        raise ValueError("run table and private index differ; preserve and review")
    result = {}
    for record, row in zip(records, rows):
        if None in row or any(value is None for value in row.values()):
            raise ValueError("malformed existing run row")
        if any(record[key] != row[RUN_COLUMNS[key]] for key in ("featureOverview", "executedAt")):
            raise ValueError("run rows were reordered or identifiers changed; preserve and review")
        run_id = record["runId"]
        if not run_id or run_id in result:
            raise ValueError("duplicate or missing run ID")
        record.update({key: row[label] for key, label in RUN_COLUMNS.items()})
        result[run_id] = record
    return result


def write_runs(path, metadata_path, rows):
    fd, temporary = tempfile.mkstemp(prefix="." + metadata_path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(list(rows.values()), stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, metadata_path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(RUN_COLUMNS.values()))
            writer.writeheader()
            for row in rows.values():
                writer.writerow({label: row[key] for key, label in RUN_COLUMNS.items()})
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    if read_runs(path, metadata_path) != rows:
        raise ValueError("run table readback mismatch")


def ratio(numerator, denominator):
    if not denominator:
        return "0 / 0 (N/A)"
    percent = f"{100 * numerator / denominator:.1f}".rstrip("0").rstrip(".")
    return f"{numerator} / {denominator} ({percent}%)"


def delivery_csv(path, columns, rows):
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(columns.values()))
            writer.writeheader()
            writer.writerows({label: row[key] for key, label in columns.items()} for row in rows)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if list(csv.DictReader(stream)) != [{label: row[key] for key, label in columns.items()} for row in rows]:
            raise ValueError("delivery readback mismatch")


def validate_incomplete_reason(case_id, status, reason):
    """Ensure incomplete case reasons explain concrete conditions/phenomena in plain Chinese."""
    suffix = " (attribution)" if status == "failed" else ""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"{case_id}: needs a concrete Chinese reason for manual retest{suffix}")
    text = reason.strip()
    if RAW_REASON_MARKER.search(text) or RAW_CAPABILITY_SLUG.search(text):
        raise ValueError(
            f"{case_id}: reason contains raw runner/capability token ({text!r}); "
            f"rewrite into plain Chinese explaining the concrete blocking condition or failure phenomenon{suffix}"
        )
    if len(CJK_CHAR.findall(text)) < 8 or len(re.sub(r"\s+", "", text)) < 10:
        raise ValueError(
            f"{case_id}: reason is too brief ({text!r}); "
            f"explain the concrete missing condition, failure phenomenon, or impact in Chinese{suffix}"
        )
    return text


def normalize_reproduction(value):
    """Normalize bug reproduction steps from either a string or a list of strings."""
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if isinstance(value, list) and all(isinstance(step, str) for step in value):
        return "\n".join(step.replace("\r\n", "\n").replace("\r", "\n") for step in value)
    raise ValueError("bug reproduction must be a string or list of strings")


def evidence_local_path(entry, base_dir=None):
    """Resolve an evidence entry (file:// URI, absolute path, or relative path) to a local Path."""
    raw = entry.removeprefix("'").strip()
    if not raw or re.match(r"^https?://", raw, re.I):
        return None
    if re.match(r"^file://", raw, re.I):
        parsed = urlparse(raw)
        return Path(url2pathname(parsed.path)) if parsed.netloc in {"", "localhost"} else None
    candidate = Path(raw)
    if not candidate.is_absolute() and base_dir is not None:
        return (base_dir / candidate).resolve()
    return candidate


def normalize_evidence(value, run_dir, project_dir=None):
    """Extract screenshot entries and resolve local paths to browser-openable file:// URIs."""
    if isinstance(value, str):
        entries = [value]
    elif isinstance(value, list):
        entries = value
    else:
        raise ValueError("bug evidence must be a list or string")
    resolved = []
    for entry in entries:
        raw = entry if isinstance(entry, str) else entry.get("path", "") if isinstance(entry, dict) else ""
        if not isinstance(raw, str) or not re.search(r"\.(png|jpe?g|webp)(?:[?#].*)?$", raw, re.I):
            continue
        if re.match(r"^https?://", raw, re.I):
            resolved.append(raw)
            continue
        if re.match(r"^file://", raw, re.I):
            parsed = urlparse(raw)
            resolved.append(Path(url2pathname(parsed.path)).resolve().as_uri() if parsed.netloc in {"", "localhost"} else raw)
            continue
        candidate = Path(raw)
        if candidate.is_absolute():
            target = candidate.resolve()
        elif (run_dir / candidate).is_file():
            target = (run_dir / candidate).resolve()
        elif project_dir is not None and (project_dir / candidate).is_file():
            target = (project_dir / candidate).resolve()
        else:
            target = (run_dir / candidate).resolve()
        resolved.append(target.as_uri())
    return resolved


def image_size(data):
    """Return (format, width, height) for PNG/JPEG bytes, or None for other formats."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        return "png", int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        index = 2
        while index + 9 < len(data) and data[index] == 0xFF:
            marker, length = data[index + 1], int.from_bytes(data[index + 2:index + 4], "big")
            if marker in {0xC0, 0xC1, 0xC2}:
                return ("jpeg", int.from_bytes(data[index + 7:index + 9], "big"),
                        int.from_bytes(data[index + 5:index + 7], "big"))
            if length < 2:
                break
            index += 2 + length
    return None


def split_evidence(text, base_dir=None):
    """Split an evidence cell into embeddable screenshots and the paths left as text."""
    images, remaining = [], []
    for line in filter(None, text.split("\n")):
        path = evidence_local_path(line, base_dir)
        data = path.read_bytes() if path and path.is_file() else None
        info = image_size(data) if data else None
        if info and all(info[1:]):
            images.append((data, *info))
        else:
            remaining.append(line)
    return images, "\n".join(remaining)


def bug_sheet_values(row, key, base_dir=None):
    value = split_evidence(row[key], base_dir)[1] if key == "evidence" else row[key]
    return value or None


def check_workbook_content(path, bug_rows, summary_rows, base_dir=None):
    from openpyxl import load_workbook
    from zipfile import ZipFile
    workbook = load_workbook(path)
    try:
        for name, columns, rows in (("Bug列表", BUG_COLUMNS, bug_rows), ("测试汇总表", RUN_COLUMNS, summary_rows)):
            expected = [list(columns.values()), *[[bug_sheet_values(row, key, base_dir) for key in columns] for row in rows]]
            if name not in workbook.sheetnames or [list(row) for row in workbook[name].values] != expected:
                raise ValueError("workbook content differs; preserve and review")
    finally:
        workbook.close()
    with ZipFile(path) as archive:
        embedded = sum(name.startswith("xl/media/") for name in archive.namelist())
    if embedded != sum(len(split_evidence(row["evidence"], base_dir)[0]) for row in bug_rows):
        raise ValueError("workbook screenshots differ; preserve and review")


def embed_screenshots(sheet, column, row_index, images):
    """Place screenshots side by side inside one cell without requiring Pillow."""
    from openpyxl.drawing.image import Image
    from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
    from openpyxl.drawing.xdr import XDRPositiveSize2D
    from openpyxl.utils.units import pixels_to_EMU

    class RawImage(Image):
        def __init__(self, data, image_format, width, height):
            self.ref, self.format, self.width, self.height = data, image_format, width, height

        def _data(self):
            return self.ref

    offset = 4
    for data, image_format, width, height in images:
        shown = (max(1, round(width * THUMBNAIL_HEIGHT / height)), THUMBNAIL_HEIGHT)
        image = RawImage(data, image_format, *shown)
        image.anchor = OneCellAnchor(
            _from=AnchorMarker(col=column - 1, colOff=pixels_to_EMU(offset), row=row_index - 1, rowOff=pixels_to_EMU(4)),
            ext=XDRPositiveSize2D(pixels_to_EMU(shown[0]), pixels_to_EMU(shown[1])))
        sheet.add_image(image)
        offset += shown[0] + 4
    return offset


def delivery_xlsx(path, bug_rows, summary_rows, base_dir=None):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.worksheet.datavalidation import DataValidation
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, columns, rows in (("Bug列表", BUG_COLUMNS, bug_rows), ("测试汇总表", RUN_COLUMNS, summary_rows)):
        sheet = workbook.create_sheet(name)
        sheet.append(list(columns.values()))
        for row in rows:
            sheet.append([row[key] for key in columns])
        column_keys = list(columns)
        widths = BUG_COLUMN_WIDTHS if columns == BUG_COLUMNS else RUN_COLUMN_WIDTHS
        for index, column in enumerate(sheet.columns):
            key = column_keys[index]
            sheet.column_dimensions[column[0].column_letter].width = widths[key]
            for value in column:
                value.alignment = Alignment(wrap_text=True, vertical="top")
        if columns == BUG_COLUMNS:
            validation = DataValidation(type="list", formula1='"P0,P1,P2,P3"', allow_blank=True)
            sheet.add_data_validation(validation)
            validation.add("A2:A1048576")
            evidence_column = list(columns).index("evidence") + 1
            widest = 0
            for row_index, row in enumerate(rows, start=2):
                images, remaining = split_evidence(row["evidence"], base_dir)
                evidence_cell = sheet.cell(row_index, evidence_column)
                evidence_cell.value = remaining or None
                if remaining and "\n" not in remaining and re.match(r"^(?:file|https?)://", remaining, re.I):
                    evidence_cell.hyperlink = remaining
                if images:
                    widest = max(widest, embed_screenshots(sheet, evidence_column, row_index, images))
                    sheet.row_dimensions[row_index].height = (THUMBNAIL_HEIGHT + 8) * 0.75
            sheet.column_dimensions[sheet.cell(1, evidence_column).column_letter].width = max(
                BUG_COLUMN_WIDTHS["evidence"], widest / 7 + 1)
        sheet.freeze_panes = "A2"
    fd, temporary = tempfile.mkstemp(suffix=".xlsx", dir=path.parent)
    os.close(fd)
    try:
        workbook.save(temporary)
        check_workbook_content(temporary, bug_rows, summary_rows, base_dir)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def validate_receipt(receipt, run_config, local_format=None):
    """Validate actual delivery files before accepting local completion."""
    snapshot = json.loads(run_config.read_text())
    manifest_path = run_config.parent / "manifest.json"
    config = resolve_publication(snapshot, json.loads(manifest_path.read_text()) if manifest_path.exists() else {})
    frozen_format = config.get("bugPublisher", {}).get("localFormat")
    if frozen_format and local_format and frozen_format != local_format:
        raise ValueError("local format differs from frozen choice")
    selected = frozen_format or local_format
    if receipt.get("status") == "CSV_READY":
        raise ValueError("旧 CSV_READY 回执只验证了 CSV；用本 run 原交付输入重新运行 local_table.py")
    if (receipt.get("schemaVersion") != 1 or receipt.get("runId") != snapshot["runId"]
            or receipt.get("status") != "LOCAL_COMPLETED" or receipt.get("format") != selected
            or selected not in {"csv", "xlsx"}):
        raise ValueError("invalid local delivery receipt")
    if "bugFingerprints" in receipt:
        fingerprints = receipt["bugFingerprints"]
        if (not isinstance(fingerprints, list)
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in fingerprints)
                or len(set(fingerprints)) != len(fingerprints)
                or len(fingerprints) != receipt.get("deliveryBugRows")):
            raise ValueError("invalid delivered bug fingerprints")
    for key, columns, count in (("bugDelivery", BUG_COLUMNS, receipt.get("deliveryBugRows")),
                                 ("summaryDelivery", RUN_COLUMNS, receipt.get("deliveryRunRows"))):
        # 回执记相对 run 的路径；旧回执的绝对路径在迁移后失效，统一按文件名回到本 run 的交付目录。
        delivery_dir = run_layout.path(run_config.resolve().parent, "delivery")
        path = delivery_dir / Path(receipt[key]).name
        if (path.resolve().parent != delivery_dir
                or path.suffix != "." + selected or not path.is_file()
                or type(count) is not int or count < 0
                or (key == "summaryDelivery" and count != 1)
                or receipt.get("deliveryHashes", {}).get(path.name) != hashlib.sha256(path.read_bytes()).hexdigest()):
            raise ValueError("invalid local delivery file or hash")
        if selected == "csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
        else:
            from openpyxl import load_workbook
            workbook = load_workbook(path)
            try:
                sheet = workbook["Bug列表" if columns == BUG_COLUMNS else "测试汇总表"]
                rows = list(sheet.values)
                if columns == BUG_COLUMNS and not any(
                        rule.type == "list" and rule.formula1 == '"P0,P1,P2,P3"'
                        and "A2" in rule.sqref for rule in sheet.data_validations.dataValidation):
                    raise ValueError("missing priority dropdown")
                if any(not sheet.column_dimensions[column[0].column_letter].width for column in sheet.columns):
                    raise ValueError("missing column widths")
                if any(not value.alignment.wrap_text for row in sheet for value in row):
                    raise ValueError("missing automatic wrapping")
            finally:
                workbook.close()
        if (not rows or list(rows[0]) != list(columns.values()) or len(rows) != count + 1
                or any(len(row) != len(columns) for row in rows)):
            raise ValueError("invalid delivery headers or row count")
        if columns == RUN_COLUMNS and str(rows[1][4]) != str(receipt.get("deliveryBugRows")):
            raise ValueError("summary bug count differs from receipt")
    return receipt


def publish(run_config, data, fallback_approved=False, *, delivery_date, feature_name, local_format=None):
    try:
        if not isinstance(delivery_date, str) or not re.fullmatch(r"[0-9]{8}", delivery_date):
            raise ValueError("invalid delivery date")
        datetime.strptime(delivery_date, "%Y%m%d")
    except (ValueError, TypeError):
        raise ValueError("invalid delivery date")
    if not isinstance(feature_name, str) or not feature_name.strip() or len(feature_name) > 100 or re.search(r"[/\\\x00-\x1f]", feature_name) or feature_name in {".", ".."}:
        raise ValueError("invalid delivery feature name")
    snapshot = json.loads(run_config.read_text())
    if snapshot.get("schemaVersion") != 1 or data.get("schemaVersion") != 1:
        raise ValueError("unsupported version")
    run_id = snapshot["runId"]
    if data["runId"] != run_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", run_id):
        raise ValueError("run mismatch")
    sources = snapshot["sources"]
    state = Path(sources["stateRoot"]).resolve()
    project_id = sources["projectId"]
    if not re.fullmatch(r"[\w][\w.-]{0,127}", project_id) or project_id in {".", ".."}:
        raise ValueError("invalid project scope")
    projects = (state / "projects").resolve()
    project = Path(sources["projectDir"]).resolve()
    marker = project / ".project-id"
    if project.parent != projects or (project.name != project_id and
            (not marker.is_file() or marker.read_text().strip() != project_id)):
        raise ValueError("invalid project scope")
    table_dir = (project / "tables").resolve()
    expected = run_config.resolve()
    if (expected != run_layout.path(expected.parent, "config") or expected.parent.name != run_id
            or not is_run_location(project, expected.parent)
            or not table_dir.is_relative_to(state) or not expected.is_relative_to(state)
            or any((parent / ".git").exists() for parent in [table_dir, *table_dir.parents, expected.parent])):
        raise ValueError("tables must stay in the private scope outside Git repositories")
    try:
        executed = json.loads((expected.parent / "results.json").read_text())
        executed = executed if isinstance(executed, list) else executed.get("results")
    except (OSError, ValueError, AttributeError):
        executed = None
    if not executed:
        raise ValueError("run has no execution results.json; pass the execution gate first")
    manifest_path = run_config.parent / "manifest.json"
    config = resolve_publication(snapshot, json.loads(manifest_path.read_text()) if manifest_path.exists() else {})
    delivery = config["delivery"]
    selected_format = config.get("bugPublisher", {}).get("localFormat")
    if selected_format and local_format and selected_format != local_format:
        raise ValueError("local format differs from frozen choice")
    local_format = selected_format or local_format
    if local_format not in {"csv", "xlsx"}:
        raise ValueError("unsupported local format")
    if local_format == "xlsx":
        import openpyxl  # Check workbook support before updating cumulative tables.
    if (delivery["mode"] not in {"local", "both"} and delivery.get("onFailure", "ask") != "local"
            and config.get("bugPublisher", {}).get("tableAction") != "import" and not fallback_approved):
        raise ValueError("local fallback has not been selected")
    summary = data["summary"]
    if not isinstance(summary, dict) or not {"status", "scope", "coverage", "p0", "counts", "cleanup", "limitations",
                                            "featureOverview", "caseCount", "executedCount", "passedCount",
                                            "incompleteCases", "executor", "executedAt"}.issubset(summary):
        raise ValueError("incomplete run summary")
    planned, executed, passed = (summary[key] for key in ("caseCount", "executedCount", "passedCount"))
    incomplete = summary["incompleteCases"]
    if (any(type(n) is not int for n in (planned, executed, passed)) or not 0 <= passed <= executed <= planned
            or not isinstance(summary["featureOverview"], str) or not summary["featureOverview"].strip()
            or not isinstance(summary["executor"], str) or (executed > 0 and not summary["executor"].strip())
            or not isinstance(summary["executedAt"], str)
            or not summary["executedAt"].strip() or not isinstance(incomplete, list)
            or len(incomplete) != planned - passed
            or executed != planned - sum(isinstance(item, dict) and item.get("status") in UNEXECUTED
                                         for item in incomplete)
            or any(not isinstance(item, dict) or not isinstance(item.get("caseId"), str)
                   or not item["caseId"] or not isinstance(item.get("status"), str)
                   or not item["status"] for item in incomplete)
            or len({item["caseId"] for item in incomplete}) != len(incomplete)):
        raise ValueError("invalid run case counts or incomplete case list")
    if datetime.fromisoformat(summary["executedAt"]).tzinfo is None:
        raise ValueError("execution time must include a timezone")
    bugs = data["bugs"]
    for item in incomplete:
        attribution = item.get("attribution")
        if item["status"] == "failed" and attribution not in ATTRIBUTION_LABELS:
            raise ValueError(f'{item["caseId"]}: failed case needs attribution product/environment/data/unknown; '
                             "script-only failures must be fixed and rerun")
        if attribution == "product":
            matched = next(
                (bug for bug in bugs if bug.get("bugId") == item.get("bugId") and item["caseId"] in bug.get("caseIds", [])),
                None,
            )
            if not matched:
                raise ValueError(f'{item["caseId"]}: product attribution needs a bugId of this run linked to the case')
            if not isinstance(matched.get("title"), str) or not matched["title"].strip():
                raise ValueError(f'{item["caseId"]}: linked bug needs a nonempty title')
            if item.get("reason") is not None and str(item.get("reason")).strip():
                validate_incomplete_reason(item["caseId"], item["status"], item["reason"])
        else:
            validate_incomplete_reason(item["caseId"], item["status"], item.get("reason"))
    fingerprints = set()
    for bug in bugs:
        required = {"schemaVersion", "bugId", "fingerprint", "runId", "caseIds", "title", "severity", "status", "reproduction", "expected", "actual", "evidence", "analysis"}
        if (not required.issubset(bug) or bug["schemaVersion"] != 1 or bug["runId"] != run_id
                or not re.fullmatch(r"[0-9a-f]{64}", bug["fingerprint"]) or bug["fingerprint"] in fingerprints):
            raise ValueError("invalid or duplicate bug")
        if not isinstance(bug["caseIds"], list) or not bug["caseIds"] or any(not isinstance(cid, str) or not cid for cid in bug["caseIds"]):
            raise ValueError("bug case IDs must be a nonempty string list")
        fingerprints.add(bug["fingerprint"])
    delivery_dir = run_layout.path(run_config.resolve().parent, "delivery")
    if delivery_dir.is_symlink() or delivery_dir.resolve().parent != run_config.resolve().parent:
        raise ValueError("delivery directory must stay inside the private run")
    now = datetime.now(timezone.utc).isoformat()
    table_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    bug_path, run_path = table_dir / "bugs.csv", table_dir / "runs.csv"
    metadata_path = table_dir / "bugs.meta.json"
    runs_metadata_path = table_dir / "runs.meta.json"
    with (table_dir / ".publish.lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        run_dir = run_config.resolve().parent
        existing = read_bugs(bug_path, metadata_path)
        runs = read_runs(run_path, runs_metadata_path)
        for bug in bugs:
            previous = existing.get(bug["fingerprint"])
            item = dict(previous) if previous else {"fingerprint": bug["fingerprint"]}
            item.update({key: cell(bug[key]) for key in BUG_COLUMNS if key in bug})
            item["title"] = cell(bug["title"])
            item["reproduction"] = cell(normalize_reproduction(bug["reproduction"]))
            item["expected"] = cell(bug["expected"])
            screenshots = normalize_evidence(bug["evidence"], run_dir, project)
            item["rawEvidence"] = bug["evidence"]
            item["evidence"] = cell("\n".join(screenshots))
            item["actual"] = cell(bug["actual"])
            item["notes"] = cell(bug.get("notes", {"actual": bug["actual"], "analysis": bug["analysis"]}))
            item["createdAt"] = previous["createdAt"] if previous else cell(bug.get("createdAt", bug.get("firstSeenAt", now)))
            for key in BUG_COLUMNS:
                item.setdefault(key, "")
            run_ids = json.loads(previous["runIds"]) if previous else []
            item["runIds"] = cell(sorted(set(run_ids + [run_id])))
            case_ids = json.loads(previous["caseIds"]) if previous else []
            item["caseIds"] = cell(sorted(set(case_ids + bug["caseIds"])))
            item["firstSeenAt"] = previous["firstSeenAt"] if previous else cell(bug.get("firstSeenAt", now))
            item["lastSeenAt"] = cell(bug.get("lastSeenAt", now))
            if previous:
                # Preserve human triage and the original stable ID when a failure recurs.
                for key in ["bugId", "status", "priority", "assignee", "notes"]:
                    if previous.get(key):
                        item[key] = previous[key]
            else:
                item["bugId"] = cell(bug["bugId"])
            existing[bug["fingerprint"]] = item
        bug_titles = {bug["bugId"]: bug["title"].strip() for bug in bugs}

        def incomplete_label(item):
            label = STATUS_LABELS.get(item["status"], item["status"])
            if item.get("attribution") == "product":
                title = bug_titles[item["bugId"]]
                detail = item.get("reason", "").strip() if isinstance(item.get("reason"), str) else ""
                summary_text = f"{title}；{detail}" if detail and detail not in title else title
                return f'{item["caseId"]}（{label}·产品缺陷：{summary_text}）'
            if item.get("attribution"):
                label += "·" + ATTRIBUTION_LABELS[item["attribution"]]
            return f'{item["caseId"]}（{label}：{item["reason"].strip()}）'
        runs[run_id] = {"runId": run_id, "featureOverview": cell(summary["featureOverview"]),
                        "caseCount": str(planned), "coverage": ratio(executed, planned),
                        "passRate": ratio(passed, executed), "bugCount": str(len(bugs)),
                        "incompleteCases": cell("\n".join(map(incomplete_label, incomplete)) or "无"),
                        "executor": cell(summary["executor"]), "executedAt": cell(summary["executedAt"]),
                        "summary": summary}
        write_bugs(bug_path, metadata_path, existing)
        write_runs(run_path, runs_metadata_path, runs)
        delivery_dir = run_layout.path(run_config.resolve().parent, "delivery")
        delivery_dir.mkdir(mode=0o700, exist_ok=True)
        bug_delivery = delivery_dir / f"{delivery_date}-{feature_name}-Bug列表.{local_format}"
        summary_delivery = delivery_dir / f"{delivery_date}-{feature_name}-测试汇总表.{local_format}"
        if local_format == "csv":
            delivery_csv(bug_delivery, BUG_COLUMNS, [existing[bug["fingerprint"]] for bug in bugs])
            delivery_csv(summary_delivery, RUN_COLUMNS, [runs[run_id]])
        else:
            bug_delivery = summary_delivery = delivery_dir / f"{delivery_date}-{feature_name}-测试报告.xlsx"
            expected_bugs = [existing[bug["fingerprint"]] for bug in bugs]
            previous_path = run_layout.path(run_config.resolve().parent, "localReceipt")
            previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
            if (bug_delivery.exists() and previous.get("deliveryHashes", {}).get(bug_delivery.name)
                    != hashlib.sha256(bug_delivery.read_bytes()).hexdigest()):
                check_workbook_content(bug_delivery, expected_bugs, [runs[run_id]], run_dir)
            else:
                delivery_xlsx(bug_delivery, expected_bugs, [runs[run_id]], run_dir)
        delivery_rel = run_layout.rel(run_config.resolve().parent, "delivery")
        receipt = {"schemaVersion": 1, "runId": run_id, "status": "LOCAL_COMPLETED", "format": local_format, "onlineStatus": "NOT_CONFIRMED",
                   "bugTable": str(bug_path), "runTable": str(run_path), "bugDelivery": f"{delivery_rel}/{bug_delivery.name}", "summaryDelivery": f"{delivery_rel}/{summary_delivery.name}", "bugRows": len(existing), "runRows": len(runs),
                   "deliveryBugRows": len(bugs), "deliveryRunRows": 1, "bugFingerprints": sorted(fingerprints),
                   "deliveryHashes": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in [bug_delivery, summary_delivery]},
                   "hashes": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in [bug_path, run_path]}}
        validate_receipt(receipt, run_config, local_format)
        receipt_path = run_layout.path(run_config.resolve().parent, "localReceipt")
        fd, temporary = tempfile.mkstemp(prefix=".local-publish.", dir=receipt_path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, receipt_path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-config", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True, help="schemaVersion/runId/bugs/summary JSON")
    p.add_argument("--delivery-date", required=True, help="Frozen delivery date YYYYMMDD")
    p.add_argument("--feature-name", required=True, help="Frozen feature name for this run")
    p.add_argument("--local-format", choices=("csv", "xlsx"), help="Explicit fallback choice when the frozen config has no local format")
    p.add_argument("--fallback-approved", action="store_true", help="Use only after the user selected local fallback for this run")
    args = p.parse_args()
    try:
        result = publish(args.run_config, json.loads(args.input.read_text()), args.fallback_approved, delivery_date=args.delivery_date, feature_name=args.feature_name, local_format=args.local_format)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError, ImportError, BadZipFile, ParseError, EOFError) as exc:
        print(json.dumps({"schemaVersion": 1, "status": "BLOCKED", "errorType": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
