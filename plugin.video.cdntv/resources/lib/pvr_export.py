"""Token-free IPTV Simple playlist, XMLTV and guide refresh."""
import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape, quoteattr

from .cdntv_api import ApiError, AuthError, GuideEntry, GuideUnavailable

M3U_NAME = "cdntv.m3u"
XMLTV_NAME = "cdntv.xml"
CACHE_NAME = "guide-cache.json"
STATE_NAME = "state.json"
INSTANCE_NAME = "CDNTV"
PLUGIN_ID = "plugin.video.cdntv"
_HOUR = 3600
_DAY = 24 * _HOUR
_XML_HEADER = '<?xml version="1.0" encoding="UTF-8"?>'
_INVALID_XML = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_INSTANCE_FILE = re.compile(r"instance-settings-([0-9]+)\.xml")
_URL_QUERY = re.compile(r"((?:[a-z][a-z0-9+.-]*://|(?<!\w)/)[^\s<>\"'?#]*)\?[^\s<>\"'#]*", re.I)
_M3U_VALUE = str.maketrans("", "", '"\r\n')
# Sweep circuit breaker: consecutive non-404 guide failures before the remaining
# channels fall back to their cached entries, and the minimum number of requests for an
# all-404 sweep to count as a guide-wide outage rather than per-channel absence.
_MAX_CONSECUTIVE_FAILURES = 5
_OUTAGE_MIN_REQUESTS = 10


def tvg_id(host, channel_id) -> str:
    return "cdntv.{}.{}".format(host.replace(":", "_"), channel_id)


def _m3u_value(text):
    # IPTV Simple finds the display-name separator after the last quote, so neither an
    # attribute nor the display name may carry one; UTF-8 output must not see surrogates.
    return _INVALID_XML.sub("", text).translate(_M3U_VALUE)


def build_m3u(channels, categories, host) -> str:
    channels = list(channels)
    group_names = {category.id: category.name for category in categories if category.id != 0}
    numbers = Counter(channel.number for channel in channels if channel.number is not None)
    lines = ["#EXTM3U"]
    for channel in channels:
        groups = ";".join(group_names[group] for group in dict.fromkeys(channel.categories)
                          if group in group_names)
        attrs = [("tvg-id", tvg_id(host, channel.id)), ("tvg-name", channel.name),
                 ("tvg-logo", channel.logo), ("group-title", groups)]
        if numbers[channel.number] == 1:
            attrs.append(("tvg-chno", str(channel.number)))
        fields = " ".join('{}="{}"'.format(key, _m3u_value(value)) for key, value in attrs)
        lines.append("#EXTINF:-1 {},{}".format(fields, _m3u_value(channel.name)))
        lines.append("plugin://{}/?action=play&id={}".format(PLUGIN_ID, quote(str(channel.id), safe="")))
    return "\n".join(lines) + "\n"


def _xml_text(text):
    return escape(_INVALID_XML.sub("", text))


def _xml_attr(text):
    return quoteattr(_INVALID_XML.sub("", text))


def _xml_time(stamp):
    utc = datetime.fromtimestamp(stamp, timezone.utc)
    return "{:04d}{:%m%d%H%M%S} +0000".format(utc.year, utc)


def _overlaps(entry, start, stop):
    return entry.start < entry.stop and entry.start < stop and entry.stop > start


def build_xmltv(channels, guides, host, window_start, window_stop) -> str:
    channels = list(channels)
    lines = [_XML_HEADER, "<tv>"]
    for channel in channels:
        lines.append("  <channel id={}>".format(_xml_attr(tvg_id(host, channel.id))))
        lines.append("    <display-name>{}</display-name>".format(_xml_text(channel.name)))
        if channel.logo:
            lines.append("    <icon src={}/>".format(_xml_attr(channel.logo)))
        lines.append("  </channel>")
    for channel in channels:
        channel_id = _xml_attr(tvg_id(host, channel.id))
        for entry in guides.get(channel.id, ()):
            if not _overlaps(entry, window_start, window_stop):
                continue
            lines.append("  <programme channel={} start={} stop={}>".format(
                channel_id, _xml_attr(_xml_time(entry.start)), _xml_attr(_xml_time(entry.stop))))
            for tag, value in (("title", entry.title), ("sub-title", entry.subtitle),
                               ("desc", entry.desc), ("category", entry.category)):
                if value or tag == "title":
                    lines.append("    <{0}>{1}</{0}>".format(tag, _xml_text(value)))
            lines.append("  </programme>")
    lines.append("</tv>")
    return "\n".join(lines) + "\n"


