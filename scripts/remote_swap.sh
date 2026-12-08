#!/bin/sh
# Run over SSH with cdntv_rpc and (for deploy) cdntv_unpack defined by the driver.
set -eu
umask 077
id=plugin.video.cdntv
addons=${CDNTV_ADDONS_ROOT:-/storage/.kodi/addons}
work=${addons%/*}/cdntv-deploy
dst=$addons/$id
state=$work/state
stage=$work/stage
previous=$work/previous
backup=$work/backup
failed=$work/failed
operation=$1
version=$2

die() { printf '%s\n' "$*" >&2; exit 1; }
valid_version() { printf '%s\n' "$1" | grep -Eq '^[0-9]+(\.[0-9]+)+$'; }
manifest() {
    python3 - "$1/addon.xml" "$id" <<'PY'
import re, sys, xml.etree.ElementTree as ET
try:
    # Only inspect the locally built add-on and its on-box copies, not network XML.
    root = ET.parse(sys.argv[1]).getroot()
    version = root.get('version', '')
    if root.tag == 'addon' and root.get('id') == sys.argv[2] and re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', version):
        print(version)
        sys.exit(0)
except (OSError, ET.ParseError):
    pass
sys.exit(1)
PY
}

idle() {
    cdntv_rpc 8 '{"jsonrpc":"2.0","method":"Player.GetActivePlayers","id":3}' |
        python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if "error" not in d and d.get("result")==[] else 1)'
}

details() {
    cdntv_rpc "$1" '{"jsonrpc":"2.0","method":"Addons.GetAddonDetails","params":{"addonid":"plugin.video.cdntv","properties":["enabled","version"]},"id":1}' |
        python3 -c 'import json,sys; d=json.load(sys.stdin); a=d.get("result",{}).get("addon"); e=d.get("error",{}); print(a["version"],str(a["enabled"]).lower()) if a and isinstance(a.get("enabled"),bool) else (print("missing false") if e.get("code")==-32602 else sys.exit(1))'
}

kodi_matches() {
    current=$(details "$1" 2>/dev/null) || return 1
    case "$3:$current" in
        "enabled:$2 true"|"discovered:$2 true"|"discovered:$2 false") return 0 ;;
    esac
    return 1
}

monotonic_ms() { python3 -c 'import time; print(time.monotonic_ns() // 1000000)'; }
seconds() { printf '%d.%03d' "$(($1 / 1000))" "$(($1 % 1000))"; }
scan_and_verify() {
    kodi-send --host=127.0.0.1 --port=9777 --action=UpdateLocalAddons >/dev/null || return 1
    now=$(monotonic_ms) || return 1
    deadline=$((now + 30000))
    while :; do
        now=$(monotonic_ms) || return 1
        remaining=$((deadline - now))
        [ "$remaining" -gt 0 ] || break
        [ "$remaining" -le 5000 ] || remaining=5000
        if kodi_matches "$(seconds "$remaining")" "$1" "$2"; then return 0; fi
        now=$(monotonic_ms) || return 1
        remaining=$((deadline - now))
        [ "$remaining" -gt 0 ] || break
        [ "$remaining" -le 1000 ] || remaining=1000
        sleep "$(seconds "$remaining")"
    done
    printf '%s\n' 'Kodi did not discover the expected version and enabled state.' >&2
    return 1
}

record() {
    # Same-filesystem rename: a disconnected caller sees the complete old or new record.
    printf '%s %s %s\n' "$1" "$old" "$target" > "$work/state.tmp" && mv "$work/state.tmp" "$state"
}

finish_commit() {
    [ "$(manifest "$dst")" = "$target" ] || die 'Committed add-on manifest does not match; preserving recovery files.'
    if [ "$old" != missing ]; then
        if [ -e "$previous" ]; then
            [ "$(manifest "$previous")" = "$old" ] || die 'Rollback manifest does not match.'
            # Only rotate after both the new manifest and Kodi readback were verified.
            rm -rf "$backup" || die 'Could not rotate the old backup.'
            mv "$previous" "$backup" || die 'Could not retain the rollback tree.'
        fi
        [ "$(manifest "$backup")" = "$old" ] || die 'Could not verify the retained backup.'
    fi
    rm -rf "$stage" || die 'Could not clean committed staging.'
    rm "$state" || die 'Could not clear committed state.'
}

rollback() {
    record rollback || die 'Could not record rollback; recovery files retained.'
    if [ "$old" != missing ]; then
        if [ -e "$previous" ]; then
            [ "$(manifest "$previous")" = "$old" ] || die 'Rollback manifest does not match; recovery files retained.'
            if [ -e "$dst" ]; then
                [ ! -e "$failed" ] && mv "$dst" "$failed" || die 'Could not set the failed tree aside.'
            fi
            mv "$previous" "$dst" || die 'Could not restore the previous tree; rerun to reconcile.'
        fi
        [ "$(manifest "$dst")" = "$old" ] || die 'Could not verify restored manifest; recovery files retained.'
        scan_and_verify "$old" enabled || die 'Files restored; Kodi rollback readback pending, rerun to reconcile.'
    else
        # An interrupted first install had no installed tree to restore.
        if [ -e "$dst" ]; then
            [ ! -e "$failed" ] && mv "$dst" "$failed" || die 'Could not set the failed first install aside.'
        fi
        scan_and_verify missing discovered || die 'First-install rollback readback pending, rerun to reconcile.'
    fi
    rm -rf "$stage" "$failed" || die 'Could not clean rolled-back staging.'
    rm "$state" || die 'Could not clear rolled-back state.'
    printf '%s\n' 'Previous add-on state restored.'
}

verify_target() {
    [ "$(manifest "$dst")" = "$target" ] || return 1
    mode=enabled
    [ "$old" != missing ] || mode=discovered
    scan_and_verify "$target" "$mode" || return 1
    record committed || die 'Could not record verified update; rerun to reconcile.'
    finish_commit
}

reconcile() {
    if [ ! -e "$state" ]; then
        [ ! -e "$previous" ] && [ ! -e "$failed" ] || die 'Unexpected recovery files without a journal; nothing removed.'
        return 0
    fi
    IFS=' ' read -r phase old target extra < "$state" || die 'Unreadable swap journal; nothing removed.'
    [ -z "$extra" ] && valid_version "$target" && { [ "$old" = missing ] || valid_version "$old"; } ||
        die 'Invalid swap journal; nothing removed.'
    case "$phase" in
        pending)
            # A published tree may only be missing the SSH acknowledgement. Otherwise restore first.
            if ! verify_target; then rollback; fi ;;
        rollback) rollback ;;
        committed) finish_commit ;;
        *) die 'Unknown swap journal state; nothing removed.' ;;
    esac
}

case "$operation" in deploy|reconcile) ;; *) die 'Unknown swap operation.' ;; esac
valid_version "$version" || die 'Invalid requested version.'
[ -d "$addons" ] || die 'Missing add-ons directory.'
command -v cdntv_rpc >/dev/null || die 'Missing RPC helper.'
idle || die 'Kodi is busy or idle state could not be verified; swap skipped.'
mkdir -p "$work"
[ "$(stat -c %d "$addons")" = "$(stat -c %d "$work")" ] || die 'Staging must share the add-ons filesystem.'
# A process-owned lock drops even if the SSH connection or remote shell is killed.
exec 9>"$work/lock"
flock -n 9 || die 'Another swap is running; rerun after it finishes.'
idle || die 'Kodi is busy or idle state could not be verified; swap skipped.'
reconcile
[ "$operation" = deploy ] || exit 0

target=$version
old=missing
if [ -e "$dst" ]; then
    old=$(manifest "$dst") || die 'Invalid installed manifest; nothing replaced.'
    if [ "$old" = "$version" ]; then
        echo 'Requested version already installed; add-on files unchanged.'
        exit 0
    fi
    kodi_matches 8 "$old" enabled || die 'Update requires the installed add-on to be enabled in Kodi.'
else
    kodi_matches 8 missing discovered || die 'Kodi and the installed add-on tree disagree; nothing replaced.'
fi

command -v cdntv_unpack >/dev/null || die 'Missing archive payload.'
# An unjournaled stage can only be left by an interrupted upload, before either move.
rm -rf "$stage"
mkdir "$stage"
cdntv_unpack "$stage" || die 'Could not stage the add-on archive.'
[ "$(manifest "$stage/$id")" = "$target" ] || die 'Staged manifest does not match requested version.'
idle || die 'Kodi is busy or idle state could not be verified; swap skipped.'
record pending || die 'Could not journal swap; installed files unchanged.'
if { [ "$old" = missing ] || mv "$dst" "$previous"; } && mv "$stage/$id" "$dst" && verify_target; then
    printf 'Installed add-on tree: %s\n' "$target"
else
    rollback
    die 'Update failed and was rolled back.'
fi
