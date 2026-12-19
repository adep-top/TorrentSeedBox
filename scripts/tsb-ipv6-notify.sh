#!/bin/bash
# TorrentSeedBox: poll router IPv6 health (tsb-ipv6-monitor) and send Feishu DM
# to the owner on state transitions (ok <-> degraded / unreachable) or prefix changes.
# Runs on macOS via launchd every 5 min. Router script: see docs/06-deployment.md「IPv6 巡检与告警」.
#
# Options:
#   --dry-run        print the message instead of sending it
# Env overrides (for tests):
#   TSB_IPV6_NOTIFY_CONF, TSB_IPV6_NOTIFY_STATE, TSB_IPV6_FAKE_STATUS (multiline status text)
set -u

CONF="${TSB_IPV6_NOTIFY_CONF:-$HOME/.config/tsb-ipv6-notify.conf}"
STATE="${TSB_IPV6_NOTIFY_STATE:-$HOME/.local/state/tsb-ipv6-notify.state}"
LOG="${TSB_IPV6_NOTIFY_LOG:-$HOME/.local/state/tsb-ipv6-notify.log}"
ROUTER_HOST="${ROUTER_HOST:-192.168.1.1}"
ROUTER_PORT="${ROUTER_PORT:-2233}"
LARK_CLI="${LARK_CLI:-lark-cli}"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

mkdir -p "$(dirname "$STATE")" "$(dirname "$LOG")"
# shellcheck disable=SC1090
[ -f "$CONF" ] && . "$CONF"
LARK_USER_ID="${LARK_USER_ID:-}"
OPENAI_PLACEHOLDER=""

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }

get_state() { sed -n "s/^$1=//p" "$STATE" 2>/dev/null | head -1; }
set_state() {
    # rewrite state file with given key=value pairs (keeps order)
    local tmp="$STATE.tmp.$$"
    : > "$tmp"
    shift 0
    for kv in "$@"; do printf '%s\n' "$kv" >> "$tmp"; done
    mv "$tmp" "$STATE"
}

send_dm() {
    local msg="$1" key="$2"
    if [ "$DRY_RUN" = "1" ]; then
        echo "---- DRY-RUN MESSAGE ($key) ----"
        echo "$msg"
        echo "----"
        return 0
    fi
    if [ -z "$LARK_USER_ID" ] || [ ! -x "$LARK_CLI" ]; then
        log "send skipped: missing LARK_USER_ID or lark-cli"
        return 1
    fi
    local out
    out=$("$LARK_CLI" im +messages-send --user-id "$LARK_USER_ID" --text "$msg" --idempotency-key "$key" 2>&1)
    local rc=$?
    log "send rc=$rc key=$key out=$(printf '%s' "$out" | tr '\n' ' ' | cut -c1-160)"
    return $rc
}

# ---- fetch status -------------------------------------------------------
FETCH_FAIL=0
if [ -n "${TSB_IPV6_FAKE_STATUS:-}" ]; then
    RAW="$TSB_IPV6_FAKE_STATUS"
else
    RAW=$(ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new -p "$ROUTER_PORT" "root@$ROUTER_HOST" '/usr/sbin/tsb-ipv6-monitor --json' 2>/dev/null)
    [ -n "$RAW" ] || FETCH_FAIL=1
fi

prev_status=$(get_state status)
prev_checks=$(get_state checks)
prev_prefix=$(get_state prefix)
fail_count=$(get_state fail_count); fail_count=${fail_count:-0}

now=$(date '+%Y-%m-%d %H:%M:%S %Z')
key="tsb6-$(date +%s)"

if [ "$FETCH_FAIL" = "1" ]; then
    fail_count=$((fail_count + 1))
    log "router unreachable (consecutive=$fail_count)"
    if [ "$fail_count" -ge 2 ] && [ "$prev_status" != "unreachable" ]; then
        msg="⚠️ TorrentSeedBox IPv6 巡检：路由器 $ROUTER_HOST 连续 $fail_count 次无法连接
时间: $now
可能原因：路由器重启中、SSH 不通或路由器离线。恢复后会自动通知。"
        send_dm "$msg" "$key-ur" || true
        set_state "status=unreachable" "checks=" "prefix=" "primary=" "fail_count=$fail_count" "last_alert=$now"
    else
        set_state "status=$prev_status" "checks=$prev_checks" "prefix=$prev_prefix" "fail_count=$fail_count"
    fi
    exit 0
fi

# RAW is JSON from router --json mode; parse with python3 (macOS has it)
parse() {
    python3 - "$1" "$2" <<'PY' 2>/dev/null
import json,sys
try:
    d=json.loads(sys.argv[1])
except Exception:
    sys.exit(1)
print(d.get(sys.argv[2],""))
PY
}
status=$(parse "$RAW" status)
checks=$(parse "$RAW" checks)
prefix=$(parse "$RAW" prefix)
primary=$(parse "$RAW" nas_primary)
nas_addrs=$(parse "$RAW" nas_addrs)
rules=$(parse "$RAW" rules)
[ -n "$status" ] || { log "bad status payload"; exit 0; }

if [ "$status" != "ok" ]; then
    failed=$(printf '%s' "$checks" | tr ',' '\n' | awk -F: '$2!="ok"{printf "%s ", $1}')
    msg="⚠️ TorrentSeedBox IPv6 直连巡检异常
时间: $now
状态: $status
失败项: ${failed:-未知}
当前前缀: ${prefix:-无}
NAS 主地址: ${primary:-无}
NAS 地址集: ${nas_addrs:-无}
防火墙转发规则: ${rules:-?}
详情: $checks"
else
    msg=""
fi

if [ "$prev_status" != "$status" ] && [ -n "$prev_status" ]; then
    if [ "$status" = "ok" ]; then
        send_dm "✅ TorrentSeedBox IPv6 直连巡检已恢复
时间: $now
前缀: $prefix
NAS 主地址: $primary
检查全过: $checks" "$key-ok" || true
    else
        send_dm "$msg" "$key-bad" || true
    fi
elif [ "$status" = "ok" ] && [ -n "$prev_prefix" ] && [ "$prev_prefix" != "$prefix" ]; then
    send_dm "ℹ️ TorrentSeedBox IPv6 前缀已切换并自动跟随
时间: $now
旧前缀: $prev_prefix
新前缀: $prefix
NAS 主地址: $primary
防火墙集合与转发规则检查: $checks" "$key-pfx" || true
elif [ -n "$msg" ] && [ "$prev_status" = "$status" ]; then
    : # still degraded, already alerted for this state
fi

set_state "status=$status" "checks=$checks" "prefix=$prefix" "primary=$primary" "fail_count=0"
if [ "$prev_status" != "$status" ] || [ "$prev_prefix" != "$prefix" ]; then
    log "state ${prev_status:-init} -> $status prefix=${prev_prefix:-none}->$prefix checks=$checks"
fi
exit 0
