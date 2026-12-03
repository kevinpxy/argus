import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import appium_server  # noqa: E402
import cleanup  # noqa: E402
import devicenet  # noqa: E402
import iossettings  # noqa: E402
import netproxy  # noqa: E402
import wda  # noqa: E402
from test_iossettings import FakeSettingsDevice  # noqa: E402


def spawn_sleeper(*, ignore_sigterm=False):
    code = (
        "import signal, time\n"
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_sigterm else "")
        + "time.sleep(60)\n"
    )
    return subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


class CleanupAndProcessStopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.spawned = []
        self.addCleanup(self._reap_all)

    def _reap_all(self):
        for proc in self.spawned:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def _spawn(self, *, ignore_sigterm=False):
        proc = spawn_sleeper(ignore_sigterm=ignore_sigterm)
        self.spawned.append(proc)
        return proc

    def _write_json(self, rel, payload):
        path = self.run_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_appium_stop_escalates_to_sigkill_when_sigterm_ignored(self):
        proc = self._spawn(ignore_sigterm=True)
        log = self.run_dir / appium_server.log_ref(self.run_dir)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("appium log\n")
        state = self._write_json(appium_server.state_ref(self.run_dir), {
            "pid": proc.pid,
            "serverUrl": "http://127.0.0.1:4723",
            "logRef": appium_server.log_ref(self.run_dir),
        })
        code, report = appium_server.stop_server(self.run_dir, timeout=0.3, check_ready=lambda _: False)
        self.assertEqual((code, report["status"]), (0, "STOPPED"), report)
        self.assertFalse(appium_server.pid_alive(proc.pid))
        self.assertFalse(state.exists())
        self.assertTrue(log.is_file())

    def test_appium_stop_blocks_and_keeps_state_if_server_still_responding(self):
        proc = self._spawn()
        state = self._write_json(appium_server.state_ref(self.run_dir), {
            "pid": proc.pid,
            "serverUrl": "http://127.0.0.1:4723",
            "logRef": appium_server.log_ref(self.run_dir),
        })
        code, report = appium_server.stop_server(self.run_dir, timeout=0.2, check_ready=lambda _: True)
        self.assertEqual((code, report["status"]), (2, "BLOCKED"), report)
        self.assertTrue(state.is_file())

    def test_wda_stop_kills_stubborn_runwda_even_after_forward_exits_and_port_closes(self):
        runwda = self._spawn(ignore_sigterm=True)
        forward = self._spawn(ignore_sigterm=False)
        log = self.run_dir / "evidence/wda/IOS-1.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("runwda started\n")
        state = self._write_json("evidence/wda/IOS-1.json", {
            "pids": [runwda.pid, forward.pid],
            "webDriverAgentUrl": "http://127.0.0.1:8100",
            "logRef": "evidence/wda/IOS-1.log",
        })
        # Port closes immediately once forward dies, yet runwda must still be terminated before returning STOPPED.
        code, report = wda.stop_device(self.run_dir, "IOS-1", timeout=0.3, check_ready=lambda _: False)
        self.assertEqual((code, report["status"]), (0, "STOPPED"), report)
        self.assertFalse(appium_server.pid_alive(runwda.pid))
        self.assertFalse(appium_server.pid_alive(forward.pid))
        self.assertFalse(state.exists())
        self.assertTrue(log.is_file())

    def test_wda_stop_all_stops_all_devices_without_device_flag(self):
        procs = []
        for udid in ("IOS-1", "IOS-2"):
            p = self._spawn()
            procs.append(p)
            self._write_json(f"evidence/wda/{udid}.json", {
                "pids": [p.pid],
                "webDriverAgentUrl": "http://127.0.0.1:8100",
                "logRef": f"evidence/wda/{udid}.log",
            })
        code, report = wda.stop_all(self.run_dir, timeout=1.0, check_ready=lambda _: False)
        self.assertEqual((code, report["status"]), (0, "STOPPED"), report)
        self.assertEqual(len(report["devices"]), 2)
        self.assertTrue(all(not appium_server.pid_alive(p.pid) for p in procs))
        self.assertEqual(list((self.run_dir / "evidence/wda").glob("*.json")), [])
        again_code, again = wda.stop_all(self.run_dir, timeout=1.0, check_ready=lambda _: False)
        self.assertEqual((again_code, again["status"]), (0, "NOT_RUNNING"))

    def test_cleanup_on_new_layout_run_reads_raw_and_per_case_evidence(self):
        self._write_json("run-config.json", {"runId": "R-NEW"})
        self._write_json("manifest.json", {"runId": "R-NEW"})
        video = self.run_dir / "evidence/C-1/run1/video.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"mp4")
        self._write_json("raw/appium-results.json", {"schemaVersion": 1, "runs": [{"tests": [
            {"caseId": "C-1", "outcome": "passed", "evidence": {"video": "evidence/C-1/run1/video.mp4"}}]}]})
        (self.run_dir / "raw/network").mkdir(parents=True)
        (self.run_dir / "raw/network/current-case").write_text("")

        code, report = cleanup.cleanup_run(self.run_dir, timeout=0.3, check_ready=lambda _: False,
                                           check_tcp=lambda *_: False)
        self.assertEqual((code, report["status"]), (0, "CLEANED"), report)
        self.assertFalse((self.run_dir / "raw/network/current-case").exists())
        self.assertFalse(video.exists(), "passed video not cited by the interaction review is dropped")

    def test_cleanup_run_stops_ios_services_cleans_temps_and_preserves_evidence_idempotently(self):
        appium_proc = self._spawn(ignore_sigterm=True)
        wda_run = self._spawn(ignore_sigterm=True)
        wda_fwd = self._spawn(ignore_sigterm=False)
        proxy_proc = self._spawn(ignore_sigterm=False)

        self._write_json("manifest.json", {"runId": "R-IOS"})
        self._write_json("capabilities.json", {"available": ["network-fault", "network-observe", "ui"]})
        self._write_json("results.json", {"schemaVersion": 1, "results": []})
        (self.run_dir / "report.md").write_text("# report\n")

        self._write_json(appium_server.state_ref(self.run_dir), {
            "pid": appium_proc.pid, "serverUrl": "http://127.0.0.1:4723", "logRef": appium_server.log_ref(self.run_dir),
        })
        (self.run_dir / appium_server.log_ref(self.run_dir)).write_text("appium evidence\n")

        self._write_json("evidence/wda/IOS-1.json", {
            "pids": [wda_run.pid, wda_fwd.pid],
            "webDriverAgentUrl": "http://127.0.0.1:8100",
            "logRef": "evidence/wda/IOS-1.log",
        })
        (self.run_dir / "evidence/wda/IOS-1.log").write_text("wda evidence\n")

        self._write_json(netproxy.state_ref(self.run_dir), {
            "pid": proxy_proc.pid, "host": "127.0.0.1", "port": 8080, "logRef": netproxy.log_ref(self.run_dir),
        })
        (self.run_dir / netproxy.log_ref(self.run_dir)).write_text("proxy evidence\n")
        (self.run_dir / "evidence/network/C-1.jsonl").write_text("{}\n")
        (self.run_dir / "evidence/network/current-case").write_text("")
        case_video = self.run_dir / "evidence/cases/C-1/run1/video.mp4"
        case_video.parent.mkdir(parents=True)
        case_video.write_bytes(b"mp4")

        for rel in (
            "harness/.pytest_cache/v/cache/stepwise",
            "harness/__pycache__/conftest.pyc",
            "harness/tests/__pycache__/test_a.pyc",
            "harness/.venv/__pycache__/keep.pyc",
        ):
            p = self.run_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")

        self._write_json("tmp/T1/1/owner.json", {"runId": "R-IOS", "taskId": "T1", "attempt": 1, "state": "stopped"})
        (self.run_dir / "tmp/T1/1/scratch.txt").write_text("temp")
        (self.run_dir / "tmp/T2/1").mkdir(parents=True)
        (self.run_dir / "tmp/T2/1/active.txt").write_text("active")

        config = self.root / "mobile-private.json"
        config.write_text(json.dumps({
            "targets": [{"platform": "ios", "deviceId": "IOS-1", "wdaLocalPort": 8100, "prebuiltWDABundleId": "com.wda"}],
        }))

        code, report = cleanup.cleanup_run(
            self.run_dir,
            config_path=config,
            timeout=0.3,
            check_ready=lambda _: False,
            check_tcp=lambda *_: False,
        )
        self.assertEqual((code, report["status"]), (0, "CLEANED"), report)
        for proc in (appium_proc, wda_run, wda_fwd, proxy_proc):
            self.assertFalse(appium_server.pid_alive(proc.pid))

        for gone in (
            appium_server.state_ref(self.run_dir),
            "evidence/wda/IOS-1.json",
            netproxy.state_ref(self.run_dir),
            "evidence/network/current-case",
            "harness/.pytest_cache",
            "harness/__pycache__",
            "harness/tests/__pycache__",
            "tmp/T1/1",
        ):
            self.assertFalse((self.run_dir / gone).exists(), f"{gone} should be removed")

        for kept in (
            appium_server.log_ref(self.run_dir),
            "evidence/wda/IOS-1.log",
            netproxy.log_ref(self.run_dir),
            "evidence/network/C-1.jsonl",
            "evidence/cases/C-1/run1/video.mp4",
            "results.json",
            "report.md",
            "harness/.venv/__pycache__/keep.pyc",
            "tmp/T2/1/active.txt",
        ):
            self.assertTrue((self.run_dir / kept).is_file(), f"{kept} must be preserved")

        self.assertEqual(report["remainingTmp"], ["tmp/T2/1"])
        self.assertEqual(json.loads((self.run_dir / "capabilities.json").read_text())["available"], ["ui"])

        # Second run is idempotent.
        code2, report2 = cleanup.cleanup_run(
            self.run_dir, config_path=config, timeout=0.3, check_ready=lambda _: False, check_tcp=lambda *_: False,
        )
        self.assertEqual((code2, report2["status"]), (0, "CLEANED"))
        self.assertEqual(report2["appium"]["status"], "NOT_RUNNING")
        self.assertEqual(report2["wda"]["status"], "NOT_RUNNING")
        self.assertEqual(report2["removedFiles"], [])

    def test_cleanup_drops_passed_videos_unless_review_cites_them(self):
        def video(case):
            path = self.run_dir / f"evidence/cases/{case}/run1/video.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"mp4")
            return path.relative_to(self.run_dir).as_posix()

        passed, cited, failed = video("C-1"), video("C-2"), video("C-3")
        self._write_json("evidence/appium-results.json", {"schemaVersion": 1, "runs": [{"tests": [
            {"caseId": "C-1", "outcome": "passed", "evidence": {"video": passed}},
            {"caseId": "C-2", "outcome": "passed", "evidence": {"video": cited}},
            {"caseId": "C-3", "outcome": "failed", "evidence": {"video": failed}},
        ]}]})
        self._write_json("evidence/interaction-review.json", {"reviews": [{"evidenceRefs": [cited]}]})

        code, report = cleanup.cleanup_run(self.run_dir, timeout=0.3, check_ready=lambda _: False,
                                           check_tcp=lambda *_: False)

        self.assertEqual(code, 0, report)
        self.assertFalse((self.run_dir / passed).exists())
        self.assertTrue((self.run_dir / cited).is_file())
        self.assertTrue((self.run_dir / failed).is_file())
        self.assertIn(passed, report["removedFiles"])

    def test_cleanup_blocks_unconsented_android_proxy_then_restores_with_consent(self):
        self._write_json(devicenet.record_ref(self.run_dir), {
            "deviceId": "AND-1", "previous": ":0", "wanted": "10.0.0.2:8080", "readback": "10.0.0.2:8080",
            "caInstalled": True,
        })
        (self.run_dir / "evidence/network/current-case").write_text("")
        config = self.root / "mobile-private.json"
        config.write_text(json.dumps({"targets": [{"platform": "android", "deviceId": "AND-1", "systemPort": 8200}]}))

        code, blocked = cleanup.cleanup_run(self.run_dir, config_path=config, user_consented=False)
        self.assertEqual((code, blocked["status"]), (2, "BLOCKED"))
        self.assertTrue((self.run_dir / devicenet.record_ref(self.run_dir)).is_file())
        self.assertFalse((self.run_dir / "evidence/network/current-case").exists())

        calls = []

        def fake_shell(cmd):
            calls.append(cmd)
            return (0, ":0\n") if "get" in cmd else (0, "")

        code, cleaned = cleanup.cleanup_run(self.run_dir, config_path=config, user_consented=True, shell=fake_shell)
        self.assertEqual((code, cleaned["status"]), (0, "CLEANED"), cleaned)
        self.assertEqual(cleaned["deviceProxy"]["status"], "RESTORED")
        self.assertFalse((self.run_dir / devicenet.record_ref(self.run_dir)).exists())
        self.assertFalse((self.run_dir / "evidence/network").exists())

    def test_cleanup_brings_ios_back_online_then_restores_wifi_proxy(self):
        device = FakeSettingsDevice(mode="manual", host="10.0.0.2", port="8080", airplane="1", hidden_until_swipe=())
        self._write_json(devicenet.record_ref(self.run_dir), {"deviceId": "IOS-1", "platform": "ios", "previous": {"mode": "off"},
                                            "wanted": "10.0.0.2:8080", "readback": "manual", "caInstalled": True})
        self._write_json(devicenet.ios_network_ref(self.run_dir, "IOS-1"), {"deviceId": "IOS-1", "airplane": True})
        self._write_json("capabilities.json", {"available": ["network-fault", "network-observe", "ui"]})
        config = self.root / "mobile-private.json"
        config.write_text(json.dumps({"targets": [{"platform": "ios", "deviceId": "IOS-1", "wdaLocalPort": 8100}]}))
        fake_wda = lambda target: iossettings.Wda(target["wdaLocalPort"], request=device)

        code, blocked = cleanup.cleanup_run(self.run_dir, config_path=config, ios_wda=fake_wda)
        self.assertEqual((code, blocked["deviceNetwork"]["IOS-1"]["status"]), (2, "BLOCKED"))
        self.assertEqual((device.airplane, device.proxy["mode"]), ("1", "manual"))

        code, report = cleanup.cleanup_run(self.run_dir, config_path=config, user_consented=True, ios_wda=fake_wda)
        self.assertEqual((code, report["status"]), (0, "CLEANED"), report)
        self.assertEqual((device.airplane, device.proxy["mode"]), ("0", "off"))
        self.assertFalse((self.run_dir / devicenet.record_ref(self.run_dir)).exists())
        self.assertEqual(json.loads((self.run_dir / "capabilities.json").read_text())["available"], ["ui"])

if __name__ == "__main__":
    unittest.main()
