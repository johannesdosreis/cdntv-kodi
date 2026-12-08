"""Configure only the CDNTV instance of IPTV Simple."""

import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib import cdntv_api, plugin, pvr_export

IPTV_SIMPLE = "pvr.iptvsimple"
INSTANCE_DIR = "special://profile/addon_data/pvr.iptvsimple/"


class PvrSetupError(Exception):
    pass


def _jsonrpc(method, params):
    response = json.loads(xbmc.executeJSONRPC(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
    })))
    if not isinstance(response, dict) or "error" in response or "result" not in response:
        raise PvrSetupError
    return response["result"]


def _rpc(method, **params):
    return _jsonrpc(method, {"addonid": IPTV_SIMPLE, **params})


def _playing():
    players = _jsonrpc("Player.GetActivePlayers", {})
    if not isinstance(players, list):
        raise PvrSetupError
    return bool(players)


def _other_enabled_instances():
    """Whether another IPTV Simple instance would start together with the client."""
    try:
        paths = list(Path(xbmcvfs.translatePath(INSTANCE_DIR)).glob("instance-settings-*.xml"))
    except OSError:
        return False
    for path in paths:
        try:
            # Local Kodi files are small UTF-8 settings without a DTD.
            with path.open(encoding="utf-8-sig") as source:
                text = source.read(256 * 1024 + 1)
            if len(text) > 256 * 1024 or "<!DOCTYPE" in text:
                continue
            root = ET.fromstring(text)
        except (OSError, ValueError, ET.ParseError):
            continue
        if (root.findtext("setting[@id='kodi_addon_instance_name']") != pvr_export.INSTANCE_NAME
                and (root.findtext("setting[@id='kodi_addon_instance_enabled']") or "")
                .strip().lower() == "true"):
            return True
    return False


def _enabled():
    enabled = _rpc("Addons.GetAddonDetails", properties=["enabled"])["addon"]["enabled"]
    if not isinstance(enabled, bool):
        raise PvrSetupError
    return enabled


def _set_enabled(enabled):
    if _rpc("Addons.SetAddonEnabled", enabled=enabled) != "OK" or _enabled() != enabled:
        raise PvrSetupError


def _prepare_exports(addon, out_dir):
    if all(os.path.isfile(os.path.join(out_dir, name))
           for name in (pvr_export.M3U_NAME, pvr_export.XMLTV_NAME)):
        return True
    host, _ = plugin.provider_server(addon)
    client = plugin.make_client(addon)
    monitor = xbmc.Monitor()
    progress = xbmcgui.DialogProgress()
    progress.create(plugin.ADDON_NAME, plugin._text(addon, 30039))
    try:
        progress.update(-1)

        def aborted():
            return monitor.abortRequested() or progress.iscanceled()

        if aborted():
            return False
        stats = pvr_export.refresh(client, out_dir, host, days=plugin.epg_days(addon),
                                   should_abort=aborted, sleep=monitor.waitForAbort)
        return not stats.get("aborted") and not aborted()
    finally:
        progress.close()


def _configure_instance(addon):
    special_path = addon.getAddonInfo("profile").rstrip("/") + "/pvr/"
    if not _prepare_exports(addon, xbmcvfs.translatePath(special_path)):
        return False

    settings_dir = Path(xbmcvfs.translatePath(INSTANCE_DIR))
    settings_dir.mkdir(parents=True, exist_ok=True)
    was_enabled = _enabled()
    if was_enabled:
        _set_enabled(False)
    try:
        instance_id, exists = pvr_export.find_instance(str(settings_dir))
        target = settings_dir / f"instance-settings-{instance_id}.xml"
        if not exists and target.exists():
            raise PvrSetupError
        xml = pvr_export.instance_settings_xml(special_path + pvr_export.M3U_NAME,
                                               special_path + pvr_export.XMLTV_NAME)
        pvr_export.write_atomic(str(target), xml, mode=0o644)
        if target.read_text(encoding="utf-8") != xml:
            raise PvrSetupError
    except Exception:
        if was_enabled:
            try:
                _set_enabled(True)
            except Exception as restore_error:
                xbmc.log(f"CDNTV PVR restore: {type(restore_error).__name__}", xbmc.LOGERROR)
        raise
    _set_enabled(True)
    return True


def setup(addon):
    if not xbmc.getCondVisibility(f"System.HasAddon({IPTV_SIMPLE})"):
        xbmc.executebuiltin(f"InstallAddon({IPTV_SIMPLE})")
        plugin._notify(plugin._text(addon, 30037), xbmcgui.NOTIFICATION_INFO)
        return
    try:
        if _playing():
            # Disabling IPTV Simple would stop a TV channel playing behind the settings.
            plugin._notify(plugin._text(addon, 30043))
            return
        question = plugin._text(addon, 30038)
        if not _enabled() and _other_enabled_instances():
            question += "\n" + plugin._text(addon, 30044)
    except Exception as error:
        xbmc.log(f"CDNTV PVR setup: {type(error).__name__}", xbmc.LOGERROR)
        plugin._notify(plugin._text(addon, 30041))
        return
    if not xbmcgui.Dialog().yesno(plugin.ADDON_NAME, question):
        return
    try:
        configured = _configure_instance(addon)
    except (plugin.MissingProvider, plugin.MissingCredentials):
        plugin._notify(plugin._text(addon, 30042))
    except cdntv_api.AuthError as error:
        xbmc.log(f"CDNTV PVR setup: {type(error).__name__}", xbmc.LOGERROR)
        plugin._notify(plugin._text(addon, 30008))
    except Exception as error:
        xbmc.log(f"CDNTV PVR setup: {type(error).__name__}", xbmc.LOGERROR)
        plugin._notify(plugin._text(addon, 30041))
    else:
        if configured:
            plugin._notify(plugin._text(addon, 30040), xbmcgui.NOTIFICATION_INFO)
