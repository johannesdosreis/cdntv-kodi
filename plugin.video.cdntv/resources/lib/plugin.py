"""Kodi directory and playback routes for CDNTV."""

import json
import os
import re
from functools import lru_cache
from urllib.parse import parse_qs, urlencode, urlsplit

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib import cdntv_api, providers

ADDON_NAME = "CDNTV"
ADDON_ID = "plugin.video.cdntv"
ISA = "inputstream.adaptive"
PROVIDER_LIMIT = 500


class MissingProvider(Exception):
    pass


class MissingCredentials(Exception):
    pass


class InvalidRoute(Exception):
    pass


class SettingsWriteError(Exception):
    pass


def provider_server(addon):
    host = addon.getSettingString("provider_host").strip()
    if host:
        try:
            return providers.normalize_host(host), addon.getSettingBool("use_http")
        except ValueError:
            raise MissingProvider from None
    legacy = addon.getSettingString("base_url").strip()
    if legacy.lower().startswith("https://") and not any(c.isspace() for c in legacy):
        try:
            parts = urlsplit(legacy)
            if (parts.netloc and parts.username is None and parts.path in ("", "/")
                    and "?" not in legacy and "#" not in legacy):
                return providers.normalize_host(parts.netloc), False
        except ValueError:
            pass
    raise MissingProvider


def credentials(addon):
    username = addon.getSettingString("username")
    password = addon.getSettingString("password")
    if not username.strip() or not password:
        raise MissingCredentials
    return username, password


def profile_dir(addon):
    return xbmcvfs.translatePath(addon.getAddonInfo("profile"))


def epg_days(addon):
    return min(7, max(1, addon.getSettingInt("epg_days") or 3))


def make_client(addon):
    host, use_http = provider_server(addon)
    username, password = credentials(addon)
    profile = profile_dir(addon)
    xbmcvfs.mkdirs(profile)
    return cdntv_api.CdntvClient(
        username, password, base_url=providers.base_url(host, use_http),
        state_path=os.path.join(profile, "session.json"), allow_http=use_http,
    )


def _catalog_error(error):
    xbmc.log(type(error).__name__, xbmc.LOGDEBUG)


@lru_cache(maxsize=None)
def _read_catalog(path, field):
    """Read the singular, numbered entries used by the add-on's catalogs."""
    strings = {}
    entry = {}
    current = None

    def save_entry():
        context = entry.get("msgctxt", "")
        if re.fullmatch(r"#[0-9]+", context) and entry.get(field):
            strings[int(context[1:])] = entry[field]
        entry.clear()

    try:
        with open(path, encoding="utf-8-sig") as catalog:
            for line in catalog:
                line = line.strip()
                if not line:
                    save_entry()
                    current = None
                elif line.startswith("#"):
                    continue
                elif line.startswith('"') and current is not None:
                    entry[current] += json.loads(line)
                else:
                    current, _, value = line.partition(" ")
                    if current == "msgctxt":
                        save_entry()
                    if current in ("msgctxt", "msgid", "msgstr"):
                        if not value.lstrip().startswith('"'):
                            raise ValueError("Expected a quoted PO string")
                        entry[current] = json.loads(value)
                    else:
                        current = None
            save_entry()
    except (OSError, ValueError) as error:
        _catalog_error(error)
        return {}
    return strings


def _text(addon, string_id):
    text = addon.getLocalizedString(string_id)
    if text:
        return text

    try:
        locale = xbmc.getLanguage(xbmc.ISO_639_1, True).lower().replace("-", "_")
    except Exception as error:
        _catalog_error(error)
        locale = "pt_br"

    try:
        path = addon.getAddonInfo("path")
        if not path:
            return ""
        if path.startswith("special://"):
            path = xbmcvfs.translatePath(path)
        if not path:
            return ""
        languages = os.path.join(path, "resources", "language")
        for language in dict.fromkeys((locale, "pt_br", "en_gb")):
            if not re.fullmatch(r"[a-z]{2}(?:_[a-z]{2})?", language):
                continue
            folder = os.path.join(languages, "resource.language." + language)
            if language not in ("pt_br", "en_gb") and not os.path.isdir(folder):
                continue
            catalog = _read_catalog(os.path.join(folder, "strings.po"),
                                    "msgid" if language == "en_gb" else "msgstr")
            if string_id in catalog:
                return catalog[string_id]
    except Exception as error:
        _catalog_error(error)
    return ""


def _route_url(base_url, **params):
    return base_url + "?" + urlencode(params)


def _folders(client, addon, base_url):
    categories = client.categories()
    folders = [(0, _text(addon, 30006), "")]
    folders.extend((category.id, category.name, category.logo)
                   for category in categories if category.id != 0 and category.channels)
    entries = []
    for category_id, name, logo in folders:
        item = xbmcgui.ListItem(name, offscreen=True)
        if logo:
            item.setArt({"icon": logo, "thumb": logo})
        entries.append((_route_url(base_url, action="list", cat=category_id), item, True))
    return entries


