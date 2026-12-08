import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ADDON = 'plugin.video.cdntv'


class RemoteSwapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.addons = self.root / 'addons'
        self.addons.mkdir()
        self.live = self.addons / ADDON
        self.state_dir = self.root / 'cdntv-deploy'
        self.stage = self.state_dir / 'stage' / ADDON
        self.previous = self.state_dir / 'previous'
        self.backup = self.state_dir / 'backup'
        self.state = self.state_dir / 'state'
        self.tree(self.live, '1.0.1')
        self.tree(self.root / 'payload' / ADDON, '1.0.2')
        self.tree(self.root / 'seen', '1.0.1')
        self.tree(self.backup, '1.0.0')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, CDNTV_ADDONS_ROOT=str(self.addons),
                        FIXTURE=str(self.root), REAL_MV=shutil.which('mv') or '/bin/mv',
                        REAL_PYTHON=shutil.which('python3') or '/usr/bin/python3',
                        PATH=str(self.bin) + os.pathsep + os.environ['PATH'])
        self.executable('kodi-send', '''
live="$FIXTURE/addons/plugin.video.cdntv/addon.xml"
if [ "${FAULT:-}" = stalled ] && grep -q 'version="1.0.2"' "$live"; then
    touch "$FIXTURE/stalled"
else
    rm -f "$FIXTURE/stalled"
    cp "$live" "$FIXTURE/seen/addon.xml"
fi
''')
        self.executable('python3', '''
if [ -f "$FIXTURE/stalled" ] && [ "$2" = 'import time; print(time.monotonic_ns() // 1000000)' ]; then
    if [ ! -e "$FIXTURE/tick1" ]; then
        touch "$FIXTURE/tick1"; echo 100000
    elif [ ! -e "$FIXTURE/tick2" ]; then
        touch "$FIXTURE/tick2"; echo 129700
    else
        echo 130000
    fi
    exit 0
fi
exec "$REAL_PYTHON" "$@"
''')
        self.executable('mv', '''
case "$1:$2" in
  */stage/plugin.video.cdntv:*/addons/plugin.video.cdntv)
    [ -f "$FIXTURE/cdntv-deploy/previous/addon.xml" ] || exit 2
    if [ "${FAULT:-}" = fail ]; then exit 1; fi
    if [ "${FAULT:-}" = interrupt ]; then kill -KILL "$PPID"; exit 1; fi
    if [ "${FAULT:-}" = after ]; then
        "$REAL_MV" "$@" || exit
        kill -KILL "$PPID"
        exit 1
    fi
    ;;
esac
exec "$REAL_MV" "$@"
''')

    def executable(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body)
        path.chmod(0o700)

    @staticmethod
    def tree(path, version):
        path.mkdir(parents=True, exist_ok=True)
        (path / 'addon.xml').write_text(f'<addon id="{ADDON}" version="{version}"/>\n')

    def assert_version(self, path, version):
        self.assertIn(f'version="{version}"', (path / 'addon.xml').read_text())

    def swap(self, fault='', operation='deploy'):
        script = ROOT / 'scripts' / 'remote_swap.sh'
        self.assertTrue(script.is_file(), 'missing on-box swap and recovery script')
        prelude = '''
cdntv_unpack() { cp -R "$FIXTURE/payload/." "$1"; }
cdntv_rpc() {
    case "$2" in
        *Player.GetActivePlayers*)
            if [ "$FAULT" = busy ]; then printf '%s\\n' '{"result":[{"playerid":1}]}';
            else printf '%s\\n' '{"result":[]}'; fi ;;
        *Addons.GetAddonDetails*)
            if [ -f "$FIXTURE/stalled" ]; then
                printf '%s\\n' "$1" >> "$FIXTURE/stalled-budgets"
                sleep "$1"
                return 1
            fi
            python3 -c 'import json,sys,xml.etree.ElementTree as E; print(json.dumps({"result":{"addon":{"version":E.parse(sys.argv[1]).getroot().get("version"),"enabled":True}}}))' "$FIXTURE/seen/addon.xml" ;;
        *) return 1 ;;
    esac
}
'''
        return subprocess.run(['sh', '-s', '--', operation, '1.0.2'],
                              input=prelude + script.read_text(), text=True,
                              env=dict(self.env, FAULT=fault), capture_output=True, timeout=10)

    def test_failed_second_move_restores_installed_tree(self):
        result = self.swap('fail')
        self.assertNotEqual(0, result.returncode)
        self.assert_version(self.live, '1.0.1')
        self.assert_version(self.backup, '1.0.0')
        self.assertFalse(self.state.exists())

    def test_interrupted_after_backup_move_reconciles_before_retry(self):
        result = self.swap('interrupt')
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.live.exists())
        self.assertTrue(self.state.is_file())
        self.assert_version(self.previous, '1.0.1')
        self.assert_version(self.stage, '1.0.2')
        self.assert_version(self.backup, '1.0.0')
        restored = self.swap(operation='reconcile')
        self.assertEqual(0, restored.returncode, restored.stderr)
        self.assert_version(self.live, '1.0.1')
        result = self.swap()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assert_version(self.live, '1.0.2')
        self.assert_version(self.backup, '1.0.1')

    def test_interrupted_after_new_tree_move_commits_on_rerun(self):
        result = self.swap('after')
        self.assertNotEqual(0, result.returncode)
        self.assert_version(self.live, '1.0.2')
        self.assert_version(self.previous, '1.0.1')
        self.assert_version(self.backup, '1.0.0')
        inode = self.live.stat().st_ino
        result = self.swap()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('already installed', result.stdout)
        self.assertEqual(inode, self.live.stat().st_ino)
        self.assert_version(self.backup, '1.0.1')
        self.assertFalse(self.state.exists())

    def test_busy_player_blocks_swap_before_any_deploy_changes(self):
        result = self.swap('busy')
        self.assertNotEqual(0, result.returncode)
        self.assertIn('Kodi is busy', result.stderr)
        self.assert_version(self.live, '1.0.1')
        self.assert_version(self.backup, '1.0.0')
        self.assertFalse(self.state.exists())
        self.assertFalse(self.stage.exists())

    def test_discovery_rpc_uses_only_remaining_budget_and_rolls_back(self):
        result = self.swap('stalled')
        self.assertNotEqual(0, result.returncode)
        self.assertIn('did not discover', result.stderr)
        self.assertEqual(['0.300'], (self.root / 'stalled-budgets').read_text().splitlines())
        self.assert_version(self.live, '1.0.1')
        self.assert_version(self.backup, '1.0.0')
        self.assertFalse(self.state.exists())

    def test_rpc_deadline_stops_stalled_ssh(self):
        self.executable('ssh', 'exec sleep 30\n')
        result = subprocess.run(['bash', str(ROOT / 'scripts/kodi_rpc.sh'), '{}'],
                                text=True, capture_output=True, timeout=4,
                                env=dict(self.env, KODI_RPC_TIMEOUT='1'))
        self.assertNotEqual(0, result.returncode)
