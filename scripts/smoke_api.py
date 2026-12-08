#!/usr/bin/env python3
"""Verify authorized CDNTV login, lineup, one HLS manifest, and cache reuse."""
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, quote_plus, urlsplit

# Keep direct invocation from writing bytecode to the add-on directory.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin.video.cdntv"))
from resources.lib.cdntv_api import CdntvClient, DEFAULT_BASE_URL

CREDENTIALS = Path.home() / ".config/cdntv-kodi/credentials.env"
TIMEOUT = (5, 15)


class SmokeError(Exception):
    pass


class CountedHttp:
    def __init__(self, session):
        self.session = session
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        return self.session.request(method, url, **kwargs)


def load_credentials():
    values = dict(line.split("=", 1) for line in CREDENTIALS.read_text(encoding="utf-8").splitlines()
                  if line.startswith(("CDNTV_USER=", "CDNTV_PASS=")))
    username, password = values["CDNTV_USER"], values["CDNTV_PASS"]
    if not username or not password:
        raise SmokeError("credentials file has an empty field")
    return username, password


def sanitize(text, secrets):
    for secret in secrets:
        for form in (secret, quote(secret, safe=""), quote_plus(secret)):
            if form:
                text = text.replace(form, "<redacted>")
    return "".join(char for char in text if char.isprintable())


def main():
    stage = "Setup"
    try:
        import requests

        username, password = load_credentials()
        with tempfile.TemporaryDirectory(prefix="cdntv-smoke-") as directory, \
                requests.Session() as api, requests.Session() as media:
            state = Path(directory) / "session.json"
            client = CdntvClient(username, password, state_path=state, http=api, timeout=TIMEOUT)
            stage = "Login"
            client.ensure_token()
            print("Login OK")

            stage = "Lineup"
            channels = client.channels()
            categories = client.categories()
            if len(channels) < 5 or not categories:
                raise SmokeError("incomplete lineup")
            print("Channel count: {}".format(len(channels)))
            print("Category count: {}".format(len(categories)))

            stage = "Manifest"
            channel = next((channel for channel in channels if channel.hls), None)
            if channel is None:
                raise SmokeError("no HLS channel")
            url = client.stream_url(channel)
            parts = urlsplit(url)
            origin = urlsplit(DEFAULT_BASE_URL)
            if (parts.scheme, parts.netloc) != (origin.scheme, origin.netloc):
                raise SmokeError("unexpected manifest origin")
            cache = json.loads(state.read_text(encoding="utf-8"))
            secrets = username, password, cache["token"], cache["rtoken"]
            print("First five channels: " + ", ".join(sanitize(c.name, secrets) for c in channels[:5]))
            print("Manifest: " + sanitize(parts.hostname + parts.path, secrets)
                  + (" [query redacted]" if parts.query else ""))
            with media.get(url, stream=True, timeout=TIMEOUT, allow_redirects=False) as response:
                print("Manifest HTTP {}".format(response.status_code))
                if response.status_code != 200:
                    raise SmokeError("manifest request failed")
                first_line = response.raw.readline(64).rstrip(b"\r\n")
                if first_line != b"#EXTM3U":
                    raise SmokeError("manifest has an invalid first line")
                print("Manifest first line: " + first_line.decode("ascii"))

            stage = "Cache"
            counted = CountedHttp(api)
            successor = CdntvClient(username, password, state_path=state, http=counted, timeout=TIMEOUT)
            if successor.ensure_token() != cache["token"] or counted.calls:
                raise SmokeError("cached token was not reused")
            print("Cache reuse OK ({} HTTP calls)".format(counted.calls))
        return 0
    except SmokeError as exc:
        print("{} FAIL: {}".format(stage, exc), file=sys.stderr)
    except Exception as exc:
        # HTTP and parsing exceptions can carry a tokenized URL or a response body.
        print("{} FAIL ({})".format(stage, type(exc).__name__), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
