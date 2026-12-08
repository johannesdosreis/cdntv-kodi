#!/usr/bin/env bash
# Manage the CDNTV instance through the CoreELEC master profile.
set +x
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
box=${CDNTV_BOX:-root@192.168.18.150}
action=${1:-}
(($#)) && shift
host=play.seanetcarazinho.com.br
days=3
keep=0
http=()
fail() { printf '%s\n' "$*" >&2; exit 4; }
case $action in status|seed|install-instance|enable|rollback) ;; *)
  fail 'Uso: pvr_coreelec.sh {status|seed|install-instance|enable|rollback}';;
esac
while (($#)); do
  case "$action:$1" in
    seed:--host) [[ $# -ge 2 && -n $2 && $2 != -* ]] || fail 'Informe o servidor CDNTV.'; host=$2; shift ;;
    seed:--days) [[ $# -ge 2 && $2 =~ ^[1-7]$ ]] || fail 'Informe de 1 a 7 dias.'; days=$2; shift ;;
    seed:--http) http=(--http) ;;
    install-instance:--keep-old|enable:--keep-old) keep=1 ;;
    *) fail 'Opção inválida para esta operação.' ;;
  esac
  shift
done
remote() {
  ssh -T -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=8 -o ServerAliveCountMax=1 -- "$box" 'sh -s'
}
payload=()
case $action in
  seed|install-instance)
    umask 077
    tmp=$(mktemp -d) || fail 'Não foi possível preparar os arquivos locais.'
    trap 'rm -f -- "$tmp/cdntv.m3u" "$tmp/cdntv.xml" "$tmp/guide-cache.json" "$tmp/state.json" "$tmp/instance.xml"; rmdir -- "$tmp"' EXIT
    ;;
esac
case $action in
  seed)
    # Do not relay generator diagnostics, which may include provider response data.
    python3 -B scripts/generate_pvr.py --host "$host" --out "$tmp" --days "$days" "${http[@]}" >/dev/null 2>&1 ||
      fail 'Falha ao gerar lista e guia CDNTV.'
    payload=("$tmp/cdntv.m3u" "$tmp/cdntv.xml")
    ;;
  install-instance)
    pvr=/storage/.kodi/userdata/addon_data/plugin.video.cdntv/pvr
    python3 -B scripts/pvr_instance.py "$pvr/cdntv.m3u" "$pvr/cdntv.xml" > "$tmp/instance.xml" ||
      fail 'Falha ao gerar a configuração IPTV Simple.'
    payload=("$tmp/instance.xml")
    ;;
esac
# SSH stdin contains a complete shell function and payload, never credentials in argv.
if python3 -B scripts/pvr_instance.py --pack "$action" "$keep" "${payload[@]}" | remote; then
  exit 0
else
  rc=$?
  [[ $rc != 3 ]] || { printf '%s\n' 'Kodi em reprodução; operação interrompida.' >&2; exit 3; }
  fail 'Operação PVR não confirmada.'
fi
