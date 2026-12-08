import json
import os
import stat
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin.video.cdntv"))
from resources.lib.cdntv_api import (ApiError, AuthError, Category, CdntvClient,
                                    Channel, DEFAULT_BASE_URL, Programme,
                                    hls_isa_compatible)

USER = "example-account"
PASSWORD = "example-passphrase"
NOW = 10_000
TOKEN = "access /+?&=☃"
REFRESH = "example-refresh-token"


def auth(token=TOKEN, **fields):
    return {"token": token, "rtoken": REFRESH, "expire": NOW + 3_600, **fields}


def row(channel_id, **fields):
    return {"id": channel_id, "name": "Channel {}".format(channel_id), **fields}


class Response:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self.data = data

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class FakeHttp:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return Response(*result)


class HlsTests(unittest.TestCase):
    def test_rendition_references_require_matching_type_and_group(self):
        master = ('#EXTM3U\n#EXT-X-VERSION:3\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=3364017,RESOLUTION=1280x720,'
                  'CODECS="avc1.4d001f,mp4a.40.2",AUDIO="audio"\n720p/chunks.m3u8\n')
        self.assertFalse(hls_isa_compatible(master))
        self.assertFalse(hls_isa_compatible(master + '#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="audio"\n'))
        valid = master + '#EXT-X-MEDIA:NAME="Main, stereo",GROUP-ID="audio",TYPE=AUDIO\n'
        self.assertTrue(hls_isa_compatible('\ufeff' + valid.replace('\n', '\r\n')))
        for kind in ('AUDIO', 'VIDEO', 'SUBTITLES'):
            with self.subTest(kind=kind):
                variant = f'#EXT-X-STREAM-INF:{kind}="alternate,group",BANDWIDTH=1000\n360p.m3u8\n'
                self.assertFalse(hls_isa_compatible(valid + variant))
                rendition = f'#EXT-X-MEDIA:TYPE={kind},GROUP-ID="alternate,group",NAME="Alt"\n'
                self.assertTrue(hls_isa_compatible(valid + rendition + variant))

    def test_media_playlist_does_not_need_renditions(self):
        self.assertTrue(hls_isa_compatible('#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\n1.ts\n'))

    def test_fetch_master_rejects_off_origin_before_http(self):
        http = FakeHttp()
        client = CdntvClient(USER, PASSWORD, http=http)
        for origin in ('http://play.seanetcarazinho.com.br', DEFAULT_BASE_URL + ':444',
                       'https://user@play.seanetcarazinho.com.br', 'https://other.invalid'):
            with self.subTest(origin=origin), self.assertRaises(ApiError) as error:
                client.fetch_master(origin + '/master.m3u8?t=fake-secret')
            self.assertNotIn('fake-secret', str(error.exception))
        self.assertEqual([], http.calls)

    def test_fetch_master_bounds_body_and_closes_response(self):
        from unittest.mock import MagicMock, Mock

        url = DEFAULT_BASE_URL + ':443/master.m3u8?t=fake-secret'
        text = '#EXTM3U\r\n#EXT-X-TARGETDURATION:5\r\n'
        for status, chunks, expected in (
            (200, [b'\xef\xbb\xbf', text.encode('utf-8')], text),
            (200, [b'x' * (1024 * 1024), b'x'], None),
            (200, [b'<html>not HLS</html>'], None),
            (302, [], None),
        ):
            with self.subTest(status=status, expected=expected):
                response = MagicMock(status_code=status)
                response.__enter__.return_value = response
                response.iter_content.return_value = iter(chunks)
                http = Mock()
                http.request.return_value = response
                client = CdntvClient(USER, PASSWORD, http=http, timeout=(1, 2))
                if expected is None:
                    with self.assertRaises(ApiError) as error:
                        client.fetch_master(url)
                    self.assertNotIn('fake-secret', str(error.exception))
                else:
                    self.assertEqual(expected, client.fetch_master(url))
                http.request.assert_called_once_with('GET', url, timeout=(1, 2), stream=True,
                                                     allow_redirects=False)
                response.__exit__.assert_called_once()
                if status != 200:
                    response.iter_content.assert_not_called()


class ApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "session.json"

    def client(self, *responses, user=USER, base=DEFAULT_BASE_URL, persist=True):
        http = FakeHttp(*responses)
        return CdntvClient(user, PASSWORD, base, self.state if persist else None,
                           http=http, clock=lambda: NOW), http

    def test_password_login_request_and_in_memory_reuse(self):
        client, http = self.client((200, auth()), persist=False)
        self.assertEqual(client.ensure_token(), TOKEN)
        self.assertEqual(client.ensure_token(), TOKEN)
        [(method, url, kwargs)] = http.calls
        self.assertEqual((method, url), ("POST", DEFAULT_BASE_URL + "/auth"))
        self.assertEqual(kwargs["json"], {"username": USER, "password": PASSWORD,
                                            "location": {"latitude": None, "longitude": None}})
        self.assertEqual(kwargs["headers"]["Accept"], "application/json")
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/json")
        self.assertEqual(kwargs["headers"]["X-App-Type"], "app")
        self.assertEqual(kwargs["timeout"], (5, 15))
        self.assertFalse(self.state.exists())

    def test_cache_is_reused_without_http_and_keeps_only_expected_fields(self):
        client, _ = self.client((200, auth(username=USER, password=PASSWORD)))
        client.ensure_token()
        raw = self.state.read_text(encoding="utf-8")
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)
        self.assertNotIn(USER, raw)
        self.assertNotIn(PASSWORD, raw)
        expected_fp = sha256((DEFAULT_BASE_URL + "\n" + USER).encode()).hexdigest()
        self.assertEqual(json.loads(raw), {"base_url": DEFAULT_BASE_URL, "user_fp": expected_fp,
                                          "token": TOKEN, "rtoken": REFRESH, "expire": NOW + 3600})
        successor, http = self.client()
        self.assertEqual(successor.ensure_token(), TOKEN)
        self.assertEqual(http.calls, [])

    def test_refresh_at_threshold_atomically_replaces_cache_and_keeps_refresh_token(self):
        for remaining in (599, 600):
            with self.subTest(remaining=remaining):
                if self.state.exists():
                    self.state.unlink()
                client, _ = self.client((200, auth(expire=NOW + remaining)))
                client.ensure_token()
                os.chmod(self.state, 0o644)
                old_inode = self.state.stat().st_ino
                successor, http = self.client((200, {"token": "fresh", "expire": NOW + 3600}))
                self.assertEqual(successor.ensure_token(), "fresh")
                self.assertEqual([kwargs["json"] for _, _, kwargs in http.calls], [{"token": REFRESH}])
                self.assertEqual(json.loads(self.state.read_text())["rtoken"], REFRESH)
                self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)
                self.assertNotEqual(self.state.stat().st_ino, old_inode)
                self.assertEqual(list(self.state.parent.iterdir()), [self.state])

    def test_refresh_failure_falls_back_to_password_login(self):
        client, http = self.client((200, auth(expire=NOW + 60)), (403, {}),
                                   (200, auth("new-access", rtoken="new-refresh")))
        client.ensure_token()
        self.assertEqual(client.ensure_token(), "new-access")
        self.assertEqual([kwargs["json"].get("token") for _, _, kwargs in http.calls],
                         [None, REFRESH, None])
        self.assertEqual(json.loads(self.state.read_text())["rtoken"], "new-refresh")

    def test_rejected_password_login_raises_auth_error(self):
        for status in (401, 403):
            with self.subTest(status=status):
                client, _ = self.client((status, {"detail": PASSWORD}))
                with self.assertRaises(AuthError) as error:
                    client.ensure_token()
                self.assertNotIn(PASSWORD, str(error.exception))
                self.assertFalse(self.state.exists())

    def test_cache_is_ignored_for_different_user_or_base(self):
        for changes in ({"user": "second-account"}, {"base": "https://other.invalid"},
                        {"base": DEFAULT_BASE_URL + "/"}):
            with self.subTest(changes=changes):
                if self.state.exists():
                    self.state.unlink()
                client, _ = self.client((200, auth()))
                client.ensure_token()
                successor, http = self.client((200, auth("different")), **changes)
                self.assertEqual(successor.ensure_token(), "different")
                self.assertIn("password", http.calls[0][2]["json"])

    def test_corrupt_cache_is_replaced(self):
        self.state.write_text("not json", encoding="utf-8")
        client, _ = self.client((200, auth()))
        self.assertEqual(client.ensure_token(), TOKEN)
        self.assertEqual(json.loads(self.state.read_text())["token"], TOKEN)

    def test_categories_401_forces_refresh_and_retries_only_once(self):
        for retry_status in (200, 401):
            with self.subTest(retry_status=retry_status):
                client, http = self.client((200, auth()), (401, {}),
                                           (200, {"token": "fresh", "expire": NOW + 3600}),
                                           (retry_status, []), persist=False)
                if retry_status == 200:
                    self.assertEqual(client.categories(), [])
                else:
                    with self.assertRaises(ApiError):
                        client.categories()
                self.assertEqual([method for method, _, _ in http.calls], ["POST", "GET", "POST", "GET"])
                self.assertEqual(http.calls[2][2]["json"], {"token": REFRESH})
                self.assertEqual(self.request_query(http.calls[1])["t"], [TOKEN])
                self.assertEqual(self.request_query(http.calls[3])["t"], ["fresh"])

    def test_rejected_refresh_and_relogin_propagates_auth_error(self):
        client, http = self.client((200, auth()), (401, {}), (401, {}), (403, {}))
        with self.assertRaises(AuthError):
            client.categories()
        self.assertEqual([method for method, _, _ in http.calls], ["POST", "GET", "POST", "POST"])
        self.assertEqual(http.calls[2][2]["json"], {"token": REFRESH})
        self.assertEqual(http.calls[3][2]["json"]["password"], PASSWORD)

    def test_category_order_and_channel_normalization(self):
        data = [{"id": 2, "name": "Sports", "favicon": "/sports.png", "channels": [row(9)]},
                {"id": 0, "name": "All", "channels": [row(3, number="07", logo="logo.png",
                     categories=[2, 0], hls="/video?ch=x", guide="/guide"),
                     {"name": "Skip"}, row(5, logo="https://images.invalid/logo.png"), row(6, number=None)]}]
        client, _ = self.client((200, auth()), (200, data), (200, data))
        groups = client.categories()
        self.assertEqual(groups[0], Category(2, "Sports", DEFAULT_BASE_URL + "/sports.png", [
            Channel(9, None, "Channel 9", "", "", "", ())]))
        channels = client.channels()
        self.assertEqual([group.id for group in groups], [2, 0])
        self.assertEqual([channel.id for channel in channels], [3, 5, 6])
        self.assertEqual(channels[0], Channel(3, 7, "Channel 3", DEFAULT_BASE_URL + "/logo.png",
                                             "/video?ch=x", "/guide", (2, 0)))
        self.assertEqual(channels[1].logo, "https://images.invalid/logo.png")
        self.assertIsNone(channels[1].number)
        self.assertIsNone(channels[2].number)

    def test_channels_fallback_union_keeps_first_by_id(self):
        data = [{"id": 4, "name": "First", "channels": [row(3), row(2)]},
                {"id": 5, "name": "Second", "channels": [row(2, name="Duplicate"), row(1)]}]
        client, _ = self.client((200, auth()), (200, data))
        self.assertEqual([(c.id, c.name) for c in client.channels()],
                         [(3, "Channel 3"), (2, "Channel 2"), (1, "Channel 1")])

    def test_channel_detail_and_list_fallback(self):
        client, http = self.client((200, auth()), (200, row(5)), (404, {}),
                                   (200, [{"id": 0, "name": "All", "channels": [row(4)]}]))
        self.assertEqual(client.channel("5").id, 5)
        self.assertEqual(client.channel(4).id, 4)
        self.assertEqual([urlsplit(url).path for _, url, _ in http.calls],
                         ["/auth", "/channels/5", "/channels/4", "/categories"])

    def test_channel_not_found_raises_api_error(self):
        client, _ = self.client((200, auth()), (404, {}), (200, []))
        with self.assertRaises(ApiError):
            client.channel(5)

    def test_stream_url_joins_query_encodes_token_and_refreshes(self):
        client, _ = self.client((200, auth("old", expire=NOW + 10)),
                                (200, {"token": TOKEN, "expire": NOW + 3600}))
        client.ensure_token()
        channel = Channel(1, None, "Video", "", "/video.m3u8?ch=source%2Bvalue", "", ())
        self.assertEqual(client.stream_url(channel), DEFAULT_BASE_URL +
                         "/video.m3u8?ch=source%2Bvalue&t=access%20%2F%2B%3F%26%3D%E2%98%83")
        self.assertIn("/video.m3u8?t=", client.stream_url(channel._replace(hls="/video.m3u8")))
        with self.assertRaises(ApiError):
            client.stream_url(channel._replace(hls=""))

    def test_regression_invalid_base_rejected_before_http(self):
        for base in ("http://example.invalid", "https://user:pass@example.invalid",
                     "https://@example.invalid", "https:///missing-host",
                     "https://example.invalid:bad"):
            with self.subTest(base=base):
                http = FakeHttp((200, auth()))
                with self.assertRaisesRegex(ApiError, "^Invalid CDNTV base URL$"):
                    CdntvClient(USER, PASSWORD, base, http=http).ensure_token()
                self.assertEqual(http.calls, [])

    def test_regression_off_origin_stream_and_guide_rejected_before_http(self):
        base = "https://example.invalid"
        for path in ("https://other.invalid/media", "//other.invalid/media",
                     "http://example.invalid/media", "https://example.invalid:444/media",
                     "https://other.invalid\\@example.invalid/media"):
            channel = Channel(1, 1, "Video", "", path, path, ())
            client, http = self.client((200, auth()), (200, []), base=base, persist=False)
            for method in (client.stream_url, client.guide_now):
                with self.subTest(path=path, method=method.__name__):
                    with self.assertRaisesRegex(ApiError, "^unexpected media origin$"):
                        method(channel)
                    self.assertEqual(http.calls, [])

    def test_guide_preserves_times_and_adds_now_flag(self):
        entry = {"title": "Show", "subtitle": "Episode", "start": "2026-12-08T08:00:00",
                 "stop": "2026-12-08T08:30:00", "desc": "Description"}
        client, http = self.client((200, auth()), (200, [entry]))
        channel = Channel(1, 1, "Video", "", "", "/channels/1/guide", ())
        self.assertEqual(client.guide_now(channel), [Programme(**entry)])
        self.assertEqual(self.request_query(http.calls[1]), {"t": [TOKEN], "now": [""]})

    def test_unavailable_guide_is_empty(self):
        channel = Channel(1, 1, "Video", "", "", "/channels/1/guide", ())
        for result in ((404, {}), (500, {}), TimeoutError("sensitive timeout info"), (200, [])):
            with self.subTest(result=result):
                client, _ = self.client((200, auth()), result, persist=False)
                self.assertEqual(client.guide_now(channel), [])
        client, http = self.client()
        self.assertEqual(client.guide_now(channel._replace(guide="")), [])
        self.assertEqual(http.calls, [])

    def test_regression_non_auth_guide_errors_are_empty(self):
        channel = Channel(1, 1, "Video", "", "", "/guide", ())
        for result in (OSError("offline"), (502, {}), (200, ValueError("bad JSON")),
                       (200, {}), (200, [{"title": 42}])):
            with self.subTest(result=result):
                client, _ = self.client((200, auth()), result, persist=False)
                self.assertEqual(client.guide_now(channel), [])

    def test_api_errors_do_not_expose_request_or_response_data(self):
        secret = "{}?t={} & {} {}".format(DEFAULT_BASE_URL, TOKEN, USER, PASSWORD)
        for result in ((502, secret), OSError(secret), (200, ValueError(secret)),
                       (200, {"bad response": secret}), (200, [{"id": None}])):
            with self.subTest(result=result):
                client, _ = self.client((200, auth()), result, persist=False)
                with self.assertRaises(ApiError) as error:
                    client.categories()
                for part in (DEFAULT_BASE_URL, TOKEN, USER, PASSWORD):
                    self.assertNotIn(part, str(error.exception))

    def test_http_opt_in_keeps_scheme_host_and_port_checks(self):
        base = "http://provider.invalid"
        http = FakeHttp((200, auth()))
        with self.assertRaises(ApiError):
            CdntvClient(USER, PASSWORD, base, http=http)
        client = CdntvClient(USER, PASSWORD, base, http=http, clock=lambda: NOW, allow_http=True)
        channel = Channel(1, None, "Video", "", "", "", ())
        for url in ("https://provider.invalid:80/media", "http://provider.invalid:443/media",
                    "http://other.invalid/media", "http://user@provider.invalid/media"):
            with self.subTest(url=url):
                with self.assertRaises(ApiError):
                    client.stream_url(channel._replace(hls=url))
                with self.assertRaises(ApiError):
                    client.fetch_master(url)
        self.assertEqual(http.calls, [])
        self.assertTrue(client.stream_url(channel._replace(hls="http://provider.invalid:80/media"))
                        .startswith("http://provider.invalid:80/media?t="))
        self.assertEqual(http.calls[0][1], base + "/auth")

    def test_guide_range_normalizes_utc_and_offsets_and_discards_bad_rows(self):
        from resources.lib.cdntv_api import GuideEntry
        early = dict(title="Start", start="1970-01-01T02:01:00+02:00",
                     stop="1970-01-01T00:02:00Z", category="News")
        late = dict(title="Later", subtitle="Episode", start="1970-01-01T00:02:00",
                    stop="1970-01-01T00:03:00", desc="Details")
        client, http = self.client((200, auth()), (200, [late, early, early, None,
                                    dict(early, start=None), dict(early, stop="garbage"),
                                    dict(early, stop="1970-01-01T00:00:00")]))
        channel = Channel(1, None, "Video", "", "", "/guide?now&start=1&lang=pt", ())
        self.assertEqual(client.guide(channel, 0, 259200), [
            GuideEntry("Start", "", 60, 120, "", "News"),
            GuideEntry("Later", "Episode", 120, 180, "Details", ""),
        ])
        self.assertEqual(self.request_query(http.calls[-1]),
                         {"t": [TOKEN], "start": ["0"], "stop": ["259200"], "lang": ["pt"]})

    def test_guide_renew_and_error_mapping(self):
        from resources.lib.cdntv_api import GuideUnavailable
        channel = Channel(1, None, "Video", "", "", "/guide", ())
        client, http = self.client((200, auth()), (401, {}),
                                   (200, {"token": "new", "expire": NOW + 3600}), (404, {}))
        with self.assertRaises(GuideUnavailable):
            client.guide(channel._replace(guide=""), 0, 100)
        self.assertEqual(http.calls, [])
        with self.assertRaises(GuideUnavailable):
            client.guide(channel, 0, 100)
        self.assertEqual([call[0] for call in http.calls], ["POST", "GET", "POST", "GET"])
        self.assertEqual(self.request_query(http.calls[-1])["t"], ["new"])
        for responses, expected in [(((404, {}),), ApiError),
                                    (((200, auth()), (500, {})), ApiError),
                                    (((200, auth()), (401, {}), (401, {}), (403, {})), AuthError)]:
            with self.subTest(expected=expected):
                client, _ = self.client(*responses, persist=False)
                with self.assertRaises(expected) as error:
                    client.guide(channel, 0, 100)
                self.assertNotIsInstance(error.exception, GuideUnavailable)

    @staticmethod
    def request_query(call):
        _, url, kwargs = call
        query = parse_qs(urlsplit(url).query, keep_blank_values=True)
        if isinstance(kwargs.get("params"), dict):
            query.update({key: [value] for key, value in kwargs["params"].items()})
        return query


if __name__ == "__main__":
    unittest.main()
