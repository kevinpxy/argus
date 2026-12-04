import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import case_reuse
import lifecycle
import next_step
import phase_gate
from test_design import confirm_db_checks, write_cases


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def make_suite(count=44, feature="品牌查重"):
    """Build a realistic multi-rule, multi-case suite (default 44 cases across 15 rules)."""
    n_rules = min(15, count)
    rules = [{"id": f"R{i}", "ref": f"3.{i}", "text": f"品牌查重规则 {i} 须按阈值与状态筛选"} for i in range(1, n_rules + 1)]
    cases = []
    for idx in range(1, count + 1):
        rule_id = f"R{((idx - 1) % n_rules) + 1}"
        cases.append({
            "id": f"TC-{idx:03d}",
            "group": f"分组{((idx - 1) // 10) + 1}",
            "title": f"正向-品牌查重校验场景{idx:03d}",
            "priority": "P0" if idx <= 10 else "P1",
            "rules": [rule_id],
            "preconditions": [f"已登录并打开品牌查重页面（样本{idx:03d}）"],
            "steps": [f"输入品牌关键词{idx:03d}并点击查询"],
            "expected": [f"列表展示精确匹配的查重卡片{idx:03d}且计数为 1"],
        })
    return {
        "feature": feature,
        "version": "V1.0",
        "source": "brand-dedup-prd.md",
        "rules": rules,
        "cases": cases,
        "codeSurvey": {"skipped": "经检索确认为独立查重模块，未改动既有行为"},
    }


def run_cli(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / script), *args],
        capture_output=True,
        text=True,
    )


def gate_gaps(run_dir: Path, phase: str) -> list[str]:
    gate = phase_gate.Gate(run_dir)
    try:
        getattr(gate, phase)()
    except ValueError as exc:
        gate.gaps.append(str(exc))
    return gate.gaps


class CaseReuseAndSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = Path(self.tmp.name).resolve() / "runs"
        self.runs.mkdir(parents=True)

    def init_run(
        self,
        run_id: str,
        *,
        project_id="proj-brand",
        prd_hash="a" * 64,
        revision="origin/main@abc1234",
        reused_from=None,
        case_format="xlsx",
        platforms=None,
        required_matrix=None,
        require_human_review=True,
    ) -> Path:
        run_dir = self.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        cfg = {
            "schemaVersion": 1,
            "runId": run_id,
            "config": {
                "defaultEffort": "session",
                "caseFormat": case_format,
                "execution": {"requireHumanCaseReview": require_human_review},
                "roles": {"case_review": {"mode": "delegate", "model": "inherit-parent"}},
            },
        }
        write_json(run_dir / "argus-model.json", cfg)
        source = {"prdHash": prd_hash, "revision": revision}
        if reused_from is not None:
            source["reusedFrom"] = reused_from
        manifest = {
            "schemaVersion": 1,
            "runId": run_id,
            "projectId": project_id,
            "runConfigHash": lifecycle.file_hash(run_dir / "argus-model.json"),
            "source": source,
            "state": "initialized",
            "gates": {},
        }
        if platforms is not None:
            manifest["platforms"] = platforms
        if required_matrix is not None:
            manifest["requiredMatrix"] = required_matrix
        write_json(run_dir / "manifest.json", manifest)
        return run_dir

    def approve_run(self, run_dir: Path, doc: dict, *, fmt="xlsx", review_round=1, recorded_at="2026-11-27T10:00:00+08:00",
                    reviewed=True):
        write_cases(run_dir, doc=doc, fmt=fmt, reviewed=reviewed)
        self.assertEqual(phase_gate.complete_design(run_dir).gaps, [])
        raw_rel = f"cases/review/{review_round}/raw.json"
        write_json(run_dir / raw_rel, {"role": "user", "text": "用例评审通过，可以继续验证"})
        res = run_cli(
            "lifecycle.py", str(run_dir), "approve",
            "--raw", raw_rel,
            "--actor", "reviewer-a",
            "--recorded-at", recorded_at,
            "--source-ref", f"host-message:approve-{review_round}",
            "--round", str(review_round),
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        confirm_db_checks(run_dir)
        return json.loads(res.stdout)

    def test_approve_freezes_immutable_snapshot_and_preserves_prior_rounds(self):
        doc = make_suite(count=4)
        android = self.init_run("run-android", platforms=["mobile"])
        out1 = self.approve_run(android, doc, review_round=1)
        self.assertEqual(out1["snapshotDir"], "cases/review/1/snapshot")

        manifest = json.loads((android / "manifest.json").read_text(encoding="utf-8"))
        snap = manifest["gates"]["humanCaseReview"]["snapshot"]
        self.assertEqual(snap["casesRef"], "cases/review/1/snapshot/cases/cases.json")
        self.assertEqual(snap["reviewRef"], "cases/review/1/snapshot/cases/品牌查重用例(V1.0).xlsx")
        self.assertIn("designReceiptRef", snap)
        self.assertIn("caseReviewReceiptRef", snap)
        for rel in snap["hashes"]:
            self.assertTrue((android / rel).is_file(), rel)

        # Tampering with frozen snapshot blocks review gate
        snap_cases = android / snap["casesRef"]
        orig_bytes = snap_cases.read_bytes()
        snap_cases.write_text("tampered", encoding="utf-8")
        self.assertTrue(any("changed approved snapshot" in g for g in gate_gaps(android, "review")))
        snap_cases.unlink()
        self.assertTrue(any("missing approved snapshot" in g for g in gate_gaps(android, "review")))
        snap_cases.write_bytes(orig_bytes)
        self.assertEqual(gate_gaps(android, "review"), [])

        # Round 2 approval freezes its own snapshot without clobbering round 1
        doc2 = copy.deepcopy(doc)
        doc2["cases"][0]["expected"] = ["列表展示精确匹配的查重卡片001且计数为 1（第2轮修订）"]
        out2 = self.approve_run(android, doc2, review_round=2, recorded_at="2026-11-28T10:00:00+08:00")
        self.assertEqual(out2["snapshotDir"], "cases/review/2/snapshot")
        self.assertEqual((android / "cases/review/1/snapshot/cases/cases.json").read_bytes(), orig_bytes)
        self.assertNotEqual(
            (android / "cases/review/2/snapshot/cases/cases.json").read_bytes(),
            orig_bytes,
        )

    def test_scenario_1_exact_reuse_for_ios_skips_both_reviews_and_preserves_android(self):
        doc = make_suite(count=44)
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc, review_round=4)
        # Simulate existing Android execution evidence that must remain untouched
        android_results = [{"caseId": c["id"], "status": "passed"} for c in doc["cases"]]
        write_json(android / "results.json", android_results)
        (android / "evidence/android-screen.png").parent.mkdir(parents=True, exist_ok=True)
        (android / "evidence/android-screen.png").write_bytes(b"android-png")
        android_results_before = (android / "results.json").read_bytes()

        ios = self.init_run(
            "run-ios",
            reused_from="run-android",
            platforms=["mobile"],
            required_matrix=["ios"],
        )
        # next_step immediately guides to reuse_approval without asking to rewrite or re-review cases
        step_before = next_step.inspect_run(ios)
        self.assertEqual(step_before["currentStage"], "reuse_approval")
        self.assertIn("reuse-approval", step_before["nextCommand"])
        self.assertEqual(step_before["reuse"]["status"], "REUSABLE_EXACT")

        chk = run_cli("lifecycle.py", str(ios), "check-reuse")
        self.assertEqual(chk.returncode, 0, chk.stdout)
        chk_data = json.loads(chk.stdout)
        self.assertEqual(chk_data["status"], "REUSABLE_EXACT")
        self.assertTrue(chk_data["diff"]["identical"])
        self.assertTrue(chk_data["scopeCovered"])

        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "今天用品牌查重用例跑 iOS 端"})
        res = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:ios-run",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["status"], "PASSED")
        self.assertEqual(payload["approvalMode"], "reused")
        self.assertEqual(payload["cases"], 44)

        # No independent review baseline or subagent spawned; reused receipt recorded
        self.assertFalse((phase_gate.run_layout.path(ios, "caseReviewBaseline")).exists())
        cr_receipt = json.loads((phase_gate.run_layout.path(ios, "caseReviewReceipt")).read_text(encoding="utf-8"))
        self.assertEqual(cr_receipt["mode"], "reused")
        self.assertEqual(cr_receipt["reusedFrom"], "run-android")

        # Both design and review gates pass cleanly; next_step advances straight to iOS target prep
        self.assertEqual(gate_gaps(ios, "design"), [])
        self.assertEqual(gate_gaps(ios, "review"), [])
        step_after = next_step.inspect_run(ios)
        self.assertEqual(step_after["currentStage"], "target")
        self.assertIn("review", step_after["completed"])

        # iOS target gate is still independently enforced (not bypassed)
        self.assertTrue(gate_gaps(ios, "target"))

        # Android run stays completely untouched
        self.assertEqual((android / "results.json").read_bytes(), android_results_before)
        self.assertEqual((android / "evidence/android-screen.png").read_bytes(), b"android-png")

    def test_scenario_1b_platform_scope_expansion_requires_confirmation_only(self):
        doc = make_suite(count=6)
        android = self.init_run("run-android", platforms=["mobile"], required_matrix=["android"])
        self.approve_run(android, doc)

        # Missing requiredMatrix on child blocks because parent explicitly locked ["android"]
        ios_no_matrix = self.init_run("run-ios-nomatrix", reused_from="run-android", platforms=["mobile"])
        write_json(ios_no_matrix / "cases/review/1/raw.json", {"role": "user", "text": "跑 iOS"})
        blocked_nomatrix = run_cli(
            "lifecycle.py", str(ios_no_matrix), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:1",
            "--confirm-scope-expansion",
        )
        self.assertEqual(blocked_nomatrix.returncode, 2)
        self.assertIn("manifest.requiredMatrix", json.loads(blocked_nomatrix.stdout)["reason"])

        # Explicit requiredMatrix=["ios"] triggers REUSABLE_SCOPE_EXPANSION
        ios = self.init_run("run-ios", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        chk = json.loads(run_cli("lifecycle.py", str(ios), "check-reuse").stdout)
        self.assertEqual(chk["status"], "REUSABLE_SCOPE_EXPANSION")
        self.assertEqual(chk["parentMatrix"], ["android"])
        self.assertEqual(chk["addedMatrix"], ["ios"])
        self.assertTrue(chk["diff"]["identical"])

        step = next_step.inspect_run(ios)
        self.assertEqual(step["currentStage"], "reuse_approval")
        self.assertIn("--confirm-scope-expansion", step["nextCommand"])

        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "确认新增 iOS 平台范围，沿用原用例执行"})
        without_flag = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:ios-scope",
        )
        self.assertEqual(without_flag.returncode, 2)
        self.assertIn("--confirm-scope-expansion", json.loads(without_flag.stdout)["reason"])

        with_flag = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:ios-scope",
            "--confirm-scope-expansion",
        )
        self.assertEqual(with_flag.returncode, 0, with_flag.stdout)
        out = json.loads(with_flag.stdout)
        self.assertTrue(out["scopeExpansionConfirmed"])
        self.assertEqual(out["addedMatrix"], ["ios"])
        self.assertEqual(gate_gaps(ios, "design"), [])
        self.assertEqual(gate_gaps(ios, "review"), [])
        self.assertEqual(next_step.inspect_run(ios)["currentStage"], "target")

    def test_scenario_1c_lossless_format_conversion_xlsx_to_xmind_reuses_approval(self):
        doc = make_suite(count=5)
        android = self.init_run("run-android", case_format="xlsx", platforms=["mobile"])
        self.approve_run(android, doc, fmt="xlsx")

        ios = self.init_run("run-ios", reused_from="run-android", case_format="xmind", platforms=["mobile"], required_matrix=["ios"])
        chk = json.loads(run_cli("lifecycle.py", str(ios), "check-reuse").stdout)
        self.assertEqual(chk["status"], "REUSABLE_EXACT")
        self.assertTrue(chk["formatConversion"])
        self.assertEqual((chk["parentCaseFormat"], chk["currentCaseFormat"]), ("xlsx", "xmind"))

        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "用已有用例转 xmind 跑 iOS"})
        res = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:xmind",
        )
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertTrue(json.loads(res.stdout)["formatConversion"])
        self.assertTrue((ios / "cases/品牌查重用例(V1.0).xmind").is_file())
        self.assertEqual(gate_gaps(ios, "design"), [])
        self.assertEqual(gate_gaps(ios, "review"), [])

    def test_scenario_1d_reused_code_survey_not_blocked_by_newer_origin_main(self):
        repo = Path(self.tmp.name).resolve() / "repo"
        (repo / "BrandService.java").parent.mkdir(parents=True, exist_ok=True)
        (repo / "BrandService.java").write_text("class BrandService { void dedup() {} }\n", encoding="utf-8")
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "v1"], check=True)
        sha1 = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run([*git, "update-ref", "refs/remotes/origin/main", sha1], check=True)

        doc = make_suite(count=3)
        doc["codeSurvey"] = {
            "repo": str(repo),
            "baseline": f"origin/main@{sha1}",
            "findings": [{"file": "BrandService.java", "symbol": "dedup", "text": "品牌去重主逻辑", "cases": ["TC-001"]}],
        }
        android = self.init_run("run-android", revision=f"origin/main@{sha1}", platforms=["mobile"])
        self.approve_run(android, doc)

        # Advance origin/main to a newer commit after Android approval
        (repo / "Other.java").write_text("class Other {}\n", encoding="utf-8")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "v2"], check=True)
        sha2 = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run([*git, "update-ref", "refs/remotes/origin/main", sha2], check=True)

        ios = self.init_run("run-ios", reused_from="run-android", revision=f"origin/main@{sha1}", platforms=["mobile"], required_matrix=["ios"])
        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "同版本跑 iOS"})
        res = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:same-rev",
        )
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(gate_gaps(ios, "design"), [])
        self.assertEqual(gate_gaps(ios, "review"), [])

    def test_scenario_1e_transitive_reuse_chain_tracks_root_and_detects_ancestor_tamper(self):
        doc = make_suite(count=4)
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc)

        ios = self.init_run("run-ios", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "跑 iOS"})
        self.assertEqual(
            run_cli("lifecycle.py", str(ios), "reuse-approval", "--raw", "cases/review/1/raw.json",
                    "--actor", "u", "--recorded-at", "2026-12-01T10:00:00+08:00", "--source-ref", "m:1").returncode,
            0,
        )

        web = self.init_run("run-web", reused_from="run-ios", platforms=["web"], required_matrix=["web"])
        write_json(web / "cases/review/1/raw.json", {"role": "user", "text": "跑 Web"})
        res_web = run_cli(
            "lifecycle.py", str(web), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "u",
            "--recorded-at", "2026-12-01T11:00:00+08:00",
            "--source-ref", "m:2",
            "--confirm-scope-expansion",
        )
        self.assertEqual(res_web.returncode, 0, res_web.stdout)
        web_manifest = json.loads((web / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(web_manifest["gates"]["humanCaseReview"]["rootApproval"]["runId"], "run-android")
        self.assertEqual(gate_gaps(web, "review"), [])

        # Tampering with root ancestor's frozen snapshot invalidates downstream chain
        (android / "cases/review/1/snapshot/cases/cases.json").write_text("tampered", encoding="utf-8")
        self.assertTrue(gate_gaps(ios, "review"))
        self.assertTrue(gate_gaps(web, "review"))

    def test_scenario_2_delta_review_lists_only_3_modified_cases_and_affected_rules(self):
        doc = make_suite(count=44)
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc, review_round=4)

        edited = copy.deepcopy(doc)
        target_ids = ("TC-026", "TC-036", "TC-039")
        expected_rules = set()
        for case in edited["cases"]:
            if case["id"] in target_ids:
                case["expected"] = [case["expected"][0] + "（iOS 端展示差异调整）"]
                expected_rules.update(case["rules"])

        ios = self.init_run("run-ios", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        write_cases(ios, doc=edited, render=False, reviewed=False)

        chk = run_cli("lifecycle.py", str(ios), "check-reuse")
        self.assertEqual(chk.returncode, 0, chk.stdout)
        report = json.loads(chk.stdout)
        self.assertEqual(report["status"], "DELTA_REVIEW_REQUIRED")
        diff = report["diff"]
        self.assertEqual(diff["totalParentCases"], 44)
        self.assertEqual(diff["totalCurrentCases"], 44)
        self.assertEqual(diff["changedCaseIds"], ["TC-026", "TC-036", "TC-039"])
        self.assertEqual(len(diff["unchangedCaseIds"]), 41)
        self.assertEqual(set(diff["affectedRuleIds"]), expected_rules)
        self.assertEqual(len(diff["modifiedCases"]), 3)
        for item in diff["modifiedCases"]:
            self.assertEqual(item["changedFields"], ["expected"])

        # Cannot skip review via reuse-approval when 3 cases changed
        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "跑 iOS"})
        blocked = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "u",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "m:delta",
        )
        self.assertEqual(blocked.returncode, 2)
        reason = json.loads(blocked.stdout)["reason"]
        for cid in target_ids:
            self.assertIn(cid, reason)

        # next_step guides to delta review listing only the 3 changed cases
        step = next_step.inspect_run(ios)
        self.assertEqual(step["currentStage"], "case_review")
        self.assertIn("3 条用例", step["nextCommand"])
        self.assertIn("TC-026", step["nextCommand"])

        # dispatch.py writes evidence/case-review-diff.json and marks delta scope
        disp = run_cli("dispatch.py", str(ios / "argus-model.json"), "case_review")
        self.assertEqual(disp.returncode, 0, disp.stdout)
        card = json.loads(disp.stdout)
        self.assertEqual(card["reviewScope"], "delta")
        self.assertEqual(card["diffRef"], "evidence/case-review-diff.json")
        self.assertEqual(card["changedCaseIds"], ["TC-026", "TC-036", "TC-039"])
        self.assertEqual(card["unchangedCaseCount"], 41)
        self.assertEqual(set(card["affectedRuleIds"]), expected_rules)
        self.assertTrue((ios / "evidence/case-review-diff.json").is_file())

        # Complete delta independent review, render, design gate and human approval
        write_json(ios / "evidence/delta-review.json", {"findings": []})
        write_json(ios / "evidence/delta-dispositions.json", {"dispositions": []})
        cr = run_cli(
            "lifecycle.py", str(ios), "case-review",
            "--agent-id", "/root/case_review_delta",
            "--evidence", "evidence/delta-review.json",
            "--dispositions", "evidence/delta-dispositions.json",
        )
        self.assertEqual(cr.returncode, 0, cr.stdout)
        receipt = json.loads((phase_gate.run_layout.path(ios, "caseReviewReceipt")).read_text(encoding="utf-8"))
        self.assertEqual(receipt["reviewScope"], "delta")
        self.assertEqual(receipt["diffRef"], "evidence/case-review-diff.json")

        from cases_tool import main as cases_tool
        self.assertEqual(cases_tool(["render", str(ios / "cases/cases.json"), "--out", str(ios / "cases"), "--format", "xlsx"]), 0)
        self.assertEqual(phase_gate.complete_design(ios).gaps, [])
        app = run_cli(
            "lifecycle.py", str(ios), "approve",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T11:00:00+08:00",
            "--source-ref", "host-message:delta-ok",
        )
        self.assertEqual(app.returncode, 0, app.stdout)
        self.assertEqual(gate_gaps(ios, "review"), [])
        self.assertTrue((ios / "cases/review/1/snapshot/evidence/case-review-diff.json").is_file())

    def test_imported_cases_review_only_rewritten_and_supplemented_cases(self):
        imported = make_suite(count=10)
        run = self.init_run("run-import", platforms=["mobile"])
        write_json(run / "cases/import-baseline.json", imported)

        current = copy.deepcopy(imported)
        current["cases"][2]["expected"] = ["页面命中条数与当前卡片张数相同"]
        current["cases"].append({**copy.deepcopy(imported["cases"][0]), "id": "TC-011", "group": "补充用例",
                                 "title": "异常-关键词为空时提示输入"})
        write_cases(run, doc=current, render=False, reviewed=False)

        disp = run_cli("dispatch.py", str(run / "argus-model.json"), "case_review")
        self.assertEqual(disp.returncode, 0, disp.stdout)
        card = json.loads(disp.stdout)
        self.assertEqual(card["reviewScope"], "delta")
        self.assertEqual(card["changedCaseIds"], ["TC-003", "TC-011"])
        self.assertEqual(card["unchangedCaseCount"], 9)
        self.assertEqual(card["importBaselineRef"], "cases/import-baseline.json")
        self.assertNotIn("reusedFrom", card)

        write_json(run / "evidence/import-review.json", {"findings": []})
        write_json(run / "evidence/import-dispositions.json", {"dispositions": []})
        cr = run_cli(
            "lifecycle.py", str(run), "case-review",
            "--agent-id", "/root/case_review_import",
            "--evidence", "evidence/import-review.json",
            "--dispositions", "evidence/import-dispositions.json",
        )
        self.assertEqual(cr.returncode, 0, cr.stdout)
        receipt = json.loads(phase_gate.run_layout.path(run, "caseReviewReceipt").read_text(encoding="utf-8"))
        self.assertEqual(receipt["reviewScope"], "delta")

        from cases_tool import main as cases_tool
        self.assertEqual(cases_tool(["render", str(run / "cases/cases.json"), "--out", str(run / "cases"), "--format", "xlsx"]), 0)
        self.assertEqual(phase_gate.complete_design(run).gaps, [])

    def test_verbatim_import_skips_independent_review_until_cases_change(self):
        imported = make_suite(count=4)
        run = self.init_run("run-verbatim", platforms=["mobile"])
        write_json(run / "cases/import-baseline.json", imported)
        write_cases(run, doc=imported, reviewed=False)

        disp = run_cli("dispatch.py", str(run / "argus-model.json"), "case_review")
        self.assertEqual(disp.returncode, 0, disp.stdout)
        card = json.loads(disp.stdout)
        self.assertEqual(card["reviewScope"], "import_unchanged")
        self.assertEqual(phase_gate.case_review_gaps(run), [])
        self.assertEqual(phase_gate.complete_design(run).gaps, [])
        self.approve_run(run, imported, reviewed=False)
        child = self.init_run("run-verbatim-ios", reused_from="run-verbatim", platforms=["mobile"])
        self.assertEqual(case_reuse.evaluate_reuse(child)["status"], "REUSABLE_EXACT")

        edited = copy.deepcopy(imported)
        edited["cases"][0]["expected"] = ["列表只展示一张查重卡片"]
        write_cases(run, doc=edited, render=False, reviewed=False)
        self.assertTrue(phase_gate.case_review_gaps(run))
        disp = run_cli("dispatch.py", str(run / "argus-model.json"), "case_review")
        self.assertEqual(json.loads(disp.stdout)["changedCaseIds"], ["TC-001"])

    def test_cases_without_import_baseline_keep_full_review(self):
        run = self.init_run("run-fresh", platforms=["mobile"])
        write_cases(run, doc=make_suite(count=4), render=False, reviewed=False)
        disp = run_cli("dispatch.py", str(run / "argus-model.json"), "case_review")
        self.assertEqual(disp.returncode, 0, disp.stdout)
        self.assertNotIn("reviewScope", json.loads(disp.stdout))
        self.assertFalse(phase_gate.run_layout.path(run, "caseReviewDiff").exists())

    def test_scenario_3a_legacy_parent_passed_but_artifacts_changed_or_missing_blocks(self):
        doc = make_suite(count=10)
        android = self.init_run("run-android", platforms=["mobile"])
        write_cases(android, doc=doc, fmt="xlsx", reviewed=True)
        self.assertEqual(phase_gate.complete_design(android).gaps, [])

        # Construct a legacy PASSED approval (no snapshot field, hashes pointing to working files)
        manifest = json.loads((android / "manifest.json").read_text(encoding="utf-8"))
        cases = lifecycle.convert(doc)
        manifest["baselineHash"] = lifecycle.digest(cases)
        manifest["inputHash"] = lifecycle.digest({
            "source": manifest["source"],
            "runConfigHash": manifest["runConfigHash"],
            "baselineHash": manifest["baselineHash"],
        })
        names = lifecycle.review_artifacts(android, doc)
        hashes = {name: lifecycle.file_hash(android / name) for name in names}
        write_json(android / "cases/review/4/raw.json", {"role": "user", "text": "第4轮通过"})
        scope = case_reuse.approval_scope(manifest, hashes, sorted(c["caseId"] for c in cases), matrix_deferred=True)
        write_json(android / "cases/review/4/approval.json", {
            "schemaVersion": 1, "sourceRef": "host-message:legacy-4", "actorType": "human", "actor": "reviewer-a",
            "recordedAt": "2026-11-27T10:00:00+08:00", "decision": case_reuse.APPROVE_DECISION,
            "rawRef": "cases/review/4/raw.json",
            "rawHash": lifecycle.file_hash(android / "cases/review/4/raw.json"),
            "scope": scope,
        })
        manifest["state"] = "case_review_passed"
        manifest["gates"]["humanCaseReview"] = {
            "status": "PASSED", "runId": "run-android", "baselineHash": manifest["baselineHash"],
            "inputHash": manifest["inputHash"], "artifactHashes": hashes, "reviewer": "reviewer-a",
            "reviewedAt": "2026-11-27T10:00:00+08:00", "approvalRef": "cases/review/4/approval.json",
            "approvalHash": lifecycle.file_hash(android / "cases/review/4/approval.json"),
            "matrixDeferred": True,
        }
        write_json(android / "manifest.json", manifest)

        # Mutate Android working cases.json AND remove its Excel deliverable while manifest still shows PASSED
        mutated = copy.deepcopy(doc)
        mutated["cases"][0]["expected"] = ["后来被改写的预期"]
        write_json(android / "cases/cases.json", mutated)
        (android / "cases/品牌查重用例(V1.0).xlsx").unlink()

        ios = self.init_run("run-ios", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        ios_doc = copy.deepcopy(mutated)
        ios_doc["cases"][2]["expected"] = ["iOS 改动预期"]
        write_cases(ios, doc=ios_doc, render=False, reviewed=False)

        chk = run_cli("lifecycle.py", str(ios), "check-reuse")
        self.assertEqual(chk.returncode, 2, chk.stdout)
        data = json.loads(chk.stdout)
        self.assertEqual(data["status"], "INVALID_SOURCE")
        joined = "\n".join(data["gaps"])
        self.assertIn("cases/cases.json", joined)
        self.assertIn("品牌查重用例(V1.0).xlsx", joined)
        self.assertEqual(data["unverifiedDiff"]["changedCaseIds"], ["TC-003"])

        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "跑 iOS"})
        blocked = run_cli(
            "lifecycle.py", str(ios), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "u",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "m:legacy",
        )
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("cases/cases.json", json.loads(blocked.stdout)["reason"])
        self.assertIn("品牌查重用例(V1.0).xlsx", json.loads(blocked.stdout)["reason"])

        # next_step flags invalid source before review, and allows establishing fresh direct approval
        step = next_step.inspect_run(ios)
        self.assertEqual(step["currentStage"], "case_review")
        self.assertTrue(any("来源审批不可沿用" in item for item in step["missing"]))
        self.approve_run(ios, ios_doc)
        self.assertEqual(gate_gaps(ios, "review"), [])
        self.assertEqual(next_step.inspect_run(ios)["currentStage"], "target")

    def test_scenario_3b_snapshot_parent_missing_or_tampered_blocks_with_file_and_diff(self):
        doc = make_suite(count=6)
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc)
        ios = self.init_run("run-ios", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])

        snap_cases = android / "cases/review/1/snapshot/cases/cases.json"
        orig = snap_cases.read_bytes()

        # Tampered snapshot cases.json reports exact file AND diff
        tampered = copy.deepcopy(doc)
        tampered["cases"][4]["expected"] = ["被篡改的快照预期"]
        write_json(snap_cases, tampered)
        chk = run_cli("lifecycle.py", str(ios), "check-reuse")
        self.assertEqual(chk.returncode, 2)
        data = json.loads(chk.stdout)
        self.assertEqual(data["status"], "INVALID_SOURCE")
        self.assertTrue(any("cases/review/1/snapshot/cases/cases.json" in g for g in data["gaps"]))
        self.assertEqual(data["snapshotVsWorkingDiff"]["changedCaseIds"], ["TC-005"])

        # Deleted snapshot cases.json reports exact missing file
        snap_cases.unlink()
        chk_missing = run_cli("lifecycle.py", str(ios), "check-reuse")
        self.assertEqual(chk_missing.returncode, 2)
        data_missing = json.loads(chk_missing.stdout)
        self.assertEqual(data_missing["status"], "INVALID_SOURCE")
        self.assertTrue(any("missing approved snapshot: cases/review/1/snapshot/cases/cases.json" in g for g in data_missing["gaps"]))

        snap_cases.write_bytes(orig)
        self.assertEqual(run_cli("lifecycle.py", str(ios), "check-reuse").returncode, 0)

    def test_scenario_3c_frozen_snapshot_survives_later_working_dir_drift(self):
        doc = make_suite(count=5)
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc)

        # Later edit to Android working directory invalidates Android's own working review gate
        drifted = copy.deepcopy(doc)
        drifted["cases"][1]["expected"] = ["工作目录被后续改过"]
        write_json(android / "cases/cases.json", drifted)
        (android / "cases/品牌查重用例(V1.0).xlsx").unlink()
        self.assertTrue(any("changed approved artifact" in g for g in gate_gaps(android, "review")))

        # Child run without cases pulls the untampered frozen snapshot cleanly
        ios_clean = self.init_run("run-ios-clean", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        write_json(ios_clean / "cases/review/1/raw.json", {"role": "user", "text": "按已批准原件跑 iOS"})
        res = run_cli(
            "lifecycle.py", str(ios_clean), "reuse-approval",
            "--raw", "cases/review/1/raw.json",
            "--actor", "reviewer-a",
            "--recorded-at", "2026-12-01T10:00:00+08:00",
            "--source-ref", "host-message:clean",
        )
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(json.loads((ios_clean / "cases/cases.json").read_text(encoding="utf-8")), doc)

        # Child run that copied Android's drifted working file detects the 1-case diff against the frozen snapshot
        ios_drifted = self.init_run("run-ios-drifted", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        write_cases(ios_drifted, doc=drifted, render=False, reviewed=False)
        chk = json.loads(run_cli("lifecycle.py", str(ios_drifted), "check-reuse").stdout)
        self.assertEqual(chk["status"], "DELTA_REVIEW_REQUIRED")
        self.assertEqual(chk["diff"]["changedCaseIds"], ["TC-002"])

    def test_anti_bypass_blocks_baseline_drift_forged_receipts_and_post_reuse_edits(self):
        doc = make_suite(count=4)
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc)

        for name, kwargs, expected in (
            ("prd_changed", {"prd_hash": "b" * 64}, "prdHash"),
            ("revision_changed", {"revision": "origin/main@def9999"}, "基线"),
            ("project_changed", {"project_id": "other-project"}, "projectId"),
            ("path_traversal", {"reused_from": "../escape"}, "unsafe reusedFrom"),
        ):
            with self.subTest(name=name):
                child = self.init_run(f"run-{name}", reused_from=kwargs.pop("reused_from", "run-android"), **kwargs)
                chk = run_cli("lifecycle.py", str(child), "check-reuse")
                self.assertEqual(chk.returncode, 2)
                data = json.loads(chk.stdout)
                self.assertEqual(data["status"], "INVALID_SOURCE")
                self.assertTrue(any(expected in g for g in data["gaps"]), data["gaps"])

        # Parent with human review disabled (N/A) cannot be reused for a run requiring human review
        disabled_parent = self.init_run("run-disabled", require_human_review=False, platforms=["mobile"])
        manifest = json.loads((disabled_parent / "manifest.json").read_text(encoding="utf-8"))
        manifest["gates"]["humanCaseReview"] = {"status": "N/A", "reason": "disabled"}
        write_json(disabled_parent / "manifest.json", manifest)
        child_from_disabled = self.init_run("run-from-disabled", reused_from="run-disabled")
        chk_dis = json.loads(run_cli("lifecycle.py", str(child_from_disabled), "check-reuse").stdout)
        self.assertEqual(chk_dis["status"], "INVALID_SOURCE")
        self.assertTrue(any("N/A" in g for g in chk_dis["gaps"]))

        # Forged reused case-review-receipt when 1 case changed blocks design gate
        forged = self.init_run("run-forged", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        changed = copy.deepcopy(doc)
        changed["cases"][0]["expected"] = ["悄悄改了一处"]
        write_cases(forged, doc=changed, reviewed=False)
        parent_manifest = json.loads((android / "manifest.json").read_text(encoding="utf-8"))
        write_json(phase_gate.run_layout.path(forged, "caseReviewReceipt"), {
            "schemaVersion": 1, "role": "case_review", "mode": "reused", "status": "completed",
            "reusedFrom": "run-android",
            "parentApprovalRef": parent_manifest["gates"]["humanCaseReview"]["approvalRef"],
            "parentApprovalHash": parent_manifest["gates"]["humanCaseReview"]["approvalHash"],
            "parentCaseReviewReceiptRef": parent_manifest["gates"]["humanCaseReview"]["snapshot"]["caseReviewReceiptRef"],
            "parentCaseReviewReceiptHash": parent_manifest["gates"]["humanCaseReview"]["snapshot"]["hashes"][
                parent_manifest["gates"]["humanCaseReview"]["snapshot"]["caseReviewReceiptRef"]
            ],
            "parentCasesHash": case_reuse.source_digest(doc),
            "casesHashAfterReview": lifecycle.file_hash(forged / "cases/cases.json"),
        })
        self.assertTrue(any("存在差异" in g for g in gate_gaps(forged, "design")))

        # Editing child cases.json after valid reuse-approval blocks design and review gates
        ios = self.init_run("run-ios-tamper", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        write_json(ios / "cases/review/1/raw.json", {"role": "user", "text": "跑 iOS"})
        ios_res = run_cli(
            "lifecycle.py", str(ios), "reuse-approval", "--raw", "cases/review/1/raw.json",
            "--actor", "u", "--recorded-at", "2026-12-01T10:00:00+08:00", "--source-ref", "m:t",
        )
        self.assertEqual(ios_res.returncode, 0, ios_res.stdout + ios_res.stderr)
        self.assertEqual(gate_gaps(ios, "review"), [])
        tampered_child = copy.deepcopy(doc)
        tampered_child["cases"][0]["expected"] = ["审批后被改动"]
        write_json(ios / "cases/cases.json", tampered_child)
        self.assertTrue(gate_gaps(ios, "design"))
        self.assertTrue(gate_gaps(ios, "review"))

    def test_sibling_fanout_and_downstream_scripts_publish_work_on_reused_run(self):
        doc = make_suite(count=2)
        for c in doc["cases"]:
            c["suite"] = "api"
        android = self.init_run("run-android", platforms=["mobile"])
        self.approve_run(android, doc)

        # Two siblings fan out from the same approved Android run
        for child_id, matrix in (("run-ios", ["ios"]), ("run-web", ["web"])):
            child = self.init_run(child_id, reused_from="run-android", platforms=["mobile" if child_id == "run-ios" else "web"], required_matrix=matrix)
            write_json(child / "cases/review/1/raw.json", {"role": "user", "text": f"跑 {child_id}"})
            res = run_cli(
                "lifecycle.py", str(child), "reuse-approval",
                "--raw", "cases/review/1/raw.json",
                "--actor", "u",
                "--recorded-at", "2026-12-01T10:00:00+08:00",
                "--source-ref", f"m:{child_id}",
            )
            self.assertEqual(res.returncode, 0, res.stdout)
            self.assertEqual(gate_gaps(child, "design"), [])
            self.assertEqual(gate_gaps(child, "review"), [])

        # Parent design gate still passes after children exist
        self.assertEqual(gate_gaps(android, "design"), [])

        # Downstream script plan, publish, bind and scripts gate accept the reused run cleanly
        ios = self.runs / "run-ios"
        ios_manifest = json.loads((ios / "manifest.json").read_text(encoding="utf-8"))
        approved = lifecycle.approved_cases(ios, ios_manifest)
        plan = {
            "schemaVersion": 1,
            "runId": "run-ios",
            "approvedCasesHash": lifecycle.digest(approved),
            "tasks": [{
                "taskId": "T1",
                "caseIds": [c["caseId"] for c in approved],
                "specFile": "brand.spec.ts",
                "preconditionKinds": {c["caseId"]: ["state"] for c in approved},
            }],
        }
        write_json(ios / "cases/scripts/plan.json", plan)
        spec_src = ios / "cases/scripts/T1/brand.spec.ts"
        spec_src.parent.mkdir(parents=True, exist_ok=True)
        spec_src.write_text("// ios spec\n", encoding="utf-8")
        write_json(ios / "cases/scripts/T1/result.json", {
            "runId": "run-ios",
            "planHash": lifecycle.digest(plan),
            "taskId": "T1",
            "caseIds": [c["caseId"] for c in approved],
            "specFileHash": lifecycle.file_hash(spec_src),
            "discoveredTitles": {c["caseId"]: c["title"] for c in approved},
        })
        lifecycle.publish(ios, "T1")
        bound = lifecycle.execution_cases(ios)
        write_json(ios / "cases/execution-cases.json", bound)
        write_json(ios / "cases/discovered.txt", [{"caseId": c["caseId"], "automationRef": c["automationRef"]} for c in bound])
        ios_manifest["scripts"] = {"generatedAfter": "2026-12-01T10:05:00+08:00"}
        write_json(ios / "manifest.json", ios_manifest)
        self.assertEqual(gate_gaps(ios, "scripts"), [])
        self.assertEqual(gate_gaps(ios, "cases"), [])

    def test_security_review_regressions(self):
        doc = make_suite(count=4)
        android = self.init_run("run-android", platforms=["mobile"], required_matrix=["android"])
        self.approve_run(android, doc)

        # Finding 1: tampering with parent manifest.source without matching inputHash blocks both parent and child
        tampered_parent = json.loads((android / "manifest.json").read_text(encoding="utf-8"))
        orig_parent_bytes = (android / "manifest.json").read_bytes()
        tampered_parent["source"]["prdHash"] = "f" * 64
        write_json(android / "manifest.json", tampered_parent)
        self.assertTrue(any("inputHash" in g for g in gate_gaps(android, "review")))
        ios_prd2 = self.init_run("run-ios-prd2", prd_hash="f" * 64, reused_from="run-android",
                                 platforms=["mobile"], required_matrix=["android"])
        chk_prd2 = run_cli("lifecycle.py", str(ios_prd2), "check-reuse")
        self.assertEqual(chk_prd2.returncode, 2)
        self.assertTrue(any("inputHash" in g for g in json.loads(chk_prd2.stdout)["gaps"]))
        (android / "manifest.json").write_bytes(orig_parent_bytes)

        # Finding 2: intermediate B in A->B->C cannot weaken A's matrix lock via matrixDeferred
        mid = self.init_run("run-mid", reused_from="run-android", platforms=["mobile"], required_matrix=["ios"])
        write_json(mid / "cases/review/1/raw.json", {"role": "user", "text": "跑 iOS"})
        self.assertEqual(
            run_cli("lifecycle.py", str(mid), "reuse-approval", "--raw", "cases/review/1/raw.json",
                    "--actor", "u", "--recorded-at", "2026-12-01T10:00:00+08:00", "--source-ref", "m:mid",
                    "--confirm-scope-expansion").returncode,
            0,
        )
        # Re-sign B manually with matrixDeferred=True to attempt stripping A's ["android"] matrix lock
        mid_m = json.loads((mid / "manifest.json").read_text(encoding="utf-8"))
        mid_m.pop("requiredMatrix", None)
        mid_m["inputHash"] = case_reuse.expected_input_hash(mid_m, matrix_deferred=True)
        mid_gate = mid_m["gates"]["humanCaseReview"]
        mid_gate["inputHash"] = mid_m["inputHash"]
        mid_gate["matrixDeferred"] = True
        for key in ("scopeExpansionConfirmed", "parentRequiredMatrix", "addedMatrix"):
            mid_gate.pop(key, None)
        mid_approval = json.loads((mid / mid_gate["approvalRef"]).read_text(encoding="utf-8"))
        mid_approval["scope"] = case_reuse.approval_scope(
            mid_m, mid_gate["artifactHashes"], mid_approval["scope"]["caseIds"],
            matrix_deferred=True, snapshot=mid_gate["snapshot"], reuse_meta=case_reuse.extract_reuse_meta(mid_gate),
        )
        write_json(mid / mid_gate["approvalRef"], mid_approval)
        mid_gate["approvalHash"] = lifecycle.file_hash(mid / mid_gate["approvalRef"])
        write_json(mid / "manifest.json", mid_m)
        leaf = self.init_run("run-leaf", reused_from="run-mid", platforms=["web"], required_matrix=["web"])
        chk_leaf = run_cli("lifecycle.py", str(leaf), "check-reuse")
        self.assertEqual(chk_leaf.returncode, 2)
        self.assertTrue(any("中间节点" in g for g in json.loads(chk_leaf.stdout)["gaps"]))

        # Finding 2b: direct approve rejects reused case-review-receipt
        direct_bad = self.init_run("run-direct-bad", reused_from="run-android", platforms=["mobile"], required_matrix=["android"])
        write_json(direct_bad / "cases/review/1/raw.json", {"role": "user", "text": "approve"})
        self.assertEqual(
            run_cli("lifecycle.py", str(direct_bad), "reuse-approval", "--raw", "cases/review/1/raw.json",
                    "--actor", "u", "--recorded-at", "2026-12-01T10:00:00+08:00", "--source-ref", "m:db").returncode,
            0,
        )
        direct_try = run_cli("lifecycle.py", str(direct_bad), "approve", "--raw", "cases/review/1/raw.json",
                             "--actor", "u", "--recorded-at", "2026-12-01T10:05:00+08:00", "--source-ref", "m:db2", "--round", "2")
        self.assertEqual(direct_try.returncode, 2)
        self.assertIn("reuse-approval", json.loads(direct_try.stdout)["reason"])

        # Finding 3: ghost reusedFrom cannot exempt copied sibling runs
        ghost1 = self.init_run("run-ghost-1", reused_from="nonexistent-ghost")
        ghost2 = self.init_run("run-ghost-2", reused_from="nonexistent-ghost")
        other_doc = {
            "feature": "另一模块",
            "version": "V1.0",
            "source": "other-prd.md",
            "rules": [{"id": "RO1", "ref": "9.1", "text": "订单取消后释放库存"}],
            "cases": [{
                "id": "TO-001", "group": "订单", "title": "正向-取消订单释放库存", "priority": "P0",
                "rules": ["RO1"], "preconditions": ["已创建待支付订单"], "steps": ["点击取消订单"], "expected": ["库存恢复为取消前数量"],
            }],
            "codeSurvey": {"skipped": "独立新功能，未改动既有行为"},
        }
        write_cases(ghost1, doc=other_doc, reviewed=True)
        write_cases(ghost2, doc=other_doc, reviewed=True)
        self.assertTrue(any("高度雷同" in g for g in gate_gaps(ghost2, "design")))

        # Finding 4: malformed snapshot JSON does not crash check-reuse or next_step; symlink cases.json rejected
        bad_snap_doc = {
            "feature": "独立快照校验",
            "version": "V1.0",
            "source": "snap-prd.md",
            "rules": [{"id": "RS1", "ref": "1.1", "text": "独立规则校验快照损坏处理"}],
            "cases": [{
                "id": "TS-001", "group": "快照", "title": "正向-快照完整性核验", "priority": "P0",
                "rules": ["RS1"], "preconditions": ["已进入页面"], "steps": ["点击核验"], "expected": ["返回完整结果"],
            }],
            "codeSurvey": {"skipped": "独立新功能，未改动既有行为"},
        }
        bad_snap = self.init_run("run-bad-snap", platforms=["mobile"])
        self.approve_run(bad_snap, bad_snap_doc)
        write_json(bad_snap / "cases/review/1/snapshot/cases/cases.json", {"cases": [{}]})
        child_bad_snap = self.init_run("run-child-badsnap", reused_from="run-bad-snap")
        write_cases(child_bad_snap, doc=bad_snap_doc, render=False, reviewed=False)
        chk_bs = run_cli("lifecycle.py", str(child_bad_snap), "check-reuse")
        self.assertEqual(chk_bs.returncode, 2)
        self.assertEqual(json.loads(chk_bs.stdout)["status"], "INVALID_SOURCE")
        self.assertEqual(next_step.inspect_run(child_bad_snap)["currentStage"], "case_review")

        sym_child = self.init_run("run-sym", reused_from="run-android", platforms=["mobile"], required_matrix=["android"])
        (sym_child / "cases").mkdir(parents=True, exist_ok=True)
        (sym_child / "cases/cases.json").symlink_to(android / "cases/cases.json")
        chk_sym = run_cli("lifecycle.py", str(sym_child), "check-reuse")
        self.assertEqual(chk_sym.returncode, 2)
        self.assertIn("symlink", " ".join(json.loads(chk_sym.stdout)["gaps"]))

        # Finding 5: reuse-approval validates requireHumanCaseReview before writing, and identical retry succeeds
        dis_child = self.init_run("run-dis-child", reused_from="run-android", require_human_review=False,
                                  platforms=["mobile"], required_matrix=["android"])
        write_json(dis_child / "cases/review/1/raw.json", {"role": "user", "text": "跑"})
        res_dis = run_cli("lifecycle.py", str(dis_child), "reuse-approval", "--raw", "cases/review/1/raw.json",
                          "--actor", "u", "--recorded-at", "2026-12-01T10:00:00+08:00", "--source-ref", "m:dis")
        self.assertEqual(res_dis.returncode, 2)
        self.assertFalse((dis_child / "cases/cases.json").exists())
        retry_child = self.init_run("run-retry", reused_from="run-android", platforms=["mobile"], required_matrix=["android"])
        write_json(retry_child / "cases/review/1/raw.json", {"role": "user", "text": "跑"})
        for _ in range(2):
            res_retry = run_cli("lifecycle.py", str(retry_child), "reuse-approval", "--raw", "cases/review/1/raw.json",
                                "--actor", "u", "--recorded-at", "2026-12-01T10:00:00+08:00", "--source-ref", "m:retry")
            self.assertEqual(res_retry.returncode, 0, res_retry.stdout)

        # Finding 6: dispatch removes stale diff when reusedFrom removed, and diffs locked snapshot on mid-review edit
        delta_run = self.init_run("run-delta-dispatch", reused_from="run-android", platforms=["mobile"], required_matrix=["android"])
        edited = copy.deepcopy(doc)
        edited["cases"][0]["expected"] = ["改一条预期"]
        write_cases(delta_run, doc=edited, render=False, reviewed=False)
        d1 = run_cli("dispatch.py", str(delta_run / "argus-model.json"), "case_review")
        self.assertEqual(d1.returncode, 0, d1.stdout)
        self.assertEqual(json.loads(d1.stdout)["reviewScope"], "delta")
        self.assertTrue((delta_run / "evidence/case-review-diff.json").is_file())
        # Mid-review edit reverts working cases.json to parent without --refresh-baseline: diff stays locked to baseline
        write_json(delta_run / "cases/cases.json", doc)
        d2 = run_cli("dispatch.py", str(delta_run / "argus-model.json"), "case_review")
        self.assertEqual(d2.returncode, 0, d2.stdout)
        self.assertEqual(json.loads(d2.stdout)["reviewScope"], "delta")
        self.assertEqual(json.loads(d2.stdout)["changedCaseIds"], ["TC-001"])
        # Removing reusedFrom clears stale diff file
        dm = json.loads((delta_run / "manifest.json").read_text(encoding="utf-8"))
        dm["source"].pop("reusedFrom", None)
        write_json(delta_run / "manifest.json", dm)
        d3 = run_cli("dispatch.py", str(delta_run / "argus-model.json"), "case_review")
        self.assertEqual(d3.returncode, 0, d3.stdout)
        self.assertFalse((delta_run / "evidence/case-review-diff.json").exists())


if __name__ == "__main__":
    unittest.main()
