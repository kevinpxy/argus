import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from publication_config import publication_configured, resolve_publication


class PublicationConfigTests(unittest.TestCase):
    def test_legacy_only_exact_synthesized_defaults_allow_overlay(self):
        default = {"delivery": {"mode": "online", "requiresReadback": True},
                   "bugPublisher": {"provider": "none", "enabled": False}}
        explicit = {"delivery": {"mode": "local"}, "bugPublisher": {"localFormat": "csv"}}
        self.assertEqual(resolve_publication({"config": default}, {"publication": explicit}), explicit)
        for snapshot in ({"config": default, "deliveryConfiguredAtFreeze": True},
                         {"config": {**default, "bugPublisher": {"provider": "feishu", "enabled": False}}}):
            self.assertTrue(publication_configured(snapshot))
            self.assertEqual(resolve_publication(snapshot, {"publication": explicit}), snapshot["config"])
        self.assertEqual(resolve_publication({"config": default}, {"publication": {"acceptedDelivery": "local"}}), default)

    def test_missing_format_is_completed_without_replacing_frozen_channel_or_format(self):
        snapshot = {"deliveryConfiguredAtFreeze": True,
                    "config": {"delivery": {"mode": "local"}, "bugPublisher": {"enabled": False}}}
        publication = {"delivery": {"mode": "online"}, "bugPublisher": {"localFormat": "csv"}, "localFormat": "xlsx"}
        config = resolve_publication(snapshot, {"publication": publication})
        self.assertEqual(config["delivery"], {"mode": "local"})
        self.assertEqual(config["bugPublisher"], {"enabled": False, "localFormat": "xlsx"})
        snapshot["config"]["bugPublisher"]["localFormat"] = "csv"
        self.assertEqual(resolve_publication(snapshot, {"publication": publication}), snapshot["config"])
