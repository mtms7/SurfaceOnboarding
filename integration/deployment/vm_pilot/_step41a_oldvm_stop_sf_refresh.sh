#!/bin/sh
# REVIEW ARTIFACT - Step 41A (operator-run on the OLD VM workato-opa-01 / 172.26.37.20 as root), one sub-step per go:
#   sudo sh /tmp/_step41a_oldvm_stop_sf_refresh.sh check    read-only: timers, refresh state, session entries, kept services
#   sudo sh /tmp/_step41a_oldvm_stop_sf_refresh.sh stop     refresh timer off, CLI session signed out, marker removed
#   sudo sh /tmp/_step41a_oldvm_stop_sf_refresh.sh revert   marker back, refresh timer on (then sign in again with surface-sf-login)
# N9 retirement (owner go 2026-12-17): the new VM surface-oi-01 now refreshes Salesforce itself (step 40F) and gets the PC's
# records push; this VM no longer needs its own Salesforce session. Signing it out leaves one fewer live session token.
# KEPT on purpose for the one-day fallback: the dashboard, nginx, the health timer, the clone-push and tunnel keys of the
# workato login, the app trees and the data (the page then shows the last snapshot, ageing). workato-agent is NOT touched
# here: it is a separate decision at retirement.
# Does NOT touch the new VM, the PC, sshd, nginx, the dashboard unit or any Salesforce/BackOffice data.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
ip -4 -o addr show | grep -q ' 172\.26\.37\.20/' || { echo "this is not the old VM 172.26.37.20 (host: $(hostname)): stop here"; exit 1; }
[ "$(hostname)" != surface-oi-01 ] || { echo "this is the NEW VM: stop here"; exit 1; }
ETC=/etc/surface-onboarding
MARKER=$ETC/approved-sf-reader
LOGOUT=/usr/local/sbin/surface-sf-logout
TIMER=surface-onboarding-sf-refresh.timer
SERVICE=surface-onboarding-sf-refresh.service
SESSION=/run/surface-onboarding-sf
MODE=${1:-check}

state() {
  echo "-- state ($(date -u +%Y-%m-%dT%H:%M:%SZ))"
  echo "host:        $(hostname)"
  echo "refresh timer: $(systemctl is-enabled $TIMER 2>/dev/null || true) / $(systemctl is-active $TIMER 2>/dev/null || true)"
  echo "refresh run:   $(systemctl is-active $SERVICE 2>/dev/null || true)"
  echo "marker:      $([ -f "$MARKER" ] && echo present || echo absent)"
  echo "session dir: $( [ -d "$SESSION" ] && find "$SESSION" -mindepth 1 -maxdepth 1 2>/dev/null | wc -l || echo absent) entries (count only)"
  echo "last refresh results (journal, codes only):"
  journalctl -u $SERVICE -o cat --no-pager -n 40 2>/dev/null | grep -E '^(refreshed|session_needed|refused|kept|no_session|[a-z_]+$)' | tail -n 3 || true
  echo "timers (surface|workato):"
  systemctl list-timers --all --no-pager | grep -iE 'surface|workato' || echo "  none"
  echo "kept: dashboard $(systemctl is-active surface-onboarding-dashboard.service 2>/dev/null || true), nginx $(systemctl is-active nginx 2>/dev/null || true), workato-agent $(systemctl is-active workato-agent.service 2>/dev/null || true) (not touched)"
}

case "$MODE" in
  check)
    state
    ;;
  stop)
    echo "== 1. refresh timer off (no new runs) =="
    systemctl disable --now $TIMER
    echo "== 2. let a running refresh finish (read-only; up to 5 min), never kill it mid-publish =="
    i=0
    while [ "$(systemctl is-active $SERVICE 2>/dev/null || true)" = activating ] || [ "$(systemctl is-active $SERVICE 2>/dev/null || true)" = active ]; do
      i=$((i + 1)); [ $i -le 30 ] || { echo "a refresh is still running after 5 min: stop here (timer is already off); run stop again later"; exit 1; }
      sleep 10
    done
    echo "== 3. sign the CLI session out (revokes the token at Salesforce, empties the memory folder) =="
    if [ -x "$LOGOUT" ]; then "$LOGOUT" || echo "logout program returned non-zero (the timer is off and the marker goes next)"; else echo "no logout program: nothing to sign out"; fi
    echo "== 4. remove the approval marker (the refresh unit refuses to run without it) =="
    rm -f "$MARKER"
    echo "== 5. result =="
    state
    echo "stopped. undo: sudo sh /tmp/_step41a_oldvm_stop_sf_refresh.sh revert"
    ;;
  revert)
    : > "$MARKER"; chmod 0644 "$MARKER"
    systemctl enable --now $TIMER
    state
    echo "reverted. Sign in again (PC tab): ssh -o ServerAliveInterval=30 -t -L 1717:127.0.0.1:1717 workato@172.26.37.20 \"sudo /usr/local/sbin/surface-sf-login\""
    ;;
  *)
    echo "usage: sudo sh $0 check|stop|revert"; exit 64
    ;;
esac
