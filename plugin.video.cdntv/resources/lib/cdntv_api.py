"""CDNTV API client, independent of Kodi."""
import hashlib
import json
import math
import os
import re
import tempfile
import time
from collections import namedtuple
from datetime import datetime, timezone
from urllib.parse import quote, unquote_plus, urljoin, urlsplit, urlunsplit

DEFAULT_BASE_URL = "https://play.seanetcarazinho.com.br"

Category = namedtuple("Category", "id name logo channels")
Channel = namedtuple("Channel", "id number name logo hls guide categories")
Programme = namedtuple("Programme", "title subtitle start stop desc")
GuideEntry = namedtuple("GuideEntry", "title subtitle start stop desc category")


class CdntvError(Exception):
    """A CDNTV error safe to show without request details."""


class AuthError(CdntvError):
    """Password authentication was rejected."""


class ApiError(CdntvError):
    """A service, transport, or response format error."""


class GuideUnavailable(ApiError):
    """The channel does not offer a guide."""


class _HttpError(ApiError):
    def __init__(self, status):
        self.status = status
        super().__init__("CDNTV HTTP error ({})".format(status))


class _Timeout(ApiError):
    pass


def _number(value):
    if type(value) is int or (isinstance(value, str) and value.isdecimal()):
        try:
            return int(value)
        except ValueError:
            pass
    raise ApiError("Invalid CDNTV number")


