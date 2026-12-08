#!/usr/bin/env bash
set +x
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
python3 - <<'PY'
import json
import re
import subprocess
import sys
from urllib.parse import parse_qsl, quote, urlsplit

def rpc(method, **params):
    body = json.dumps({'jsonrpc': '2.0', 'method': method, 'id': 1, 'params': params})
    return json.loads(subprocess.check_output(['bash', 'scripts/kodi_rpc.sh', body]))

def directory(uri):
    response = rpc('Files.GetDirectory', directory=uri, media='video')
    if 'error' in response:
        sys.exit('Kodi Files.GetDirectory failed (RPC code %d)' % response['error']['code'])
    return response['result'].get('files', [])

def report(title, entries):
    print(f'{title}: {len(entries)}', flush=True)
    for entry in entries[:5]:
        print('  ' + ''.join(c for c in entry['label'] if c.isprintable()), flush=True)

def parsed_plugin_uri(uri):
    parts = urlsplit(uri)
    if (parts.scheme, parts.netloc, parts.path, parts.fragment) != ('plugin', 'plugin.video.cdntv', '/', ''):
        sys.exit('Unexpected returned plugin URI')
    return parse_qsl(parts.query, keep_blank_values=True)

try:
    root = directory('plugin://plugin.video.cdntv/')
    report('Root items', root)
    folders = [item for item in root if item.get('filetype') == 'directory']
    if not folders or folders[0]['label'] != 'Todos os canais':
        sys.exit('First Kodi folder is not Todos os canais')
    if not any(item['label'] and item['label'] != 'Todos os canais' for item in folders[1:]):
        sys.exit('Missing category folders')
    all_channels = folders[0]['file']
    if sorted(parsed_plugin_uri(all_channels)) != [('action', 'list'), ('cat', '0')]:
        sys.exit('Unexpected Todos os canais route')
    channels = directory(all_channels)
    report('Channel items', channels)
    playable = [item for item in channels if item.get('filetype') == 'file']
    if not playable:
        sys.exit('No playable channels')
    masked = []
    for key, value in parsed_plugin_uri(playable[0]['file']):
        if (key == 'action' and value == 'play') or (key in {'cat', 'id'} and re.fullmatch(r'[0-9]+', value)):
            masked.append(f'{key}={quote(value)}')
        else:
            masked.append(f'{quote(key, safe="")}=%3Credacted%3E')
    print('Playable URI: plugin://plugin.video.cdntv/?' + '&'.join(masked))
    print('PVR:')
    details = rpc('Addons.GetAddonDetails', addonid='pvr.iptvsimple', properties=['enabled'])
    enabled = details['result']['addon']['enabled']
    print('  IPTV Simple enabled: {}'.format(enabled))
    if enabled:
        clients = rpc('PVR.GetClients')['result']['clients']
        iptv = [client for client in clients if client.get('addonid') == 'pvr.iptvsimple']
        print('  IPTV Simple clients: {}; instances: {}'.format(len(iptv),
              [client['instanceid'] for client in iptv if type(client.get('instanceid')) is int]))
        channels = rpc('PVR.GetChannels', channelgroupid='alltv', properties=['clientid'])['result']['channels']
        print('  TV channels: {}'.format(len(channels)))
        client_ids = {client['clientid'] for client in iptv}
        channel = next((channel for channel in channels if channel.get('clientid') in client_ids), None)
        if channel is not None:
            channel_id = channel['channelid']
            if type(channel_id) is not int:
                raise ValueError()
            result = rpc('PVR.GetBroadcasts', channelid=channel_id)['result']
            broadcasts = result.get('broadcasts', [])
            print('  Broadcasts for channel {}: {}'.format(channel_id, len(broadcasts)))
        else:
            sys.exit('No IPTV Simple TV channel available for a guide check')
except (KeyError, ValueError, TypeError, subprocess.CalledProcessError):
    sys.exit('Could not verify Kodi channel listing')
PY
