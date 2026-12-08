import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.test_plugin import ADDON_PATH, KodiTestCase, load_module


class PvrSetupTests(KodiTestCase):
    def setUp(self):
        super().setUp()
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name)
        self.pvr_path = self.profile / "pvr"
        self.pvr_path.mkdir()
        self.instances = self.profile / "iptvsimple"
        self.xbmcvfs.translatePath = lambda path: str(
            self.instances if "pvr.iptvsimple" in path else self.profile
        )
        self.events = []
        self.find_result = (2, False)
        self.enabled = True
        self.players = []
        self.export = self.fake_module(
            "pvr_export", M3U_NAME="cdntv.m3u", XMLTV_NAME="cdntv.xml", INSTANCE_NAME="CDNTV",
            refresh=Mock(side_effect=self.refresh),
            find_instance=Mock(side_effect=lambda _: self.find_result),
            write_atomic=Mock(side_effect=self.write),
            instance_settings_xml=Mock(return_value="<settings/>"),
        )
        self.start_patch(patch.object(self.lib, "plugin", self.plugin, create=True))
        self.setup_module = load_module("_cdntv_pvr_setup_test", ADDON_PATH / "resources/lib/pvr_setup.py")
        self.xbmc.conditions["System.HasAddon(pvr.iptvsimple)"] = True
        self.xbmcgui.answer = True
        self.xbmc.executeJSONRPC = Mock(side_effect=self.rpc)
        self.refresh(None, None, None)

    def refresh(self, _client, _out, _host, **kwargs):
        if kwargs and kwargs["should_abort"]():
            return {"aborted": True}
        (self.pvr_path / "cdntv.m3u").touch()
        (self.pvr_path / "cdntv.xml").touch()
        return {"channels": 1}

    def rpc(self, body):
        request = json.loads(body)
        if request["method"] == "Player.GetActivePlayers":
            return json.dumps({"result": self.players})
        self.assertEqual("pvr.iptvsimple", request["params"]["addonid"])
        if request["method"] == "Addons.GetAddonDetails":
            return json.dumps({"result": {"addon": {"enabled": self.enabled}}})
        self.assertEqual("Addons.SetAddonEnabled", request["method"])
        self.enabled = request["params"]["enabled"]
        self.events.append("enable" if self.enabled else "disable")
        return json.dumps({"result": "OK"})

    def write(self, path, data, mode):
        self.events.append("write")
        self.assertEqual(0o644, mode)
        Path(path).write_text(data, encoding="utf-8")

    def test_not_installed_requests_install_without_modifying_files(self):
        self.xbmc.conditions.clear()
        self.setup_module.setup(self.addon)
        self.assertEqual(["InstallAddon(pvr.iptvsimple)"], self.xbmc.builtins)
        self.assertTrue(self.xbmcgui.notifications)
        self.export.write_atomic.assert_not_called()

    def methods(self):
        return [json.loads(call.args[0])["method"] for call in self.xbmc.executeJSONRPC.call_args_list]

    def test_decline_changes_nothing(self):
        self.xbmcgui.answer = False
        self.setup_module.setup(self.addon)
        # Only read-only checks run before the question.
        self.assertEqual(["Player.GetActivePlayers", "Addons.GetAddonDetails"], self.methods())
        self.assertEqual([], self.events)
        self.export.write_atomic.assert_not_called()

    def test_active_playback_refuses_without_changes(self):
        self.players = [{"playerid": 1, "type": "video"}]
        self.setup_module.setup(self.addon)
        self.assertEqual(["Player.GetActivePlayers"], self.methods())
        self.assertEqual([], self.xbmcgui.questions)
        self.assertEqual([], self.events)
        self.assertTrue(self.xbmcgui.notifications)
        self.export.refresh.assert_not_called()
        self.export.write_atomic.assert_not_called()

    def instance(self, name, enabled):
        return ('<settings version="2"><setting id="kodi_addon_instance_name">{}</setting>'
                '<setting id="kodi_addon_instance_enabled">{}</setting></settings>').format(name, enabled)

    def test_disabled_client_warns_that_other_enabled_lists_turn_on(self):
        self.enabled = False
        self.xbmcgui.answer = False
        self.instances.mkdir()
        (self.instances / "instance-settings-1.xml").write_text(self.instance("Iptv Simple Client", "true"))
        self.setup_module.setup(self.addon)
        warning = self.plugin._text(self.addon, 30044)
        self.assertTrue(warning)
        [(_, question)] = self.xbmcgui.questions
        self.assertIn(warning, question)
        self.assertEqual([], self.events)

    def test_no_warning_when_enabled_or_only_cdntv_or_disabled_lists(self):
        warning = self.plugin._text(self.addon, 30044)
        self.xbmcgui.answer = False
        self.instances.mkdir()
        other = self.instances / "instance-settings-1.xml"
        other.write_text(self.instance("Iptv Simple Client", "true"))
        self.setup_module.setup(self.addon)  # Already enabled: nothing new is activated.
        self.enabled = False
        other.write_text(self.instance("Iptv Simple Client", "false"))
        (self.instances / "instance-settings-2.xml").write_text(self.instance("CDNTV", "true"))
        self.setup_module.setup(self.addon)
        self.assertEqual(2, len(self.xbmcgui.questions))
        self.assertFalse(any(warning in question for _, question in self.xbmcgui.questions))

    def test_existing_cdntv_instance_updated_after_disable_other_files_untouched(self):
        self.instances.mkdir()
        other = self.instances / "instance-settings-1.xml"
        own = self.instances / "instance-settings-5.xml"
        other.write_text("other")
        own.write_text("old")
        self.find_result = (5, True)
        self.setup_module.setup(self.addon)
        self.assertEqual(["disable", "write", "enable"], self.events)
        self.assertEqual("other", other.read_text())
        self.assertEqual("<settings/>", own.read_text())
        self.assertEqual({other, own}, set(self.instances.iterdir()))
        special = "special://profile/addon_data/plugin.video.cdntv/pvr/"
        self.export.instance_settings_xml.assert_called_once_with(special + "cdntv.m3u", special + "cdntv.xml")

    def test_disabled_client_creates_new_instance_and_enables_without_disabling(self):
        self.enabled = False
        self.setup_module.setup(self.addon)
        self.assertEqual(["write", "enable"], self.events)
        self.assertEqual(["instance-settings-2.xml"], [path.name for path in self.instances.iterdir()])

    def test_missing_playlist_uses_cancelable_progress(self):
        (self.pvr_path / "cdntv.m3u").unlink()
        self.xbmcgui.canceled = True
        self.setup_module.setup(self.addon)
        self.assertEqual(["create", -1, "close"], self.xbmcgui.progress)
        self.export.write_atomic.assert_not_called()
        self.assertNotIn("Addons.SetAddonEnabled", self.methods())

    def test_disable_rpc_error_prevents_writing(self):
        def reject_disable(body):
            if json.loads(body)["method"] == "Addons.SetAddonEnabled":
                return '{"error":{"message":"private URL"}}'
            return self.rpc(body)

        self.xbmc.executeJSONRPC.side_effect = reject_disable
        self.setup_module.setup(self.addon)
        self.export.write_atomic.assert_not_called()
        self.assertNotIn("private URL", str(self.xbmc.logs))
        self.assertTrue(self.xbmcgui.notifications)

    def test_write_failure_restores_previously_enabled_client(self):
        self.export.write_atomic.side_effect = OSError("private path")
        self.setup_module.setup(self.addon)
        self.assertEqual(["disable", "enable"], self.events)
        self.assertTrue(self.enabled)
        self.assertTrue(self.xbmcgui.notifications)