def _text(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ApiError("Invalid CDNTV text")
    return value


def _object(value):
    if not isinstance(value, dict):
        raise ApiError("Invalid CDNTV object")
    return value


def _array(value):
    if not isinstance(value, list):
        raise ApiError("Invalid CDNTV list")
    return value


def _expiry(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValueError
    result = float(value)
    if not math.isfinite(result):
        raise ValueError
    return result


def _append_query(url, query):
    parts = urlsplit(url)
    return urlunsplit(parts._replace(query=parts.query + "&" + query if parts.query else query))


def _check_url_text(url):
    # Reject ambiguous separators before URL joining or a consumer can reinterpret them.
    if not isinstance(url, str) or "\\" in url or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError


def _url_origin(url, allow_http=False):
    _check_url_text(url)
    parts = urlsplit(url)
    default_ports = {"https": 443, "http": 80} if allow_http else {"https": 443}
    if parts.scheme not in default_ports or not parts.hostname or parts.username is not None:
        raise ValueError
    port = parts.port
    return parts.scheme, parts.hostname, default_ports[parts.scheme] if port is None else port


_GUIDE_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:[.,](\d+))?(Z|[+-]\d{2}:?\d{2})?")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _guide_time(value):
    match = _GUIDE_TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError
    date, fraction, offset = match.groups()
    if offset == "Z":
        offset = "+00:00"
    elif offset:
        if int(offset[-2:]) >= 60:
            raise ValueError
        if len(offset) == 5:
            offset = offset[:3] + ":" + offset[3:]
    # Python 3.8 accepts exactly six fractional digits and no trailing Z.
    if fraction:
        date += "." + fraction[:6].ljust(6, "0")
    parsed = datetime.fromisoformat(date + (offset or "+00:00")).astimezone(timezone.utc)
    elapsed = parsed - _EPOCH
    return elapsed.days * 86400 + elapsed.seconds


_HLS_ATTRIBUTE = re.compile(r'(?:^|,)\s*([A-Z0-9-]+)\s*=\s*(?:"([^"]*)"|([^,"]*))')
_HLS_GROUP_TYPES = ("AUDIO", "SUBTITLES", "VIDEO")
_HLS_MAX_BYTES = 1024 * 1024


def hls_isa_compatible(master_text: str) -> bool:
    """Check whether all variant rendition group references are declared."""
    declared, required = set(), set()
    for line in master_text.lstrip("\ufeff").splitlines():
        tag, _, attributes = line.strip().partition(":")
        if tag not in ("#EXT-X-MEDIA", "#EXT-X-STREAM-INF"):
            continue
        values = {key: quoted if quoted is not None else bare.strip()
                  for key, quoted, bare in (match.groups() for match in _HLS_ATTRIBUTE.finditer(attributes))}
        if tag == "#EXT-X-MEDIA":
            declared.add((values.get("TYPE"), values.get("GROUP-ID")))
        else:
            required.update((kind, values[kind]) for kind in _HLS_GROUP_TYPES if kind in values)
    return required <= declared


class CdntvClient:
    def __init__(self, username, password, base_url=DEFAULT_BASE_URL, state_path=None,
                 http=None, clock=time.time, timeout=(5, 15), allow_http=False):
        try:
            self._origin = _url_origin(base_url, allow_http)
        except ValueError:
            raise ApiError("Invalid CDNTV base URL") from None
        if http is None:
            import requests
            http = requests.Session()
        self._http = http
        self._username = username
        self._password = password
        self._base = base_url
        self._state_path = os.fspath(state_path) if state_path is not None else None
        self._clock = clock
        self._timeout = timeout
        self._user_fp = hashlib.sha256((self._base + "\n" + username).encode("utf-8")).hexdigest()
        self._token, self._rtoken, self._expire = self._load_state()

    def _load_state(self):
        if self._state_path is not None:
            try:
                with open(self._state_path, encoding="utf-8") as source:
                    state = json.load(source)
                if (isinstance(state, dict) and state.get("base_url") == self._base
                        and state.get("user_fp") == self._user_fp):
                    token = state.get("token")
                    rtoken = state.get("rtoken")
                    if isinstance(token, str) and token and isinstance(rtoken, str) and rtoken:
                        return token, rtoken, _expiry(state.get("expire"))
            except (OSError, ValueError, OverflowError):
                pass
        return "", "", 0.0

    def _save_state(self, token, rtoken, expire):
        if self._state_path is None:
            return
        temporary = None
        try:
            parent = os.path.dirname(os.path.abspath(self._state_path))
            fd, temporary = tempfile.mkstemp(prefix=".cdntv-", suffix=".tmp", dir=parent)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                os.fchmod(target.fileno(), 0o600)
                json.dump({"base_url": self._base, "user_fp": self._user_fp,
                           "token": token, "rtoken": rtoken, "expire": expire}, target)
            os.replace(temporary, self._state_path)
            temporary = None
        except OSError:
            raise ApiError("Could not save CDNTV session") from None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def _url(self, path):
        try:
            return urljoin(self._base.rstrip("/") + "/", path)
        except ValueError:
            raise ApiError("Invalid CDNTV path") from None

    def _request(self, method, url, **kwargs):
        headers = {"Accept": "application/json", "X-App-Type": "app"}
        if "json" in kwargs:
            headers["Content-Type"] = "application/json"
        try:
            response = self._http.request(method, url, headers=headers, timeout=self._timeout,
                                          allow_redirects=False, **kwargs)
        except OSError as exc:
            # requests.Timeout is an OSError, but not a builtin TimeoutError.
            # Recognize it even for an injected Session, without importing requests.
            if isinstance(exc, TimeoutError) or any(
                cls.__module__ == "requests.exceptions" and cls.__name__ == "Timeout"
                for cls in type(exc).__mro__
            ):
                raise _Timeout("CDNTV request timed out") from None
            raise ApiError("CDNTV network error") from None
        except ValueError:
            raise ApiError("Invalid CDNTV request") from None
        status = response.status_code
        if not 200 <= status < 300:
            raise _HttpError(status)
        try:
            return response.json()
        except ValueError:
            raise ApiError("Invalid CDNTV JSON") from None

    def _authenticate(self, body, old_refresh=None):
        try:
            data = _object(self._request("POST", self._url("/auth"), json=body))
        except _HttpError as exc:
            if old_refresh is None and exc.status in (401, 403):
                raise AuthError("CDNTV login rejected") from None
            raise
        token = data.get("token")
        rtoken = old_refresh if old_refresh is not None else data.get("rtoken")
        if not isinstance(token, str) or not token or not isinstance(rtoken, str) or not rtoken:
            raise ApiError("Invalid CDNTV session")
        try:
            expires = data.get("expire")
            expire = (_expiry(expires) if expires is not None else
                      _expiry(self._clock() + _expiry(data.get("lifetime"))))
        except (ValueError, OverflowError):
            raise ApiError("Invalid CDNTV expiry") from None
        return token, rtoken, expire

    def _renew(self):
        self._token, self._expire = "", 0.0
        session = None
        if self._rtoken:
            try:
                session = self._authenticate({"token": self._rtoken}, old_refresh=self._rtoken)
            except ApiError:
                pass
        if session is None:
            session = self._authenticate({"username": self._username, "password": self._password,
                                          "location": {"latitude": None, "longitude": None}})
        self._save_state(*session)
        self._token, self._rtoken, self._expire = session
        return self._token

    def ensure_token(self) -> str:
        if self._token and self._expire - self._clock() > 600:
            return self._token
        return self._renew()

    def _token_url(self, url, token, suffix=""):
        try:
            return _append_query(url, "t=" + quote(token, safe="") + suffix)
        except ValueError:
            raise ApiError("Invalid CDNTV path") from None

    def _require_media_origin(self, url):
        try:
            if _url_origin(url, allow_http=self._origin[0] == "http") == self._origin:
                return url
        except ValueError:
            pass
        raise ApiError("unexpected media origin")

    def _media_url(self, path):
        try:
            _check_url_text(path)
            url = self._url(path)
        except (ApiError, ValueError):
            raise ApiError("unexpected media origin") from None
        return self._require_media_origin(url)

    def _get(self, path):
        return self._get_url(self._media_url(path))

    def _get_url(self, url, suffix="", guide=False):
        def get(token):
            try:
                return self._request("GET", self._token_url(url, token, suffix))
            except _HttpError as exc:
                if guide and exc.status == 404:
                    raise GuideUnavailable("CDNTV guide unavailable") from None
                raise

        token = self.ensure_token()
        try:
            return get(token)
        except _HttpError as exc:
            if exc.status != 401:
                raise
        return get(self._renew())

    def _logo(self, value):
        path = _text(value)
        return self._url(path) if path else ""

    def _channel(self, data):
        number = data.get("number")
        return Channel(_number(data.get("id")), _number(number) if number is not None else None,
                       _text(data.get("name")), self._logo(data.get("logo")), _text(data.get("hls")),
                       _text(data.get("guide")), tuple(_number(i) for i in
                                                      _array(data.get("categories", []))))

    def categories(self) -> list:
        categories = []
        for data in _array(self._get("/categories")):
            data = _object(data)
            channels = []
            for row in _array(data.get("channels")):
                row = _object(row)
                if row.get("id") is not None:
                    channels.append(self._channel(row))
            categories.append(Category(_number(data.get("id")), _text(data.get("name")),
                                       self._logo(data.get("logo") or data.get("favicon")), channels))
        return categories

    def channels(self) -> list:
        categories = self.categories()
        for category in categories:
            if category.id == 0:
                return category.channels
        channels = {}
        for category in categories:
            for channel in category.channels:
                channels.setdefault(channel.id, channel)
        return list(channels.values())

    def channel(self, channel_id) -> Channel:
        channel_id = _number(channel_id)
        try:
            channel = self._channel(_object(self._get("/channels/{}".format(channel_id))))
            if channel.id == channel_id:
                return channel
        except ApiError as exc:
            if isinstance(exc, _HttpError) and exc.status == 401:
                raise
        for channel in self.channels():
            if channel.id == channel_id:
                return channel
        raise ApiError("CDNTV channel not found")

    def stream_url(self, channel) -> str:
        if not channel.hls:
            raise ApiError("CDNTV channel has no HLS stream")
        return self._token_url(self._media_url(channel.hls), self.ensure_token())

    def fetch_master(self, url: str) -> str:
        """Read a bounded HLS playlist from an already authorized stream URL."""
        url = self._require_media_origin(url)
        try:
            with self._http.request("GET", url, timeout=self._timeout, stream=True,
                                    allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ApiError("CDNTV HLS request failed (HTTP {})".format(response.status_code))
                body = bytearray()
                for chunk in response.iter_content(chunk_size=16 * 1024):
                    if len(body) + len(chunk) > _HLS_MAX_BYTES:
                        raise ApiError("CDNTV HLS playlist too large")
                    body.extend(chunk)
            text = body.decode("utf-8-sig")
        except (OSError, ValueError):
            raise ApiError("Could not read CDNTV HLS playlist") from None
        if text.partition("\n")[0].strip() != "#EXTM3U":
            raise ApiError("Invalid CDNTV HLS playlist")
        return text

    def guide_now(self, channel) -> list:
        if not channel.guide:
            return []
        # Reject unsafe destinations rather than treating them as a missing guide.
        url = self._media_url(channel.guide)
        try:
            rows = self._get_url(url, "&now")
            return [Programme(*(_text(_object(row).get(field)) for field in Programme._fields))
                    for row in _array(rows)]
        except ApiError as exc:
            if isinstance(exc, _HttpError) and exc.status in (401, 403):
                raise
            return []

    def guide(self, channel, start, stop) -> list:
        if not channel.guide:
            raise GuideUnavailable("CDNTV guide unavailable")
        parts = urlsplit(self._media_url(channel.guide))
        # The guide path can carry other provider parameters; replace just the range/auth keys.
        reserved = {"t", "now", "start", "stop"}
        query = "&".join(item for item in parts.query.split("&")
                         if item and unquote_plus(item.partition("=")[0]) not in reserved)
        url = urlunsplit(parts._replace(query=query))
        try:
            suffix = "&start={}&stop={}".format(int(start), int(stop))
        except (TypeError, ValueError, OverflowError):
            raise ApiError("Invalid CDNTV guide window") from None
        rows = _array(self._get_url(url, suffix, guide=True))
        entries = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                start_time = _guide_time(row.get("start"))
                stop_time = _guide_time(row.get("stop"))
            except (ValueError, OverflowError):
                continue
            if stop_time <= start_time:
                continue
            text = [value if isinstance(value, str) else "" for value in
                    (row.get(field) for field in ("title", "subtitle", "desc", "category"))]
            entry = GuideEntry(text[0], text[1], start_time, stop_time, text[2], text[3])
            entries[entry] = None
        return sorted(entries, key=lambda entry: entry.start)
