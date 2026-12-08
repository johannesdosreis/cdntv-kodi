#!/usr/bin/env bash
set +x
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
CDNTV_BOX=${CDNTV_BOX:-root@192.168.18.150}
preseed=0 force=0 restart_kodi=0
provider_host=play.seanetcarazinho.com.br
provider_name='SEANET TELECOM CARAZINHO'
while (($#)); do
  case $1 in
    --host) [[ $# -ge 2 && -n $2 ]] || exit 2; CDNTV_BOX=$2; shift ;;
    --provider-host) [[ $# -ge 2 && -n $2 && $2 != -* ]] || exit 2; provider_host=$2; shift ;;
    --provider-name) [[ $# -ge 2 && -n $2 && $2 != -* ]] || exit 2; provider_name=$2; shift ;;
    --preseed) preseed=1 ;;
    --force-preseed) preseed=1; force=1 ;;
    --restart-kodi) restart_kodi=1 ;;
    *) echo 'Usage: deploy_coreelec.sh [--host HOST] [--preseed | --force-preseed] [--provider-host HOST] [--provider-name NAME] [--restart-kodi]' >&2; exit 2 ;;
  esac
  shift
done
export CDNTV_BOX
remote() { ssh -T -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=8 -o ServerAliveCountMax=1 -- "$CDNTV_BOX" "$1"; }
rpc() { bash scripts/kodi_rpc.sh "$1"; }
details() {
  rpc '{"jsonrpc":"2.0","method":"Addons.GetAddonDetails","params":{"addonid":"plugin.video.cdntv","properties":["enabled","version"]},"id":1}' |
    python3 -c 'import json,sys; d=json.load(sys.stdin); a=d.get("result",{}).get("addon"); print(a["version"],str(a["enabled"]).lower()) if a and isinstance(a.get("enabled"),bool) else (print("missing false") if d.get("error",{}).get("code")==-32602 else sys.exit(1))'
}
enable() {
  rpc '{"jsonrpc":"2.0","method":"Addons.SetAddonEnabled","params":{"addonid":"plugin.video.cdntv","enabled":true},"id":2}' |
    python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("result") == "OK" else "Kodi rejected enable")'
}
require_idle() {
  if ! rpc '{"jsonrpc":"2.0","method":"Player.GetActivePlayers","id":3}' |
    python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if "error" not in d and d.get("result")==[] else 1)'; then
    echo 'Kodi is busy or idle state could not be verified; operation skipped.' >&2
    return 1
  fi
}
wait_rpc() {
  local deadline=$((SECONDS + 120)) remaining attempt
  while (( (remaining = deadline - SECONDS) > 0 )); do
    attempt=$((remaining < 8 ? remaining : 8))
    if KODI_RPC_TIMEOUT=$attempt rpc '{"jsonrpc":"2.0","method":"JSONRPC.Version","id":4}' 2>/dev/null |
      python3 -c 'import json,sys; d=json.load(sys.stdin); v=d.get("result", {}).get("version"); sys.exit(0 if "error" not in d and isinstance(v,dict) and isinstance(v.get("major"),int) else 1)' 2>/dev/null; then
      echo 'Kodi JSON-RPC is ready.'
      return 0
    fi
    if ((SECONDS < deadline)); then sleep 1; fi
  done
  echo 'Kodi JSON-RPC did not become ready after restart.' >&2
  return 1
}

emit_payload() {
  # Send the entire archive as a shell function definition before running any swap code.
  python3 - "$zip" <<'PY'
import base64, hashlib, sys, textwrap
from pathlib import Path
payload = Path(sys.argv[1]).read_bytes()
print('''cdntv_unpack() {
    python3 -c '
import base64, hashlib, io, sys, zipfile
from pathlib import Path, PurePosixPath
try:
    data = base64.b64decode(b"".join(sys.stdin.buffer.read().split()), validate=True)
    if hashlib.sha256(data).hexdigest() != sys.argv[2]:
        raise ValueError()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            member = PurePosixPath(name)
            if (len(member.parts) < 2 or member.parts[0] != "plugin.video.cdntv"
                    or ".." in member.parts or member.as_posix() != name):
                raise ValueError()
        archive.extractall(Path(sys.argv[1]))
except Exception:
    sys.exit("Could not validate and unpack staged archive")
' "$1" "''' + hashlib.sha256(payload).hexdigest() + "\" <<'CDNTV_ARCHIVE'")
print('\n'.join(textwrap.wrap(base64.b64encode(payload).decode('ascii'), 76)))
print('CDNTV_ARCHIVE\n}')
PY
}
remote_swap() {
  {
    bash scripts/kodi_rpc.sh --remote-helper || return 1
    if [[ $1 == deploy ]]; then emit_payload || return 1; fi
    cat scripts/remote_swap.sh
  } | remote "sh -s -- $1 $version"
}

