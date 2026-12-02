import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bug_questions import next_questions

ONLINE = {"bug_destination": "在线表格", "online_platform": "飞书表格", "table_action": "existing", "failure_policy": "ask"}


def ask(answers):
    return next_questions({"schemaVersion": 1, "suggestedTableName": "app Bug 记录", "answers": answers})


def ids(result):
    return [question["id"] for question in result["questions"]]


class OnlineBugTableTests(unittest.TestCase):
    def test_details_wait_until_platform_action_and_fallback_are_chosen(self):
        self.assertEqual(ids(ask({"bug_destination": "online"})), ["online_platform", "table_action", "failure_policy"])
        self.assertEqual(ids(ask(ONLINE)), ["target_url", "summary_location", "evidence_policy"])
        partial = {k: v for k, v in ONLINE.items() if k != "table_action"}
        self.assertEqual(ids(ask(partial)), ["table_action"])

    def test_existing_table_needs_a_url_without_credentials(self):
        for url in ("paste", "not a url", "https://user:secret@example.com/t", "ftp://example.com/t"):
            result = ask({**ONLINE, "target_url": url, "summary_location": "same_document", "evidence_policy": "links"})
            self.assertEqual(ids(result), ["target_url"], url)
        result = ask({**ONLINE, "target_url": "https://example.com/t", "summary_location": "同一文档内", "evidence_policy": "可访问的证据链接"})
        self.assertEqual(result["status"], "CHOICES_COMPLETE")
        self.assertEqual(result["capabilityStatus"], "NOT_VERIFIED")
        self.assertEqual(result["projectOverrides"], {"schemaVersion": 1,
            "delivery": {"mode": "online", "requiresReadback": True, "onFailure": "ask"},
            "bugPublisher": {"provider": "feishu", "method": "cli", "enabled": True, "tableAction": "existing",
                             "targetUrl": "https://example.com/t", "summaryLocation": "same_document", "evidencePolicy": "links"}})

    def test_escape_choices_switch_to_new_table_and_same_document(self):
        result = ask({**ONLINE, "target_url": "改为新建", "table_name": "suggested",
                      "summary_location": "separate", "summary_url": "改为同一文档", "evidence_policy": "attachments"})
        publisher = result["projectOverrides"]["bugPublisher"]
        self.assertEqual((publisher["tableAction"], publisher["tableName"], publisher["summaryLocation"]),
                         ("create", "app Bug 记录", "same_document"))
        self.assertNotIn("targetUrl", publisher)

    def test_separate_summary_needs_its_own_url(self):
        answers = {**ONLINE, "target_url": "https://example.com/t", "summary_location": "separate", "evidence_policy": "links"}
        self.assertEqual(ids(ask(answers)), ["summary_url"])
        publisher = ask({**answers, "summary_url": "https://example.com/s"})["projectOverrides"]["bugPublisher"]
        self.assertEqual(publisher["summaryUrl"], "https://example.com/s")

    def test_custom_table_name_is_asked_with_suggestion_until_given(self):
        answers = {"bug_destination": "both", "online_platform": "wecom_cli", "table_action": "import", "failure_policy": "stop",
                   "table_name": "custom", "summary_location": "same_document", "evidence_policy": "links"}
        result = ask(answers)
        self.assertEqual(ids(result), ["table_name", "local_format"])
        self.assertIn("建议名称：app Bug 记录", result["questions"][0]["question"])
        self.assertEqual(result["choiceValues"]["local_format"], {"Excel（推荐）": "xlsx", "CSV": "csv"})
        result = ask({**answers, "table_name": "  回归缺陷  ", "local_format": "xlsx"})
        self.assertEqual(result["projectOverrides"]["delivery"], {"mode": "both", "requiresReadback": True, "onFailure": "stop"})
        publisher = result["projectOverrides"]["bugPublisher"]
        self.assertEqual((publisher["provider"], publisher["tableAction"], publisher["tableName"], publisher["localFormat"]),
                         ("wecom", "import", "回归缺陷", "xlsx"))

    def test_local_format_is_single_choice_and_online_fallback_requires_it(self):
        from config_schema import project_settings
        for invalid in (["xlsx", "csv"], "xlsx,csv", "both"):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "invalid choice: local_format"):
                    ask({"bug_destination": "local", "local_format": invalid})
                with self.assertRaisesRegex(ValueError, "bugPublisher.localFormat"):
                    project_settings({"schemaVersion": 1, "bugPublisher": {"localFormat": invalid}})
        answers = {**ONLINE, "failure_policy": "local", "target_url": "https://example.com/t",
                   "summary_location": "same_document", "evidence_policy": "links"}
        self.assertEqual(ids(ask(answers)), ["local_format"])
        result = ask({**answers, "local_format": "Excel（推荐）"})
        self.assertEqual(result["projectOverrides"]["bugPublisher"]["localFormat"], "xlsx")

    def test_rejects_unknown_choices_and_bad_state(self):
        with self.assertRaisesRegex(ValueError, "^invalid choice: bug_destination$"):
            ask({"bug_destination": "paper"})
        with self.assertRaisesRegex(ValueError, "^invalid wizard state$"):
            next_questions({"schemaVersion": 1, "answers": []})

    def test_dynamic_channel_ordering_recommends_local_when_none_and_online_when_detected(self):
        no_cli = next_questions({"schemaVersion": 1, "suggestedTableName": "app Bug 记录",
                                 "availableChannels": [], "answers": {}})
        self.assertEqual(no_cli["questions"][0]["options"][0]["label"], "本地表格（推荐）")
        with_wecom = next_questions({"schemaVersion": 1, "suggestedTableName": "app Bug 记录",
                                     "availableChannels": ["wecom_cli"], "answers": {}})
        self.assertEqual(with_wecom["questions"][0]["options"][0]["label"], "在线表格（推荐）")
        platform_q = next_questions({"schemaVersion": 1, "suggestedTableName": "app Bug 记录",
                                     "availableChannels": ["wecom_cli"],
                                     "answers": {"bug_destination": "在线表格（推荐）"}})
        self.assertEqual(platform_q["questions"][0]["options"][0]["label"], "企业微信表格（推荐）")
        self.assertIn("已检测到可用", platform_q["questions"][0]["options"][0]["description"])

    def test_free_text_questions_expose_input_type_without_dummy_paste_option(self):
        res = ask(ONLINE)
        by_id = {q["id"]: q for q in res["questions"]}
        self.assertEqual(by_id["target_url"]["inputType"], "url")
        self.assertEqual([o["label"] for o in by_id["target_url"]["options"]], ["改为新建"])


if __name__ == "__main__":
    unittest.main()
