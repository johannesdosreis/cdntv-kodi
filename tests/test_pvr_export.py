import json
import stat
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin.video.cdntv"))
from resources.lib.cdntv_api import ApiError, AuthError, Category, Channel, _HttpError

HOST = "provider.test:8443"
NOW = 86400
CHANNELS = [Channel(1, 10, 'A"&\r\nB', 'https://example.test/logo?a=1&b=2',
                    '/media?t=private', '/guide/1', (2, 0, 3)),
            Channel(2, 10, "Second", "", "", "/guide/2", (0,)),
            Channel(3, 12, "Third", "", "", "/guide/3", ()),
            Channel(4, None, "Fourth", "", "", "/guide/4", ())]
CATEGORIES = [Category(0, "All", "", CHANNELS), Category(2, 'News"', "", CHANNELS[:1]),
              Category(3, "Kids\n", "", CHANNELS[:1])]


class Client:
    def __init__(self, *results, lineup_error=None, lineup=None):
        self.results = iter(results)
        self.calls = []
        self.lineup_error = lineup_error
        self.lineup = CHANNELS if lineup is None else lineup

    def channels(self):
        self.calls.append("channels")
        return self.lineup

    def categories(self):
        self.calls.append("categories")
        if self.lineup_error:
            raise self.lineup_error
        return CATEGORIES

    def guide(self, channel, start, stop):
        self.calls.append((channel.id, start, stop))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