require_idle
echo 'Active players: 0'
zip=$(bash scripts/build_zip.sh)
version=${zip#dist/plugin.video.cdntv-}; version=${version%.zip}
[[ $version =~ ^[0-9]+(\.[0-9]+)+$ ]] || exit 1
before=$(details)
if remote_swap deploy; then
  :
else
  rc=$?
  if ((rc == 255)); then
    echo 'SSH outcome unknown; checking the on-box journal without uploading or removing files locally.' >&2
    remote_swap reconcile || { echo 'Reconcile did not finish; rerun this deployment when Kodi is idle.' >&2; exit 1; }
    [[ $(details) == "$version true" ]] || { echo 'Requested enabled version not confirmed; rerun when Kodi is idle.' >&2; exit 1; }
  else
    exit "$rc"
  fi
fi

settings=/storage/.kodi/userdata/addon_data/plugin.video.cdntv/settings.xml
if ((preseed)); then
  existing=$(remote "if [ -e '$settings' ] || [ -L '$settings' ]; then echo present; else echo absent; fi")
  [[ $existing == present || $existing == absent ]] || exit 1
  if ((force)) || [[ $existing == absent ]]; then
    require_idle
    python3 -B scripts/pvr_instance.py --preseed "$provider_host" "$provider_name" | remote "python3 -c '
import os, sys, tempfile, xml.etree.ElementTree as ET
from pathlib import Path
p = Path(\"$settings\")
try:
    data = sys.stdin.buffer.read()
    root = ET.fromstring(data)
    expected = {\"username\", \"password\", \"provider_host\", \"provider_name\", \"use_http\", \"pvr_enabled\", \"epg_days\", \"use_isa\", \"show_guide\"}
    if root.tag != \"settings\" or root.get(\"version\") != \"2\" or len(root) != len(expected) or set(s.get(\"id\") for s in root if s.tag == \"setting\" and s.text) != expected:
        raise ValueError()
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=\".settings.\", dir=p.parent)
    try:
        with os.fdopen(fd, \"wb\") as f:
            f.write(data)
        if $force:
            os.replace(tmp, p)
        else:
            try:
                os.link(tmp, p)
            except FileExistsError:
                sys.exit(\"Settings appeared concurrently; left unchanged\")
    finally:
        Path(tmp).unlink(missing_ok=True)
    if p.read_bytes() != data or (p.stat().st_mode & 0o777) != 0o600:
        raise ValueError()
except Exception:
    sys.exit(\"Could not install private Kodi settings\")
'"
    echo 'Private settings preseeded.'
  else
    echo 'Existing settings preserved.'
  fi
fi
current=$(details)
# Updates of an enabled add-on use read-only JSON-RPC, including verification and rollback.
if [[ $current == "$version false" && $before == *' false' ]]; then
  require_idle
  enable
  current=$(details)
fi
[[ $current == "$version true" ]] || { echo 'Enabled/version readback failed.' >&2; exit 1; }
# An explicitly requested restart is separate from the committed file update.
if ((restart_kodi)); then
  require_idle
  echo 'Kodi is idle; requesting one Kodi service restart.'
  remote 'systemctl restart kodi'
  wait_rpc
  [[ $(details) == "$version true" ]] || { echo 'Post-restart enabled/version readback failed.' >&2; exit 1; }
fi
printf '{"enabled":true,"version":"%s"}\n' "$version"