def _guide_plot(addon, programmes):
    lines = []
    if programmes:
        lines.append(_text(addon, 30013).format(title=programmes[0].title))
        if len(programmes) > 1:
            lines.append(_text(addon, 30014).format(title=programmes[1].title))
    return "\n".join(lines)


def _channels(client, addon, base_url, category_id):
    if category_id == 0:
        channels = client.channels()
    else:
        channels = next((category.channels for category in client.categories()
                         if category.id == category_id), ())
    show_guide = addon.getSettingBool("show_guide")
    entries = []
    for channel in channels:
        label = channel.name if channel.number is None else f"{channel.number} - {channel.name}"
        item = xbmcgui.ListItem(label, offscreen=True)
        item.setArt({"icon": channel.logo, "thumb": channel.logo})
        item.setProperty("IsPlayable", "true")
        info = item.getVideoInfoTag()
        info.setTitle(channel.name)
        info.setMediaType("video")
        if show_guide:
            try:
                programmes = client.guide_now(channel)
            except cdntv_api.AuthError:
                raise
            except cdntv_api.CdntvError:
                programmes = []
            plot = _guide_plot(addon, programmes)
            if plot:
                info.setPlot(plot)
        entries.append((_route_url(base_url, action="play", id=channel.id), item, False))
    return entries


def _play_item(client, addon, channel_id):
    channel = client.channel(channel_id)
    url = client.stream_url(channel)
    item = xbmcgui.ListItem(label=channel.name, path=url, offscreen=True)
    item.getVideoInfoTag().setTitle(channel.name)
    item.setArt({"icon": channel.logo, "thumb": channel.logo})
    item.setMimeType("application/vnd.apple.mpegurl")
    item.setContentLookup(False)
    if addon.getSettingBool("use_isa") and xbmc.getCondVisibility(f"System.AddonIsEnabled({ISA})"):
        try:
            master = client.fetch_master(url)
        except cdntv_api.ApiError as error:
            xbmc.log(f"CDNTV HLS probe: {type(error).__name__}", xbmc.LOGDEBUG)
        else:
            if cdntv_api.hls_isa_compatible(master):
                item.setProperty("inputstream", ISA)
    return item


def _numeric_parameter(params, key):
    values = params.get(key, ())
    if len(values) != 1:
        raise InvalidRoute
    try:
        return int(values[0])
    except ValueError:
        raise InvalidRoute from None


def _notify(message, icon=xbmcgui.NOTIFICATION_ERROR):
    xbmcgui.Dialog().notification(ADDON_NAME, message, icon)


def request_refresh():
    xbmc.executebuiltin(f"NotifyAll({ADDON_ID},refresh)")


def select_provider(addon):
    """Return whether settings changed, without saving on any cancelled dialog."""
    dialog = xbmcgui.Dialog()
    profile = profile_dir(addon)
    xbmcvfs.mkdirs(profile)
    try:
        directory = providers.load_directory(os.path.join(profile, "providers.json"))
    except providers.ProviderError as error:
        _catalog_error(error)
        _notify(_text(addon, 30028))
        matches = []
    else:
        # Dialog.input returns "" for both cancel and an empty confirmation.
        # A visually blank space lets OK browse all while Back cancels.
        query = dialog.input(_text(addon, 30026), " ")
        if not query:
            return False
        matches = providers.search(directory, query.strip())
    if len(matches) > PROVIDER_LIMIT:
        _notify(_text(addon, 30029), xbmcgui.NOTIFICATION_INFO)
    matches = matches[:PROVIDER_LIMIT]
    choices = [_text(addon, 30027)] + [f"{p.name} — {p.host}" for p in matches]
    index = dialog.select(_text(addon, 30015), choices)
    if not 0 <= index < len(choices):
        return False
    if index:
        name, host = matches[index - 1]
    else:
        entered = dialog.input(_text(addon, 30027))
        if not entered:
            return False
        try:
            host = providers.normalize_host(entered)
        except ValueError:
            _notify(_text(addon, 30030))
            return False
        name = ""

    use_http = False
    status = providers.probe_server(host, use_http=False)
    if status in ("tls", "unreachable"):
        if not dialog.yesno(ADDON_NAME, _text(addon, 30031).format(host=host)):
            return False
        use_http = True
        status = providers.probe_server(host, use_http=True)
    if status != "ok":
        _notify(_text(addon, 30032 if status == "not_cdntv" else 30033))
        return False

    try:
        previous_host, _ = provider_server(addon)
    except MissingProvider:
        previous_host = ""
    username = addon.getSettingString("username")
    password = addon.getSettingString("password")
    changing_host = host != previous_host
    if changing_host or not username.strip() or not password:
        username = dialog.input(_text(addon, 30001)).strip()
        if not username:
            return False
        password = dialog.input(_text(addon, 30002), type=xbmcgui.INPUT_ALPHANUM,
                                option=xbmcgui.ALPHANUM_HIDE_INPUT)
        if not password:
            return False

    # Settings action buttons use <close>true</close>; all picker dialogs are now closed.
    # Keep the previous account out of background requests while changing servers.
    if changing_host and not addon.setSettingString("password", ""):
        raise SettingsWriteError
    if not (addon.setSettingString("provider_name", name)
            and addon.setSettingString("provider_host", host)
            and addon.setSettingBool("use_http", use_http)
            and addon.setSettingString("username", username)
            and addon.setSettingString("password", password)):
        raise SettingsWriteError
    try:
        os.unlink(os.path.join(profile, "session.json"))
    except FileNotFoundError:
        pass
    # Ask for the sweep now: a slow login must not let the debounced settings refresh start
    # first and then have this request queue a second full sweep behind it.
    request_refresh()
    try:
        make_client(addon).ensure_token()
    except cdntv_api.AuthError as error:
        _catalog_error(error)
        _notify(_text(addon, 30008))
    except cdntv_api.CdntvError as error:
        _catalog_error(error)
        _notify(_text(addon, 30034))
    else:
        _notify(_text(addon, 30035), xbmcgui.NOTIFICATION_INFO)
    return True


