"""Public CDNTV provider discovery, independent of Kodi and account state."""
import json
import os
import re
import tempfile
import time
import unicodedata
from collections import namedtuple
from contextlib import closing, nullcontext

DIRECTORY_URL = "https://s2.cdn.tv.br/providers"
Provider = namedtuple("Provider", "name host")
PROBE_OK = "ok"
PROBE_TLS = "tls"
PROBE_UNREACHABLE = "unreachable"
PROBE_NOT_CDNTV = "not_cdntv"
_MAX_BODY = 2 * 1024 * 1024
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PORT = re.compile(r"[0-9]{1,5}")


class ProviderError(Exception):
    """Provider lookup error safe to show without request details."""


def normalize_host(text) -> str:
    if not isinstance(text, str):
        raise ValueError("Invalid provider host")
    value = text.strip().lower()
    if value.startswith(("http://", "https://")):
        value = value.split("://", 1)[1]
    if value.endswith("/"):
        value = value[:-1]
    host, colon, port = value.partition(":")
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in host.split(".")):
        raise ValueError("Invalid provider host")
    if colon and (not _PORT.fullmatch(port) or not 1 <= int(port) <= 65535):
        raise ValueError("Invalid provider port")
    return value


def base_url(host, use_http=False) -> str:
    return ("http://" if use_http else "https://") + normalize_host(host)


def _fold(text):
    return "".join(char for char in unicodedata.normalize("NFKD", text)
                   if not unicodedata.category(char).startswith("M")).casefold()


def parse_directory(data) -> list:
    if not isinstance(data, list):
        raise ProviderError("Invalid provider directory")
    providers = {}
    shown = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        show = row.get("show")
        if not isinstance(name, str) or not name.strip():
            continue
        # JSON can carry lone surrogates; don't pass those to Kodi's UI.
        try:
            name.encode("utf-8")
            host = normalize_host(row.get("edge"))
        except ValueError:
            continue
        preferred = type(show) is int and show == 1
        if host not in providers or (preferred and host not in shown):
            providers[host] = Provider(name.strip(), host)
        if preferred:
            shown.add(host)
    return sorted(providers.values(), key=lambda provider: _fold(provider.name))


def _public_session(http):
    if http is not None:
        return nullcontext(http)
    import requests

    session = requests.Session()
    # In particular, don't allow requests to attach ~/.netrc credentials.
    session.trust_env = False
    return closing(session)


def _public_get(session, url, timeout):
    return closing(session.request("GET", url, timeout=timeout, stream=True,
                                   headers={"Accept": "application/json", "X-App-Type": "app"},
                                   allow_redirects=False))


def _read_json(response):
    body = bytearray()
    for chunk in response.iter_content(chunk_size=16384):
        if len(body) + len(chunk) > _MAX_BODY:
            raise ProviderError("Provider response too large")
        body.extend(chunk)
    return json.loads(body)


def _cached(path):
    try:
        with open(path, "rb") as source:
            state = json.loads(source.read(_MAX_BODY + 65536))
        if not isinstance(state, dict) or type(state.get("fetched")) not in (int, float):
            return None
        return state["fetched"], parse_directory(state.get("providers"))
    except (OSError, ValueError, RecursionError, ProviderError):
        return None


def _save(path, providers, fetched):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".providers-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump({"fetched": fetched, "providers": [{"edge": p.host, "name": p.name}
                                                         for p in providers]},
                      output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_directory(cache_path, http=None, clock=time.time, max_age=86400, timeout=(5, 15)) -> list:
    cached = _cached(cache_path)
    now = clock()
    if cached is not None and 0 <= now - cached[0] < max_age:
        return cached[1]
    try:
        with _public_session(http) as session, _public_get(session, DIRECTORY_URL, timeout) as response:
            if not 200 <= response.status_code < 300:
                raise ProviderError("Provider directory unavailable")
            providers = parse_directory(_read_json(response))
    except (OSError, ValueError, RecursionError, ProviderError):
        if cached is not None:
            return cached[1]
        raise ProviderError("Could not load provider directory") from None
    try:
        _save(cache_path, providers, now)
    except OSError:
        # A read-only profile should not prevent choosing a freshly fetched provider.
        pass
    return providers


def search(providers, query) -> list:
    needle = _fold(query.strip())
    return [provider for provider in providers
            if not needle or needle in _fold(provider.name) or needle in _fold(provider.host)]


def find(providers, host):
    try:
        host = normalize_host(host)
    except ValueError:
        return None
    return next((provider for provider in providers if provider.host == host), None)


def probe_server(host, use_http=False, http=None, timeout=(5, 10)) -> str:
    try:
        url = base_url(host, use_http) + "/categories"
        with _public_session(http) as session, _public_get(session, url, timeout) as response:
            if response.status_code == 401:
                return PROBE_OK
            if 200 <= response.status_code < 300:
                _read_json(response)
                return PROBE_OK
    except Exception as exc:
        names = {cls.__name__ for cls in type(exc).__mro__}
        if "SSLError" in names:
            return PROBE_TLS
        if names & {"ConnectionError", "Timeout", "TimeoutError", "gaierror", "herror"}:
            return PROBE_UNREACHABLE
    return PROBE_NOT_CDNTV
