import json
import ssl
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin.video.cdntv"))


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self.body = body
        self.closed = False

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.body), chunk_size):
            yield self.body[offset:offset + chunk_size]

    def close(self):
        self.closed = True


class Http:
    def __init__(self, *results):
        self.results = iter(results)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


class ProviderTests(unittest.TestCase):
    def setUp(self):
        from resources.lib import providers
        self.p = providers

    def test_normalize_host(self):
        for text, expected in [(" HTTPS://EXAMPLE.BR:8443/ ", "example.br:8443"),
                               ("http://local/", "local"), ("192.0.2.1", "192.0.2.1"),
                               ("abc-123.example/", "abc-123.example")]:
            with self.subTest(text=text):
                self.assertEqual(self.p.normalize_host(text), expected)
        for invalid in ("", "//example.br", "ftp://example.br", "user@example.br", "example.br//",
                        "example.br/path", "example.br?", "example.br#", "host\tname", "bad..host",
                        "-bad.host", "bad-.host", "a_b.example", "x%2eexample.br", "example.br:",
                        "example.br:0", "example.br:65536", "example.br:-80", "example.br:+80",
                        "example.br:one", "example.br\\other", "a" * 64 + ".example"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.p.normalize_host(invalid)
        self.assertEqual(self.p.base_url("http://EXAMPLE.BR/"), "https://example.br")
        self.assertEqual(self.p.base_url("example.br:80", True), "http://example.br:80")

    def test_directory_parse_search_and_find(self):
        p = self.p
        directory = p.parse_directory([None, {"edge": ""}, {"edge": "bad/path", "name": "Drop"},
                                       {"edge": "bad.test", "name": 42},
                                       {"edge": "Sao.example", "name": "First", "show": 0},
                                       {"edge": "sao.example", "name": "SÃO", "show": 1},
                                       {"edge": "sao.example", "name": "Other", "show": 1},
                                       {"edge": "a.test", "name": "Álfa", "show": None},
                                       {"edge": "z.test", "name": "Zulu"}])
        self.assertEqual(directory, [p.Provider("Álfa", "a.test"), p.Provider("SÃO", "sao.example"),
                                     p.Provider("Zulu", "z.test")])
        self.assertEqual(p.search([p.Provider("SÃO", "other.test")], " sao "),
                         [p.Provider("SÃO", "other.test")])
        self.assertEqual(p.search(directory, "Z.TEST"), [directory[-1]])
        self.assertEqual(p.search(directory, ""), directory)
        self.assertEqual(p.find(directory, "https://SAO.EXAMPLE/"), directory[1])
        self.assertIsNone(p.find(directory, "bad/path"))
        with self.assertRaises(p.ProviderError):
            p.parse_directory({})

    def test_directory_cache_refetch_fallback_and_body_limit(self):
        p = self.p
        good = Response(200, b'[{"edge":"old.test","name":"Old"}]')
        new = Response(200, b'[{"edge":"new.test","name":"New"}]')
        oversized = Response(200, b'x' * (2 * 1024 * 1024 + 1))
        redirected = Response(302, b'[]')
        http = Http(good, new, oversized, redirected, OSError("secret"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            for stamp, wanted in [(0, "Old"), (5, "Old"), (11, "New"), (22, "New"), (23, "New")]:
                found = p.load_directory(path, http=http, clock=lambda: stamp, max_age=10)
                self.assertEqual(found[0].name, wanted)
            self.assertEqual(len(http.calls), 4)
            self.assertTrue(all(resp.closed for resp in (good, new, oversized, redirected)))
            self.assertTrue(json.loads(path.read_text()))
            with self.assertRaises(p.ProviderError) as error:
                p.load_directory(path.with_name("missing.json"), http=http)
            self.assertNotIn("secret", str(error.exception))
        for method, url, kwargs in http.calls:
            self.assertEqual((method, url), ("GET", p.DIRECTORY_URL))
            self.assertFalse(kwargs["allow_redirects"])
            self.assertTrue(kwargs["stream"])
            self.assertNotIn("Authorization", kwargs.get("headers", {}))
            self.assertNotIn("auth", kwargs)

    def test_probe_outcomes_and_no_redirects(self):
        class SSLError(OSError):
            pass

        p = self.p
        for response, expected in [(Response(401, b''), p.PROBE_OK),
                                   (Response(200, b'{"some":"json"}'), p.PROBE_OK),
                                   (Response(200, b'<html>'), p.PROBE_NOT_CDNTV),
                                   (Response(302, b'{}'), p.PROBE_NOT_CDNTV),
                                   (Response(403, b'{}'), p.PROBE_NOT_CDNTV),
                                   (ssl.SSLError(), p.PROBE_TLS), (SSLError(), p.PROBE_TLS),
                                   (ConnectionError(), p.PROBE_UNREACHABLE),
                                   (TimeoutError(), p.PROBE_UNREACHABLE)]:
            with self.subTest(expected=expected, response=response):
                http = Http(response)
                self.assertEqual(p.probe_server("EXAMPLE.TEST", True, http=http), expected)
                [(method, url, kwargs)] = http.calls
                self.assertEqual((method, url), ("GET", "http://example.test/categories"))
                self.assertFalse(kwargs["allow_redirects"])
                self.assertNotIn("auth", kwargs)
                self.assertNotIn("Authorization", kwargs.get("headers", {}))
