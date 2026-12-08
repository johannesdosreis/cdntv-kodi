import contextlib
import datetime
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET


SPEC = importlib.util.spec_from_file_location('pvr_instance', Path(__file__).resolve().parents[1] / 'scripts/pvr_instance.py')
assert SPEC is not None and SPEC.loader is not None
pvr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pvr)


def xml(**values):
    root = ET.Element('settings', version='2')
    for key, value in values.items():
        ET.SubElement(root, 'setting', id=key).text = value
    return ET.tostring(root)


class DeployTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enabled = False
        self.players = []
        self.box = pvr.Box(self.root, self.rpc)
        self.box.directory.mkdir(parents=True)
        self.box.seed.mkdir(parents=True)
        self.box.work.mkdir(mode=0o700)
        for filename in pvr.FILES:
            (self.box.seed / filename).write_text('placeholder')
        self.old = self.box.directory / pvr.OLD
        self.legacy = xml(kodi_addon_instance_name=pvr.OLD_NAME, m3uPathType='1',
                          m3uUrl='https://private.invalid/?secret=hidden')
        self.old.write_bytes(self.legacy)
        self.document = xml(kodi_addon_instance_name='CDNTV', kodi_addon_instance_enabled='true',
                            m3uPathType='0', epgPathType='0',
                            m3uPath=str(self.box.seed / pvr.FILES[0]),
                            epgPath=str(self.box.seed / pvr.FILES[1]),
                            m3uRefreshMode='1', m3uRefreshIntervalMins='60', m3uCache='false',
                            epgCache='false', catchupEnabled='false', timeshiftEnabled='false',
                            useInputstreamAdaptiveforHls='false', numberByOrder='false')

    def rpc(self, method, params=None, **kwargs):
        if method == 'Player.GetActivePlayers':
            return self.players
        if method == 'Addons.GetAddonDetails':
            return {'addon': {'enabled': self.enabled, 'version': '21.11.0.1'}}
        if method == 'Addons.SetAddonEnabled':
            self.enabled = params['enabled']
            return 'OK'
        if method == 'PVR.GetClients':
            return {'clients': [dict(addonid=pvr.IPTV, instanceid=2, clientid=3, supportsepg=True)]}
        if method == 'PVR.GetChannels':
            return {'channels': [dict(clientid=3)]}
        self.fail(method)

    def test_preseed_xml_and_private_input(self):
        credentials = self.root / '.config/cdntv-kodi/credentials.env'
        credentials.parent.mkdir(parents=True)
        credentials.write_text('CDNTV_USER=fake-user\nCDNTV_PASS=<&fake-secret\n')
        credentials.chmod(0o600)
        providers = types.ModuleType('resources.lib.providers')
        providers.normalize_host = str.lower
        captured = io.StringIO()
        with patch.dict(sys.modules, {'resources.lib.providers': providers}), contextlib.redirect_stdout(captured):
            values = pvr.settings(pvr.preseed('TV.EXAMPLE', 'TV & Guia', self.root))
            credentials.chmod(0o644)
            with self.assertRaises(ValueError):
                pvr.preseed('TV.EXAMPLE', 'TV & Guia', self.root)
        self.assertEqual(captured.getvalue(), '')
        self.assertEqual(values, dict(username='fake-user', password='<&fake-secret',
                                      provider_host='tv.example', provider_name='TV & Guia',
                                      use_http='false', pvr_enabled='true', epg_days='3',
                                      use_isa='true', show_guide='false'))

    def test_cli_template_matches_box_validation(self):
        script = Path(__file__).resolve().parents[1] / 'scripts' / 'pvr_instance.py'
        data = subprocess.check_output([sys.executable, '-B', str(script),
                                        *(str(self.box.seed / filename) for filename in pvr.FILES)])
        self.box.validate_instance(pvr.settings(data))

    def test_ids_and_timestamp(self):
        found = pvr.inventory(self.box.directory)
        self.assertEqual(pvr.choose_instance(found), (2, False))
        found[7] = (None, {})
        self.assertEqual(pvr.choose_instance(found), (8, False))
        found[4] = (None, {'kodi_addon_instance_name': 'CDNTV'})
        self.assertEqual(pvr.choose_instance(found), (4, True))
        self.assertEqual(pvr.backup_stamp(datetime.datetime(2026, 12, 8, 19, tzinfo=
                         datetime.timezone(datetime.timedelta(hours=-3)))), '20261208T220000.000000Z')

    def test_install_enable_and_rollback_reruns(self):
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            self.box.status()
            self.box.install(self.document, False)
            self.box.install(self.document, False)
            self.box.enable(False)
            self.box.install(self.document, False)
        self.assertNotIn('private.invalid', captured.getvalue())
        self.assertNotIn('hidden', captured.getvalue())
        self.assertFalse(self.old.exists())
        self.assertTrue(self.enabled)
        backup, = self.box.backups.glob('*/' + pvr.OLD)
        self.assertEqual(backup.read_bytes(), self.legacy)
        self.assertEqual(pvr.mode(backup), 0o600)
        self.assertEqual(pvr.mode(backup.parent), 0o700)
        with contextlib.redirect_stdout(captured):
            self.box.rollback()
            self.box.rollback()
        self.assertFalse(self.enabled)
        self.assertEqual(self.old.read_bytes(), self.legacy)
        self.assertEqual(pvr.mode(self.old), 0o644)
        self.assertEqual(pvr.mode(backup), 0o600)
        self.assertEqual(list(pvr.inventory(self.box.directory)), [1])

    def test_fail_closed_for_busy_unknown_or_enabled(self):
        for players, error in [([{'playerid': 1}], pvr.Busy), ({}, pvr.Precondition)]:
            self.players = players
            with self.assertRaises(error):
                self.box.install(self.document, False)
        self.players = []
        self.enabled = True
        with self.assertRaises(pvr.Precondition):
            self.box.install(self.document, False)
        self.assertFalse(self.box.backups.exists())
        self.assertEqual(self.old.read_bytes(), self.legacy)
        self.assertEqual(list(pvr.inventory(self.box.directory)), [1])

    def test_keep_old_does_not_back_up_or_delete(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.box.install(self.document, True)
        with self.assertRaises(pvr.Precondition):
            self.box.enable(False)
        self.assertFalse(self.box.backups.exists())
        self.assertEqual(self.old.read_bytes(), self.legacy)
        self.assertEqual(list(pvr.inventory(self.box.directory)), [1, 2])
