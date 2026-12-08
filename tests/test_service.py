import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.test_plugin import ADDON_PATH, AuthError, KodiTestCase, load_module


class ServiceTests(KodiTestCase):
    def setUp(self):
        super().setUp()
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.xbmcvfs.PROFILE = temp.name
        self.now = 100_000
        self.elapsed = 0
        self.events = {}
        self.calls = []
        self.export = self.fake_module("pvr_export", STATE_NAME="state.json",
                                       refresh=Mock(side_effect=self.refresh))
        self.start_patch(patch.object(self.lib, "plugin", self.plugin, create=True))
        self.runner = load_module("_cdntv_service_test", ADDON_PATH / "resources/lib/service_runner.py")
        self.monitor = self.runner.RefreshMonitor()
        self.monitor.waitForAbort = self.wait
        self.stop_at = 60

    def wait(self, seconds):
        self.elapsed += seconds
        event = self.events.pop(self.elapsed, None)
        if event:
            event()
        self.monitor.aborted = self.elapsed >= self.stop_at
        return self.monitor.aborted

    def refresh(self, client, path, host, days, should_abort, sleep):
        self.assertIs(client, self.client)
        self.assertEqual(Path(self.xbmcvfs.PROFILE) / "pvr", Path(path))
        self.assertFalse(should_abort())
        self.calls.append((self.elapsed, host, days))
        return {"channels": 2, "with_guide": 1, "programmes": 3, "requests": 1, "failed": 0}

    def run_service(self):
        self.runner.run(self.monitor, monotonic=lambda: self.elapsed,
                        clock=lambda: self.now + self.elapsed, jitter=lambda: 0)

    def seed_fresh_state(self):
        pvr_dir = Path(self.xbmcvfs.PROFILE) / "pvr"
        pvr_dir.mkdir()
        (pvr_dir / "state.json").write_text(json.dumps({"host": "example.invalid", "updated": self.now}))

    def test_missing_state_refreshes_after_startup_delay(self):
        self.run_service()
        self.assertEqual([(20, "example.invalid", 3)], self.calls)
        self.assertEqual(1, len(self.xbmc.logs))

    def test_disabled_skips_refresh_even_if_notified(self):
        self.addon.settings["pvr_enabled"] = False
        self.events[30] = lambda: self.monitor.onNotification("plugin.video.cdntv", "Other.refresh", "")
        self.run_service()
        self.export.refresh.assert_not_called()

    def test_account_and_days_changes_are_debounced_and_use_fresh_addon(self):
        self.seed_fresh_state()
        updated = type(self.addon)()
        updated.settings.update(epg_days=5, username="new-user")
        def change():
            self.xbmcaddon.Addon.return_value = updated
            self.monitor.onSettingsChanged()

        self.events = {30: change, 31: self.monitor.onSettingsChanged}
        self.run_service()
        self.assertEqual(1, len(self.calls))
        when, host, days = self.calls[0]
        self.assertGreater(when, 31)
        self.assertEqual(("example.invalid", 5), (host, days))
        self.assertEqual("new-user", self.factory.call_args.args[0])

    def test_exact_notification_refreshes_with_fresh_state(self):
        self.seed_fresh_state()
        self.events = {
            22: lambda: self.monitor.onNotification("other", "Other.refresh", ""),
            30: lambda: self.monitor.onNotification("plugin.video.cdntv", "Other.refresh", ""),
        }
        self.run_service()
        self.assertEqual([(30, "example.invalid", 3)], self.calls)

    def test_auth_error_retries_after_thirty_minutes_without_logging_message(self):
        self.stop_at = 1822
        self.export.refresh.side_effect = [AuthError("fake-password"), {"channels": 1}]
        self.run_service()
        self.assertEqual(2, self.export.refresh.call_count)
        self.assertIn("AuthError", str(self.xbmc.logs))
        self.assertNotIn("fake-password", str(self.xbmc.logs))
        self.assertEqual(1822, self.elapsed)

    def test_state_for_another_host_refreshes_after_startup_delay(self):
        self.seed_fresh_state()
        self.addon.settings["provider_host"] = "new.invalid"
        self.run_service()
        self.assertEqual([(20, "new.invalid", 3)], self.calls)

    def test_missing_account_skips_refresh(self):
        self.addon.settings["password"] = ""
        self.run_service()
        self.export.refresh.assert_not_called()
        self.assertFalse(self.xbmc.logs)

    def test_abort_during_startup_wait_skips_refresh(self):
        self.stop_at = 5
        self.run_service()
        self.export.refresh.assert_not_called()