def write_atomic(path, text, mode=0o644):
    parent = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix=".cdntv-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as target:
            os.fchmod(target.fileno(), mode)
            target.write(text)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            os.unlink(temporary)


class GuideCache:
    """Per-host guide snapshots. Mutations remain in memory until publication."""

    def __init__(self, path, host):
        self.path = Path(path)
        self.host = host
        self.channels = {}
        try:
            with self.path.open(encoding="utf-8") as source:
                data = json.load(source)
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(data, dict) or data.get("host") != host:
            return
        channels = data.get("channels")
        if not isinstance(channels, dict):
            return
        for key, snapshot in channels.items():
            if (not isinstance(snapshot, dict) or type(snapshot.get("fetched")) is not int
                    or type(snapshot.get("unavailable")) is not bool
                    or not isinstance(snapshot.get("entries"), list)):
                continue
            try:
                entries = [GuideEntry(**row) for row in snapshot["entries"]]
                for row in entries:
                    if (type(row.start) is not int or type(row.stop) is not int or row.start >= row.stop
                            or not all(isinstance(value, str) for value in
                                       (row.title, row.subtitle, row.desc, row.category))):
                        raise ValueError
                    # Treat times outside the XMLTV representable range as corrupt cache data.
                    _xml_time(row.start)
                    _xml_time(row.stop)
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            self.channels[key] = dict(fetched=snapshot["fetched"], unavailable=snapshot["unavailable"],
                                      entries=entries)

    def negative(self, channel_id, now):
        snapshot = self.channels.get(str(channel_id))
        return snapshot is not None and snapshot["unavailable"] and 0 <= now - snapshot["fetched"] < _DAY

    def entries(self, channel_id):
        snapshot = self.channels.get(str(channel_id))
        return snapshot["entries"] if snapshot is not None else []

    def record(self, channel_id, entries, now, unavailable=False):
        self.channels[str(channel_id)] = dict(fetched=now, unavailable=unavailable, entries=entries)

    def keep_only(self, channel_ids):
        keep = {str(channel_id) for channel_id in channel_ids}
        self.channels = {key: value for key, value in self.channels.items() if key in keep}

    def save(self):
        # Store only programme metadata, not API/lineup URLs. Also strip queries from
        # links embedded in programme text before persisting the cache.
        channels = {}
        for key, snapshot in self.channels.items():
            entries = [{field: _URL_QUERY.sub(r"\1", value) if isinstance(value, str) else value
                        for field, value in entry._asdict().items()} for entry in snapshot["entries"]]
            channels[key] = dict(snapshot, entries=entries)
        write_atomic(self.path, json.dumps(dict(host=self.host, channels=channels), separators=(",", ":")))


