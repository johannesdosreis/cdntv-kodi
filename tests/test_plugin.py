import importlib
import importlib.util
import sys
import unittest
from collections import namedtuple
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import Mock, patch

ADDON_PATH = Path(__file__).resolve().parents[1] / "plugin.video.cdntv"
STUBS_PATH = Path(__file__).resolve().parent / "kodistubs"
BASE = "plugin://plugin.video.cdntv/"
ISA_CONDITION = "System.AddonIsEnabled(inputstream.adaptive)"
STREAM = "https://example.invalid/live.m3u8?ch=42&t=fake-token"
Channel = namedtuple("Channel", "id number name logo hls guide categories")
Category = namedtuple("Category", "id name logo channels")
Programme = namedtuple("Programme", "title subtitle start stop desc")


class CdntvError(Exception):
    pass


class AuthError(CdntvError):
    pass


class ApiError(CdntvError):
    pass


def load_module(name, source):
    spec = importlib.util.spec_from_file_location(name, source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KodiTestCase(unittest.TestCase):
    def setUp(self):
        paths = [str(ADDON_PATH), str(STUBS_PATH), *sys.path]
        self.start_patch(patch.object(sys, "path", paths))
        stubs = {
            name: load_module(name, STUBS_PATH / (name + ".py"))
            for name in ("xbmc", "xbmcaddon", "xbmcgui", "xbmcplugin", "xbmcvfs")
        }
        self.xbmc = stubs["xbmc"]
        self.xbmcaddon = stubs["xbmcaddon"]
        self.xbmcgui = stubs["xbmcgui"]
        self.xbmcplugin = stubs["xbmcplugin"]
        self.xbmcvfs = stubs["xbmcvfs"]
        self.addon = self.xbmcaddon.Addon()
        self.xbmcaddon.Addon = Mock(return_value=self.addon)

        self.channel = Channel(42, 7, "RBS TV", "https://example.invalid/logo.png",
                               "/live.m3u8?ch=42", "/guide", (3,))
        self.unnumbered = self.channel._replace(id=43, number=None, name="Radio")
        self.client = Mock(spec=["categories", "channels", "channel", "stream_url", "guide_now",
                                 "fetch_master", "ensure_token"])
        self.client.fetch_master.return_value = (
            '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Main"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000,AUDIO="audio"\nvariant.m3u8\n'
        )
        self.client.categories.return_value = [
            Category(0, "Todos", "", [self.channel, self.unnumbered]),
            Category(3, "Notícias", "", [self.channel]),
            Category(4, "Vazia", "", []),
        ]
        self.client.channels.return_value = [self.channel, self.unnumbered]
        self.client.channel.return_value = self.channel
        self.client.stream_url.return_value = STREAM
        self.client.guide_now.return_value = []
        self.factory = Mock(return_value=self.client)
        hls_isa_compatible = load_module(
            "_cdntv_api_for_plugin_test", ADDON_PATH / "resources/lib/cdntv_api.py"
        ).hls_isa_compatible
        api = ModuleType("resources.lib.cdntv_api")
        api.__dict__.update(
            DEFAULT_BASE_URL="https://play.seanetcarazinho.com.br",
            CdntvClient=self.factory, CdntvError=CdntvError,
            AuthError=AuthError, ApiError=ApiError,
            Channel=Channel, Category=Category, Programme=Programme,
            hls_isa_compatible=hls_isa_compatible,
        )
        lib = importlib.import_module("resources.lib")
        self.start_patch(patch.dict(sys.modules, {**stubs, api.__name__: api}))
        # sys.modules alone does not shadow a real API already bound on its package.
        self.start_patch(patch.object(lib, "cdntv_api", api, create=True))
        self.lib = lib
        self.providers = self.fake_module(
            "providers", ProviderError=type("ProviderError", (Exception,), {}),
            normalize_host=Mock(side_effect=lambda value: value.strip().lower()
                                .split("://")[-1].rstrip("/")),
            base_url=Mock(side_effect=lambda host, http: ("http" if http else "https") + "://" + host),
            load_directory=Mock(return_value=[]), search=Mock(side_effect=lambda entries, _: entries),
            probe_server=Mock(return_value="ok"),
        )
        self.plugin = load_module("_cdntv_plugin_under_test", ADDON_PATH / "resources/lib/plugin.py")

    def start_patch(self, patcher):
        obj = patcher.start()
        self.addCleanup(patcher.stop)
        return obj

    def fake_module(self, name, **attrs):
        module = ModuleType("resources.lib." + name)
        module.__dict__.update(attrs)
        self.start_patch(patch.dict(sys.modules, {module.__name__: module}))
        self.start_patch(patch.object(self.lib, name, module, create=True))
        return module


class PluginTests(KodiTestCase):
    def invoke(self, query=""):
        self.plugin.run([BASE, "12", query])

    def entries(self):
        [(handle, entries)] = self.xbmcplugin.items
        self.assertEqual(12, handle)
        return entries

    def test_root_lists_all_and_nonempty_categories(self):
        self.invoke()
        self.assertEqual([
            (BASE + "?action=list&cat=0", "Todos os canais", True),
            (BASE + "?action=list&cat=3", "Notícias", True),
            (BASE + "?action=select_provider", "Provedor: example.invalid", True),
        ], [(url, item.label, folder) for url, item, folder in self.entries()])
        self.assertEqual([(12, True, False, False)], self.xbmcplugin.directories)
        self.assertFalse(self.xbmcplugin.resolved)
        self.assertEqual([self.xbmcvfs.PROFILE], self.xbmcvfs.directories)
        self.factory.assert_called_once_with(
            "fake-account", "fake-password", base_url="https://example.invalid",
            state_path=self.xbmcvfs.PROFILE + "session.json", allow_http=False,
        )

    def use_empty_kodi_strings(self, path=ADDON_PATH, language="pt-br"):
        self.addon.getLocalizedString = Mock(return_value="")
        get_info = self.addon.getAddonInfo
        self.addon.getAddonInfo = lambda key: str(path) if key == "path" else get_info(key)
        self.xbmc.ISO_639_1 = 0
        self.xbmc.getLanguage = Mock(return_value=language)

    def test_empty_kodi_strings_use_portuguese_catalog_for_root_label(self):
        self.use_empty_kodi_strings()
        self.invoke()
        self.assertEqual("Todos os canais", self.entries()[0][1].label)

    def test_kodi_label_wins_without_reading_a_catalog(self):
        self.addon.getLocalizedString = Mock(return_value="Kodi label")
        with patch("builtins.open") as open_catalog:
            self.invoke()
        self.assertEqual("Kodi label", self.entries()[0][1].label)
        open_catalog.assert_not_called()

    def test_empty_kodi_strings_prefer_english_for_en_gb(self):
        self.use_empty_kodi_strings(language="en-GB")
        self.invoke()
        self.assertEqual("All channels", self.entries()[0][1].label)

    def test_empty_kodi_strings_use_portuguese_for_unshipped_language(self):
        self.use_empty_kodi_strings(language="fr-FR")
        self.invoke()
        self.assertEqual("Todos os canais", self.entries()[0][1].label)

    def test_unusable_catalogs_leave_label_empty(self):
        for error in (FileNotFoundError("missing"), None):
            with self.subTest(error=error):
                # Each invocation uses a fresh path so the cache cannot mask either failure.
                self.use_empty_kodi_strings(ADDON_PATH / str(error is None))
                with patch("builtins.open", side_effect=error) as open_catalog:
                    open_catalog.return_value.__enter__.side_effect = lambda: iter(
                        ['msgctxt "#30006"\n', 'msgstr "broken\n']
                    )
                    self.invoke()
                self.assertEqual("", self.entries()[0][1].label)
                self.assertEqual((12, True, False, False), self.xbmcplugin.directories[-1])
                self.xbmcplugin.items.clear()

    def test_missing_portuguese_catalog_falls_back_to_english_source(self):
        self.use_empty_kodi_strings()

        def open_without_portuguese(path, *args, **kwargs):
            if "resource.language.pt_br" in path:
                raise FileNotFoundError(path)
            return real_open(path, *args, **kwargs)

        real_open = open
        with patch("builtins.open", side_effect=open_without_portuguese):
            self.invoke()
        self.assertEqual("All channels", self.entries()[0][1].label)

    def test_fallback_catalog_is_cached(self):
        self.use_empty_kodi_strings()
        with patch("builtins.open", wraps=open) as open_catalog:
            self.invoke()
            self.xbmcplugin.items.clear()
            self.invoke()
        self.assertEqual("Todos os canais", self.entries()[0][1].label)
        open_catalog.assert_called_once()

    def test_all_channels_are_playable_and_guide_is_off_by_default(self):
        self.invoke("?action=list&cat=0")
        entries = self.entries()
        self.assertEqual([
            (BASE + "?action=play&id=42", "7 - RBS TV", False),
            (BASE + "?action=play&id=43", "Radio", False),
        ], [(url, item.label, folder) for url, item, folder in entries])
        item = entries[0][1]
        self.assertEqual({"icon": self.channel.logo, "thumb": self.channel.logo}, item.art)
        self.assertEqual({"IsPlayable": "true"}, item.properties)
        self.assertEqual(("RBS TV", "video", None),
                         (item.video_info.title, item.video_info.media_type, item.video_info.plot))
        self.assertEqual([(12, "videos")], self.xbmcplugin.contents)
        self.assertEqual([(12, True, False, False)], self.xbmcplugin.directories)
        self.assertFalse(self.xbmcplugin.resolved)
        self.client.guide_now.assert_not_called()

    def test_category_with_guide_displays_at_most_two_programmes(self):
        self.addon.settings["show_guide"] = True
        self.client.guide_now.return_value = [
            Programme("Jornal", "", "", "", "Resumo"),
            Programme("Esporte", "", "", "", ""),
            Programme("Mais tarde", "", "", "", ""),
        ]
        self.invoke("?action=list&cat=3")
        [(_, item, _)] = self.entries()
        self.client.guide_now.assert_called_once_with(self.channel)
        self.assertIn("Jornal", item.video_info.plot)
        self.assertIn("Esporte", item.video_info.plot)
        self.assertNotIn("Mais tarde", item.video_info.plot)

    def test_regression_failed_guide_does_not_hide_channels(self):
        self.addon.settings["show_guide"] = True
        self.client.guide_now.side_effect = [
            ApiError("Guide unavailable"), [Programme("Jornal", "", "", "", "")],
        ]
        self.invoke("?action=list&cat=0")
        self.assertEqual([(12, True, False, False)], self.xbmcplugin.directories)
        entries = self.entries()
        self.assertEqual([BASE + "?action=play&id=42", BASE + "?action=play&id=43"],
                         [url for url, _, _ in entries])
        self.assertEqual(["true", "true"], [item.properties["IsPlayable"] for _, item, _ in entries])
        self.assertIsNone(entries[0][1].video_info.plot)
        self.assertIn("Jornal", entries[1][1].video_info.plot)
        self.assertFalse(self.xbmcgui.questions)

    def test_play_resolves_with_isa_only_if_requested_and_enabled(self):
        for use_isa in (True, False):
            for enabled in (True, False):
                with self.subTest(use_isa=use_isa, enabled=enabled):
                    self.addon.settings["use_isa"] = use_isa
                    self.xbmc.conditions[ISA_CONDITION] = enabled
                    self.invoke("?action=play&id=42")
                    [(handle, succeeded, item)] = self.xbmcplugin.resolved
                    self.xbmcplugin.resolved.clear()
                    self.assertEqual((12, True, STREAM), (handle, succeeded, item.path))
                    self.assertEqual("application/vnd.apple.mpegurl", item.mime_type)
                    self.assertIs(item.content_lookup, False)
                    self.assertEqual({"inputstream": "inputstream.adaptive"} if use_isa and enabled else {},
                                     item.properties)
        self.client.channel.assert_called_with(42)
        self.client.stream_url.assert_called_with(self.channel)
        self.client.fetch_master.assert_called_once_with(STREAM)
        self.assertFalse(self.xbmcplugin.directories)
        self.assertFalse(self.xbmc.logs)

    def test_play_dangling_audio_group_uses_internal_player(self):
        self.addon.settings["use_isa"] = True
        self.xbmc.conditions[ISA_CONDITION] = True
        self.client.fetch_master.return_value = (
            '#EXTM3U\n#EXT-X-VERSION:3\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=3364017,RESOLUTION=1280x720,'
            'CODECS="avc1.4d001f,mp4a.40.2",AUDIO="audio"\n720p/chunks.m3u8\n'
        )
        self.invoke("?action=play&id=42")
        [(handle, succeeded, item)] = self.xbmcplugin.resolved
        self.assertEqual((12, True, STREAM), (handle, succeeded, item.path))
        self.assertNotIn("inputstream", item.properties)
        self.assertEqual(self.channel.name, item.label)
        self.assertEqual(self.channel.name, item.video_info.title)
        self.assertEqual({"icon": self.channel.logo, "thumb": self.channel.logo}, item.art)
        self.client.fetch_master.assert_called_once_with(STREAM)

    def test_play_master_fetch_error_uses_internal_player(self):
        self.addon.settings["use_isa"] = True
        self.xbmc.conditions[ISA_CONDITION] = True
        self.client.fetch_master.side_effect = ApiError(STREAM)
        self.invoke("?action=play&id=42")
        [(handle, succeeded, item)] = self.xbmcplugin.resolved
        self.assertEqual((12, True, STREAM), (handle, succeeded, item.path))
        self.assertNotIn("inputstream", item.properties)
        self.assertFalse(self.xbmcgui.notifications)
        [(message, _)] = self.xbmc.logs
        self.assertTrue(message.endswith("ApiError"))
        self.assertNotIn(STREAM, message)

    def test_missing_credentials_open_settings_without_creating_client(self):
        self.addon.settings["password"] = ""
        self.invoke()
        self.factory.assert_not_called()
        self.assertEqual(1, self.addon.settings_opened)
        self.assertEqual(1, len(self.xbmcgui.notifications))
        self.assertEqual([(12, True, False, False)], self.xbmcplugin.directories)
        self.assertFalse(self.xbmcplugin.items)

    def test_missing_credentials_on_play_resolve_failure(self):
        self.addon.settings["username"] = ""
        self.invoke("?action=play&id=42")
        self.factory.assert_not_called()
        self.assertEqual(1, self.addon.settings_opened)
        [(handle, succeeded, item)] = self.xbmcplugin.resolved
        self.assertEqual((12, False, ""), (handle, succeeded, item.path))
        self.assertFalse(self.xbmcplugin.directories)

    def test_auth_error_offers_settings_and_finishes_directory(self):
        self.client.categories.side_effect = AuthError("fake-password " + STREAM)
        self.xbmcgui.answer = True
        self.invoke()
        self.assertEqual(1, len(self.xbmcgui.questions))
        self.assertIn("Usuário ou senha inválidos", " ".join(self.xbmcgui.questions[0]))
        self.assertEqual(1, self.addon.settings_opened)
        self.assertEqual([(12, False, False, False)], self.xbmcplugin.directories)
        self.assertEqual([("CDNTV root: AuthError", self.xbmc.LOGERROR)], self.xbmc.logs)

    def test_api_error_resolves_failure_and_does_not_log_secrets(self):
        self.client.stream_url.side_effect = CdntvError("fake-password fake-account " + STREAM)
        self.invoke("?action=play&id=42")
        [(handle, succeeded, item)] = self.xbmcplugin.resolved
        self.assertEqual((12, False, ""), (handle, succeeded, item.path))
        self.assertFalse(self.xbmcplugin.directories)
        self.assertEqual(1, len(self.xbmcgui.notifications))
        self.assertEqual([("CDNTV play: CdntvError", self.xbmc.LOGERROR)], self.xbmc.logs)

    def test_malformed_and_unknown_directory_routes_finish_without_client(self):
        for query in ("?action=list", "?action=list&cat=bad", "?action=unknown%3Ft%3Dfake-token"):
            with self.subTest(query=query):
                self.invoke(query)
                self.assertEqual([(12, False, False, False)], self.xbmcplugin.directories)
                self.xbmcplugin.directories.clear()
        self.factory.assert_not_called()
        self.assertFalse(self.xbmcplugin.resolved)
        self.assertNotIn("fake-token", str(self.xbmc.logs))

    def test_malformed_play_route_resolves_failure_without_client(self):
        self.invoke("?action=play&id=not-a-number")
        self.factory.assert_not_called()
        [(handle, succeeded, item)] = self.xbmcplugin.resolved
        self.assertEqual((12, False, ""), (handle, succeeded, item.path))
        self.assertFalse(self.xbmcplugin.directories)

    def test_unexpected_exception_completes_route_without_logging_message(self):
        self.factory.side_effect = RuntimeError("fake-password " + STREAM)
        self.invoke()
        self.assertEqual([(12, False, False, False)], self.xbmcplugin.directories)
        self.assertEqual(1, len(self.xbmcgui.notifications))
        self.assertEqual([("CDNTV root: RuntimeError", self.xbmc.LOGERROR)], self.xbmc.logs)

    def test_picker_search_saves_then_logs_in_and_refreshes(self):
        provider = namedtuple("Provider", "name host")("Example TV", "new.invalid")
        self.providers.load_directory.return_value = [provider]
        self.xbmcgui.input_values = ["example", "new-user", "new-password"]
        self.xbmcgui.selected = 1
        with TemporaryDirectory() as profile:
            self.xbmcvfs.PROFILE = profile + "/"
            session = Path(profile) / "session.json"
            session.write_text("old session")
            def ensure_token():
                self.assertFalse(session.exists())
                # The sweep is requested before the (possibly slow) login.
                self.assertEqual(["NotifyAll(plugin.video.cdntv,refresh)"], self.xbmc.builtins)

            self.client.ensure_token.side_effect = ensure_token
            self.invoke("?action=select_provider")
        self.providers.search.assert_called_once_with([provider], "example")
        self.assertEqual("Example TV — new.invalid", self.xbmcgui.selections[0][1][1])
        self.providers.probe_server.assert_called_once_with("new.invalid", use_http=False)
        self.assertEqual("Example TV", self.addon.settings["provider_name"])
        self.assertEqual("new.invalid", self.addon.settings["provider_host"])
        self.assertEqual("new-user", self.addon.settings["username"])
        self.assertEqual("new-password", self.addon.settings["password"])
        self.assertEqual(self.xbmcgui.ALPHANUM_HIDE_INPUT, self.xbmcgui.inputs[-1][3])
        self.client.ensure_token.assert_called_once()
        self.assertEqual(["NotifyAll(plugin.video.cdntv,refresh)", "Container.Refresh"],
                         self.xbmc.builtins)
        self.assertEqual([(12, False, False, False)], self.xbmcplugin.directories)
        self.assertFalse(self.xbmcplugin.resolved)

    def test_run_plugin_without_handle_does_not_refresh_another_container(self):
        provider = namedtuple("Provider", "name host")("Example TV", "new.invalid")
        self.providers.load_directory.return_value = [provider]
        self.xbmcgui.input_values = ["example", "new-user", "new-password"]
        self.xbmcgui.selected = 1
        with TemporaryDirectory() as profile:
            self.xbmcvfs.PROFILE = profile + "/"
            self.plugin.run([BASE, "-1", "?action=select_provider"])
        self.assertEqual("new.invalid", self.addon.settings["provider_host"])
        self.assertEqual(["NotifyAll(plugin.video.cdntv,refresh)"], self.xbmc.builtins)
        self.assertEqual([], self.xbmcplugin.directories)
        self.assertFalse(self.xbmcplugin.resolved)

    def test_manual_http_requires_explicit_opt_in(self):
        self.xbmcgui.input_values = [" ", "HTTP://NEW.INVALID/", "user", "password"]
        self.xbmcgui.selected = 0
        self.xbmcgui.answer = True
        self.providers.probe_server.side_effect = ["tls", "ok"]
        self.invoke("?action=select_provider")
        self.assertEqual("new.invalid", self.addon.settings["provider_host"])
        self.assertIs(self.addon.settings["use_http"], True)
        self.assertEqual("http://new.invalid", self.factory.call_args.kwargs["base_url"])
        self.assertIs(self.factory.call_args.kwargs["allow_http"], True)
        self.assertEqual(2, self.providers.probe_server.call_count)

    def test_directory_error_still_offers_manual_entry(self):
        self.providers.load_directory.side_effect = self.providers.ProviderError("directory error")
        self.xbmcgui.selected = 0
        self.xbmcgui.input_values = ["EXAMPLE.INVALID"]
        self.invoke("?action=select_provider")
        self.assertEqual("example.invalid", self.addon.settings["provider_host"])
        self.assertEqual(1, len(self.xbmcgui.selections[0][1]))
        self.assertEqual(1, len(self.xbmcgui.inputs))
        self.client.ensure_token.assert_called_once()

    def test_declined_http_does_not_change_settings_or_login(self):
        self.xbmcgui.input_values = [" ", "new.invalid"]
        self.xbmcgui.selected = 0
        self.providers.probe_server.return_value = "unreachable"
        self.invoke("?action=select_provider")
        self.assertEqual(1, self.providers.probe_server.call_count)
        self.assertFalse(self.addon.writes)
        self.factory.assert_not_called()

    def test_non_cdntv_does_not_offer_http_or_login(self):
        self.xbmcgui.input_values = [" ", "new.invalid"]
        self.xbmcgui.selected = 0
        self.providers.probe_server.return_value = "not_cdntv"
        self.invoke("?action=select_provider")
        self.assertFalse(self.xbmcgui.questions)
        self.assertTrue(self.xbmcgui.notifications)
        self.assertFalse(self.addon.writes)
        self.factory.assert_not_called()

    def test_invalid_manual_host_never_probes(self):
        self.xbmcgui.input_values = [" ", "bad host"]
        self.xbmcgui.selected = 0
        self.providers.normalize_host.side_effect = ValueError
        self.invoke("?action=select_provider")
        self.providers.probe_server.assert_not_called()
        self.assertFalse(self.addon.writes)
        self.assertTrue(self.xbmcgui.notifications)

    def test_cancel_search_does_not_open_list(self):
        self.xbmcgui.input_values = [""]
        self.invoke("?action=select_provider")
        self.assertFalse(self.xbmcgui.selections)
        self.assertFalse(self.addon.writes)

    def test_cancel_password_leaves_settings_and_session_unchanged(self):
        self.xbmcgui.input_values = [" ", "new.invalid", "user", ""]
        self.xbmcgui.selected = 0
        with TemporaryDirectory() as profile:
            self.xbmcvfs.PROFILE = profile + "/"
            session = Path(profile) / "session.json"
            session.write_text("keep me")
            self.invoke("?action=select_provider")
            self.assertEqual("keep me", session.read_text())
        self.assertFalse(self.addon.writes)
        self.assertFalse(self.xbmc.builtins)
        self.factory.assert_not_called()

    def test_invalid_legacy_base_opens_picker_on_root(self):
        self.addon.settings["base_url"] = "http://example.invalid"
        self.xbmcgui.input_values = [""]
        self.invoke()
        self.providers.load_directory.assert_called_once()
        self.factory.assert_not_called()
        self.assertEqual(1, len(self.xbmcplugin.directories))

    def test_legacy_base_is_https_even_with_stale_http_toggle(self):
        self.addon.settings["use_http"] = True
        self.invoke()
        self.assertEqual("https://example.invalid", self.factory.call_args.kwargs["base_url"])
        self.assertIs(self.factory.call_args.kwargs["allow_http"], False)

    def test_action_routes_finish_once_without_resolving_playback(self):
        setup = self.fake_module("pvr_setup", setup=Mock())
        self.invoke("?action=setup_pvr")
        self.invoke("?action=refresh_pvr")
        setup.setup.assert_called_once_with(self.addon)
        self.assertEqual(["NotifyAll(plugin.video.cdntv,refresh)"], self.xbmc.builtins)
        self.assertEqual([(12, False, False, False)] * 2, self.xbmcplugin.directories)
        self.assertFalse(self.xbmcplugin.resolved)