class ExportTests(unittest.TestCase):
    def setUp(self):
        from resources.lib import pvr_export
        from resources.lib.cdntv_api import GuideEntry, GuideUnavailable
        self.p = pvr_export
        self.entry = GuideEntry('Title < &\x01', 'Episode\ud800', NOW, NOW + 3600, 'São & <', 'News')
        self.unavailable = GuideUnavailable()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    def test_m3u_exact_lineup_order_and_sanitization(self):
        text = self.p.build_m3u(CHANNELS, CATEGORIES, HOST)
        self.assertEqual(text.splitlines(), [
            '#EXTM3U',
            '#EXTINF:-1 tvg-id="cdntv.provider.test_8443.1" tvg-name="A&B" '
            'tvg-logo="https://example.test/logo?a=1&b=2" group-title="News;Kids",A&B',
            'plugin://plugin.video.cdntv/?action=play&id=1',
            '#EXTINF:-1 tvg-id="cdntv.provider.test_8443.2" tvg-name="Second" '
            'tvg-logo="" group-title="",Second',
            'plugin://plugin.video.cdntv/?action=play&id=2',
            '#EXTINF:-1 tvg-id="cdntv.provider.test_8443.3" tvg-name="Third" '
            'tvg-logo="" group-title="" tvg-chno="12",Third',
            'plugin://plugin.video.cdntv/?action=play&id=3',
            '#EXTINF:-1 tvg-id="cdntv.provider.test_8443.4" tvg-name="Fourth" '
            'tvg-logo="" group-title="",Fourth',
            'plugin://plugin.video.cdntv/?action=play&id=4',
        ])
        self.assertNotIn('t=', text)
        self.assertTrue(text.endswith('\n'))

    def test_xmltv_escapes_validates_and_filters_utc_overlap(self):
        rows = [self.entry._replace(start=NOW - 180, stop=NOW - 60),
                self.entry._replace(start=NOW - 90, stop=NOW + 120), self.entry,
                self.entry._replace(start=NOW + 60, stop=NOW + 10),
                self.entry._replace(start=NOW + 1800, stop=NOW + 2000)]
        root = ET.fromstring(self.p.build_xmltv(CHANNELS, {1: rows}, HOST, NOW - 60, NOW + 1800))
        self.assertEqual(root.tag, "tv")
        self.assertEqual(len(root.findall("channel")), 4)
        channel = root.find("channel")
        self.assertEqual(channel.find("icon").get("src"), CHANNELS[0].logo)
        self.assertEqual(channel.findtext("display-name"), 'A"&\nB')
        self.assertEqual(len(root.findall("programme")), 2)
        show, live = root.findall("programme")
        self.assertEqual(show.get("start"), "19700101235830 +0000")
        self.assertEqual(live.get("stop"), "19700102010000 +0000")
        self.assertEqual(live.get("channel"), channel.get("id"))
        self.assertEqual([live.findtext(tag) for tag in ("title", "sub-title", "desc", "category")],
                         ['Title < &', 'Episode', 'São & <', 'News'])

    def test_refresh_serial_windows_and_cache_fallback(self):
        p = self.p
        cached = self.entry._replace(title='Cached', desc='See https://example.test/info?t=secret')
        client = Client([cached], self.unavailable, [], [])
        state = p.refresh(client, self.out, HOST, now=NOW, sleep=lambda delay: client.calls.append(delay))
        self.assertEqual(state, dict(host=HOST, updated=NOW, channels=4, with_guide=1,
                                     programmes=1, requests=4, failed=0))
        bounds = (NOW - 6 * 3600, NOW + 3 * 86400 + 6 * 3600)
        self.assertEqual(client.calls, ["channels", "categories", (1, *bounds), 0.25, (2, *bounds),
                                        0.25, (3, *bounds), 0.25, (4, *bounds)])
        cache = (self.out / p.CACHE_NAME).read_text()
        self.assertIn('Cached', cache)
        self.assertNotIn('t=secret', cache)
        self.assertNotIn('/guide/', cache)
        self.assertEqual(json.loads((self.out / p.STATE_NAME).read_text()), state)
        for filename in (p.XMLTV_NAME, p.M3U_NAME):
            self.assertEqual(stat.S_IMODE((self.out / filename).stat().st_mode), 0o644)

        client = Client(ApiError(), [self.entry], [])
        state = p.refresh(client, self.out, HOST, now=NOW + 1, sleep=lambda delay: client.calls.append(delay))
        self.assertEqual((state['requests'], state['failed'], state['with_guide']), (3, 1, 2))
        self.assertEqual([c[0] for c in client.calls if isinstance(c, tuple)], [1, 3, 4])
        self.assertEqual(client.calls.count(0.25), 2)
        titles = ET.parse(self.out / p.XMLTV_NAME).findall('./programme/title')
        self.assertEqual([item.text for item in titles], ['Cached', 'Title < &'])

        client = Client(ApiError(), [], [], [])
        state = p.refresh(client, self.out, 'different.test', now=NOW + 2, sleep=lambda delay: None)
        self.assertEqual((state['requests'], state['with_guide']), (4, 0))

    def test_negative_cache_expires_after_one_day(self):
        p = self.p
        p.refresh(Client(*[self.unavailable] * 4), self.out, HOST, now=NOW, delay=0)
        self.assertEqual(p.refresh(Client(), self.out, HOST, now=NOW + 86399, delay=0)['requests'], 0)
        client = Client([], [], [], [])
        self.assertEqual(p.refresh(client, self.out, HOST, now=NOW + 86400, delay=0)['requests'], 4)

    def test_failed_lineup_auth_and_abort_do_not_replace_last_good_files(self):
        p = self.p
        p.refresh(Client([self.entry], [], [], []), self.out, HOST, now=NOW, delay=0)
        snapshot = {f.name: (f.stat().st_ino, f.read_bytes()) for f in self.out.iterdir()}
        with self.assertRaises(AuthError):
            p.refresh(Client([], AuthError()), self.out, HOST, now=NOW + 60, delay=0)
        with self.assertRaises(ApiError):
            p.refresh(Client(lineup_error=ApiError()), self.out, HOST, now=NOW + 60, delay=0)
        client = Client([])
        self.assertEqual(p.refresh(client, self.out, HOST, now=NOW, delay=0,
                                   should_abort=lambda: len(client.calls) >= 3), {"aborted": True})
        self.assertEqual([c[0] for c in client.calls if isinstance(c, tuple)], [1])
        client = Client()
        self.assertEqual(p.refresh(client, self.out, HOST, should_abort=lambda: True), {"aborted": True})
        self.assertEqual(client.calls, [])
        self.assertEqual({f.name: (f.stat().st_ino, f.read_bytes()) for f in self.out.iterdir()}, snapshot)

    def snapshot(self):
        return {f.name: (f.stat().st_ino, f.read_bytes()) for f in self.out.iterdir()}

    def test_empty_lineup_does_not_replace_last_good_files(self):
        p = self.p
        p.refresh(Client([self.entry], [], [], []), self.out, HOST, now=NOW, delay=0)
        snapshot = self.snapshot()
        self.assertEqual(len(snapshot), 4)
        client = Client(lineup=[])
        with self.assertRaises(ApiError):
            p.refresh(client, self.out, HOST, now=NOW + 60, delay=0)
        self.assertEqual(client.calls, ["channels"])
        self.assertEqual(self.snapshot(), snapshot)

    def test_second_guide_401_is_fatal_for_the_sweep(self):
        p = self.p
        p.refresh(Client([self.entry], [], [], []), self.out, HOST, now=NOW, delay=0)
        snapshot = self.snapshot()
        client = Client([], _HttpError(401), [], [])
        with self.assertRaises(ApiError):
            p.refresh(client, self.out, HOST, now=NOW + 60, delay=0)
        self.assertEqual([c[0] for c in client.calls if isinstance(c, tuple)], [1, 2])
        self.assertEqual(self.snapshot(), snapshot)

    def test_breaker_stops_after_five_consecutive_failures_and_still_publishes(self):
        p = self.p
        cached = self.entry._replace(title="Cached")
        lineup = [CHANNELS[1]._replace(id=i, number=i, guide="/guide/{}".format(i)) for i in range(1, 13)]
        p.refresh(Client(*[[cached]] * 12, lineup=lineup), self.out, HOST, now=NOW, delay=0)
        # A success resets the run; the breaker opens on the 5th failure in a row.
        results = [ApiError()] * 4 + [[self.entry]] + [ApiError()] * 5
        client = Client(*results, lineup=lineup)
        state = p.refresh(client, self.out, HOST, now=NOW + 60, delay=0)
        self.assertEqual([c[0] for c in client.calls if isinstance(c, tuple)], list(range(1, 11)))
        self.assertEqual((state["channels"], state["requests"], state["failed"], state["with_guide"]),
                         (12, 10, 9, 12))
        root = ET.parse(self.out / p.XMLTV_NAME).getroot()
        titles = {item.get("channel").rsplit(".", 1)[1]: item.findtext("title")
                  for item in root.findall("programme")}
        self.assertEqual(titles["5"], "Title < &")
        self.assertEqual({titles[str(i)] for i in (1, 2, 3, 4, 6, 7, 8, 9, 10, 11, 12)}, {"Cached"})
        self.assertEqual(len((self.out / p.M3U_NAME).read_text().splitlines()), 25)

    def test_all_404_sweep_is_an_outage_without_negative_cache(self):
        p = self.p
        cached = self.entry._replace(title="Cached")
        lineup = [CHANNELS[1]._replace(id=i, number=i, guide="/guide/{}".format(i)) for i in range(1, 11)]
        p.refresh(Client(*[[cached]] * 10, lineup=lineup), self.out, HOST, now=NOW, delay=0)
        state = p.refresh(Client(*[self.unavailable] * 10, lineup=lineup), self.out, HOST,
                          now=NOW + 60, delay=0)
        self.assertEqual((state["requests"], state["with_guide"]), (10, 10))
        cache = json.loads((self.out / p.CACHE_NAME).read_text())["channels"]
        self.assertFalse(any(snapshot["unavailable"] for snapshot in cache.values()))
        titles = [item.text for item in ET.parse(self.out / p.XMLTV_NAME).findall("./programme/title")]
        self.assertEqual(titles, ["Cached"] * 10)
        # The next sweep asks again instead of skipping the channels for a day.
        client = Client(*[[]] * 10, lineup=lineup)
        self.assertEqual(p.refresh(client, self.out, HOST, now=NOW + 120, delay=0)["requests"], 10)
        # One answered request means the 404s are per-channel: they are negative-cached.
        p.refresh(Client(*[self.unavailable] * 9, [], lineup=lineup), self.out, HOST, now=NOW + 180, delay=0)
        cache = json.loads((self.out / p.CACHE_NAME).read_text())["channels"]
        self.assertEqual(sum(snapshot["unavailable"] for snapshot in cache.values()), 9)

    def test_m3u_values_are_sanitized_for_utf8_and_the_separator(self):
        p = self.p
        name = 'Canal "X"\ud800\x01, HD'
        lineup = [CHANNELS[1]._replace(name=name, logo="https://logo.test/a\udfff.png")]
        text = p.build_m3u(lineup, [], HOST)
        self.assertEqual(text.splitlines()[1],
                         '#EXTINF:-1 tvg-id="cdntv.provider.test_8443.2" tvg-name="Canal X, HD" '
                         'tvg-logo="https://logo.test/a.png" group-title="" tvg-chno="10",Canal X, HD')
        p.write_atomic(self.out / p.M3U_NAME, text)
        self.assertEqual((self.out / p.M3U_NAME).read_text(encoding="utf-8"), text)
        p.refresh(Client([], lineup=lineup), self.out, HOST, now=NOW, delay=0)

    def test_cache_keeps_only_current_lineup(self):
        p = self.p
        p.refresh(Client([self.entry], [self.entry], [self.entry], [self.entry]), self.out, HOST,
                  now=NOW, delay=0)
        p.refresh(Client([self.entry], lineup=CHANNELS[:1]), self.out, HOST, now=NOW + 60, delay=0)
        cache = json.loads((self.out / p.CACHE_NAME).read_text())["channels"]
        self.assertEqual(list(cache), ["1"])

    def test_instance_template_and_discovery(self):
        p = self.p
        self.assertEqual(p.find_instance(self.out / "missing"), (1, False))
        lineup, epg = "/some&path/list.m3u", "/some<path/guide.xml"
        xml = p.instance_settings_xml(lineup, epg)
        root = ET.fromstring(xml)
        self.assertEqual(root.attrib, {'version': '2'})
        values = {item.get('id'): item.text for item in root}
        self.assertEqual(values, dict(kodi_addon_instance_name='CDNTV', kodi_addon_instance_enabled='true',
                                      m3uPathType='0', m3uPath=lineup, m3uRefreshMode='1',
                                      m3uRefreshIntervalMins='60', epgPathType='0', epgPath=epg,
                                      m3uCache='false', epgCache='false', epgTimeShift='0',
                                      epgTSOverride='false', startNum='1', numberByOrder='false',
                                      catchupEnabled='false', timeshiftEnabled='false',
                                      useInputstreamAdaptiveforHls='false', transformMulticastStreamUrls='false'))
        (self.out / 'instance-settings-2.xml').write_text(p.instance_settings_xml(lineup, epg, 'Other', 12))
        (self.out / 'instance-settings-8.xml').write_text('broken')
        (self.out / 'instance-settings-31.xml.bak').write_text(xml)
        (self.out / 'instance-settings-40.xml').mkdir()
        self.assertEqual(p.find_instance(self.out), (9, False))
        (self.out / 'instance-settings-5.xml').write_text(xml)
        self.assertEqual(p.find_instance(self.out), (5, True))
        self.assertEqual(p.find_instance(self.out, 'Other'), (2, True))