def refresh(client, out_dir, host, days=3, now=None, delay=0.25, sleep=time.sleep,
            should_abort=None) -> dict:
    abort = should_abort if should_abort is not None else lambda: False
    if abort():
        return {"aborted": True}
    if type(days) is not int or not 1 <= days <= 7:
        raise ValueError("EPG days must be between 1 and 7")
    now = int(time.time() if now is None else now)
    window_start, window_stop = now - 2 * _HOUR, now + days * _DAY
    request_start, request_stop = now - 6 * _HOUR, window_stop + 6 * _HOUR
    channels = client.channels()
    if not channels:
        # An empty M3U is a successful load for IPTV Simple and would drop every channel.
        raise ApiError("Empty CDNTV lineup")
    if abort():
        return {"aborted": True}
    categories = client.categories()
    out = Path(out_dir)
    cache = GuideCache(out / CACHE_NAME, host)
    guides = {}
    missing = []
    requests = failed = consecutive = 0

    def keep_window(channel_id, entries):
        kept = [entry for entry in entries if _overlaps(entry, window_start, window_stop)]
        if kept:
            guides[channel_id] = kept

    for channel in channels:
        if abort():
            return {"aborted": True}
        if cache.negative(channel.id, now):
            continue
        if not channel.guide:
            cache.record(channel.id, [], now, unavailable=True)
            continue
        if consecutive >= _MAX_CONSECUTIVE_FAILURES:
            # Breaker open: the guide service is failing; stop requesting and keep the
            # cached guide for the remaining channels.
            keep_window(channel.id, cache.entries(channel.id))
            continue
        if requests and delay > 0:
            sleep(delay)
            if abort():
                return {"aborted": True}
        requests += 1
        try:
            entries = client.guide(channel, request_start, request_stop)
        except GuideUnavailable:
            consecutive = 0
            missing.append(channel.id)
            continue
        except AuthError:
            raise
        except ApiError as exc:
            if getattr(exc, "status", None) == 401:
                # guide() already renewed once; a second 401 would repeat for every channel.
                raise
            failed += 1
            consecutive += 1
            entries = cache.entries(channel.id)
        else:
            consecutive = 0
            cache.record(channel.id, entries, now)
        keep_window(channel.id, entries)
    if missing and len(missing) == requests and requests >= _OUTAGE_MIN_REQUESTS:
        # Every request answered 404: a guide-wide outage, not channels without a guide.
        # Keep their cached guide and do not negative-cache them for a day.
        for channel_id in missing:
            keep_window(channel_id, cache.entries(channel_id))
    else:
        for channel_id in missing:
            cache.record(channel_id, [], now, unavailable=True)
    cache.keep_only(channel.id for channel in channels)
    if abort():
        return {"aborted": True}
    m3u = build_m3u(channels, categories, host)
    xmltv = build_xmltv(channels, guides, host, window_start, window_stop)
    state = dict(host=host, updated=now, channels=len(channels), with_guide=len(guides),
                 programmes=sum(map(len, guides.values())), requests=requests, failed=failed)
    if abort():
        return {"aborted": True}
    out.mkdir(parents=True, exist_ok=True)
    write_atomic(out / M3U_NAME, m3u)
    write_atomic(out / XMLTV_NAME, xmltv)
    cache.save()
    write_atomic(out / STATE_NAME, json.dumps(state))
    return state


def instance_settings_xml(m3u_path, epg_path, name=INSTANCE_NAME, refresh_minutes=60) -> str:
    settings = dict(kodi_addon_instance_name=name, kodi_addon_instance_enabled="true",
                    m3uPathType="0", m3uPath=os.fspath(m3u_path), m3uRefreshMode="1",
                    m3uRefreshIntervalMins=str(refresh_minutes), epgPathType="0", epgPath=os.fspath(epg_path),
                    m3uCache="false", epgCache="false", epgTimeShift="0", epgTSOverride="false",
                    startNum="1", numberByOrder="false", catchupEnabled="false", timeshiftEnabled="false",
                    useInputstreamAdaptiveforHls="false", transformMulticastStreamUrls="false")
    lines = [_XML_HEADER, '<settings version="2">']
    lines.extend("  <setting id={}>{}</setting>".format(_xml_attr(key), _xml_text(value))
                 for key, value in settings.items())
    return "\n".join(lines + ["</settings>", ""])


def find_instance(settings_dir, name=INSTANCE_NAME):
    instances = []
    try:
        for path in Path(settings_dir).iterdir():
            match = _INSTANCE_FILE.fullmatch(path.name)
            if match and path.is_file():
                instances.append((int(match[1]), path))
    except FileNotFoundError:
        return 1, False
    for instance_id, path in sorted(instances):
        try:
            # Local Kodi files are small UTF-8 settings without a DTD.
            with path.open(encoding="utf-8-sig") as source:
                text = source.read(256 * 1024 + 1)
            if len(text) > 256 * 1024 or "<!DOCTYPE" in text:
                continue
            root = ET.fromstring(text)
        except (OSError, ValueError, ET.ParseError):
            continue
        if root.findtext("setting[@id='kodi_addon_instance_name']") == name:
            return instance_id, True
    return (max(item[0] for item in instances) + 1 if instances else 1), False