def run(argv):
    """Complete each Kodi invocation once, with a directory or a playback result."""
    base_url, handle = argv[0], int(argv[1])
    route = "invalid"
    addon = None
    succeeded = refresh_container = False
    play_item = None
    try:
        params = parse_qs(argv[2].lstrip("?") if len(argv) > 2 else "", keep_blank_values=True)
        action = params.get("action", ["root"])[0]
        routes = ("root", "list", "play", "select_provider", "setup_pvr", "refresh_pvr")
        route = action if action in routes else "invalid"
        addon = xbmcaddon.Addon()
        if route == "play":
            channel_id = _numeric_parameter(params, "id")
            play_item = _play_item(make_client(addon), addon, channel_id)
        elif route == "list":
            category_id = _numeric_parameter(params, "cat")
            entries = _channels(make_client(addon), addon, base_url, category_id)
            xbmcplugin.setContent(handle, "videos")
            succeeded = not entries or xbmcplugin.addDirectoryItems(handle, entries)
        elif route == "root":
            try:
                client = make_client(addon)
            except MissingProvider:
                refresh_container = select_provider(addon)
                succeeded = True
            else:
                entries = _folders(client, addon, base_url)
                host, _ = provider_server(addon)
                name = addon.getSettingString("provider_name") or host
                item = xbmcgui.ListItem(_text(addon, 30025).format(provider=name), offscreen=True)
                item.setProperty("IsPlayable", "false")
                entries.append((_route_url(base_url, action="select_provider"), item, True))
                succeeded = xbmcplugin.addDirectoryItems(handle, entries)
        elif route == "select_provider":
            refresh_container = select_provider(addon)
        elif route == "setup_pvr":
            from resources.lib import pvr_setup
            pvr_setup.setup(addon)
        elif route == "refresh_pvr":
            request_refresh()
            _notify(_text(addon, 30036), xbmcgui.NOTIFICATION_INFO)
        else:
            raise InvalidRoute
    except MissingProvider:
        _notify(_text(addon, 30015))
    except MissingCredentials:
        if addon is not None:
            _notify(_text(addon, 30007))
            addon.openSettings()
            succeeded = True  # Return an empty directory rather than a load error.
    except InvalidRoute:
        if addon is not None:
            _notify(_text(addon, 30012))
    except cdntv_api.AuthError as error:
        xbmc.log(f"CDNTV {route}: {type(error).__name__}", xbmc.LOGERROR)
        if addon is not None:
            title = _text(addon, 30008)
            if route == "play":
                _notify(title)
            if xbmcgui.Dialog().yesno(title, _text(addon, 30009)):
                addon.openSettings()
    except Exception as error:
        # Kodi must finish even on an unexpected error. Do not log exception text or tracebacks.
        xbmc.log(f"CDNTV {route}: {type(error).__name__}", xbmc.LOGERROR)
        if addon is not None:
            if route == "play":
                _notify(_text(addon, 30011))
            else:
                _notify(_text(addon, 30010))
    finally:
        if route == "play":
            if play_item is None:
                xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
            else:
                xbmcplugin.setResolvedUrl(handle, True, play_item)
        elif handle >= 0:  # RunPlugin uses -1: there is no directory handle to close.
            xbmcplugin.endOfDirectory(handle, succeeded=succeeded, cacheToDisc=False)
    if refresh_container and handle >= 0:  # A RunPlugin (-1) has no container of its own.
        xbmc.executebuiltin("Container.Refresh")
