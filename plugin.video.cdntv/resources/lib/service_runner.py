"""Abort-aware scheduler for the Kodi PVR export service."""

import json
import os
import random
import time
from queue import Empty, SimpleQueue

import xbmc
import xbmcaddon

from resources.lib import plugin, pvr_export

START_DELAY = 20
PERIOD = 6 * 60 * 60
MAX_JITTER = 10 * 60
DEBOUNCE = 3
RETRY = 30 * 60
POLL = 1


class RefreshMonitor(xbmc.Monitor):
    def __init__(self):
        self.events = SimpleQueue()
        super().__init__()

    def onSettingsChanged(self):
        self.events.put("settings")

    def onNotification(self, sender, method, data):
        if sender == plugin.ADDON_ID and method == "Other.refresh":
            self.events.put("refresh")

    def pending_events(self):
        events = set()
        while True:
            try:
                events.add(self.events.get_nowait())
            except Empty:
                return events


def _snapshot(addon):
    """Compare only settings that affect refresh; never log this tuple."""
    try:
        host, use_http = plugin.provider_server(addon)
    except plugin.MissingProvider:
        host, use_http = "", False
    return (addon.getSettingBool("pvr_enabled"), host, use_http,
            addon.getSettingString("username"), addon.getSettingString("password"),
            plugin.epg_days(addon))


def _periodic_jitter():
    return random.uniform(0, MAX_JITTER)


def _startup_delay(out_dir, host, now, jitter):
    try:
        with open(os.path.join(out_dir, pvr_export.STATE_NAME), encoding="utf-8") as file:
            state = json.load(file)
        age = now - state["updated"]
        if state["host"] == host and 0 <= age < PERIOD:
            return max(START_DELAY, PERIOD - age + jitter())
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass
    return START_DELAY


def _refresh(addon, monitor):
    if not addon.getSettingBool("pvr_enabled"):
        return float("inf")
    try:
        host, _ = plugin.provider_server(addon)
        client = plugin.make_client(addon)
        out_dir = os.path.join(plugin.profile_dir(addon), "pvr")
        stats = pvr_export.refresh(client, out_dir, host, days=plugin.epg_days(addon),
                                   should_abort=monitor.abortRequested,
                                   sleep=lambda seconds: monitor.waitForAbort(seconds))
        if stats.get("aborted"):
            return RETRY
        counts = " ".join(f"{key}={int(stats.get(key, 0))}" for key in
                          ("channels", "with_guide", "programmes", "requests", "failed"))
        xbmc.log(f"CDNTV PVR refresh: {counts}", xbmc.LOGINFO)
    except (plugin.MissingProvider, plugin.MissingCredentials):
        return float("inf")
    except Exception as error:
        xbmc.log(f"CDNTV PVR refresh: {type(error).__name__}", xbmc.LOGERROR)
        return RETRY
    return None


def run(monitor=None, monotonic=time.monotonic, clock=time.time, jitter=_periodic_jitter):
    monitor = monitor if monitor is not None else RefreshMonitor()
    addon = xbmcaddon.Addon()
    snapshot = _snapshot(addon)
    out_dir = os.path.join(plugin.profile_dir(addon), "pvr")
    deadline = monotonic() + _startup_delay(out_dir, snapshot[1], clock(), jitter)
    settings_deadline = None
    while not monitor.abortRequested():
        now = monotonic()
        events = monitor.pending_events()
        if "settings" in events:
            current = _snapshot(xbmcaddon.Addon())
            if current != snapshot or settings_deadline is not None:
                snapshot = current
                settings_deadline = now + DEBOUNCE
        if "refresh" in events:
            deadline = now
        if settings_deadline is not None:
            if now >= settings_deadline:
                deadline = now
                settings_deadline = None
            else:
                if monitor.waitForAbort(min(POLL, settings_deadline - now)):
                    break
                continue
        if now >= deadline:
            addon = xbmcaddon.Addon()
            snapshot = _snapshot(addon)
            delay = _refresh(addon, monitor)
            deadline = monotonic() + (PERIOD + jitter() if delay is None else delay)
        if monitor.waitForAbort(min(POLL, max(0, deadline - monotonic()))):
            break
