#!/bin/sh
# REVIEW ARTIFACT - Step 41B (operator-run on the OLD VM workato-opa-01 / 172.26.37.20 as root), one sub-step per go:
#   sudo sh /tmp/_step41b_oldvm_retire.sh check        read-only: what still runs or is still used here (names, states, counts and
#                                                      times only; no values, no payloads, no account names)
#   sudo sh /tmp/_step41b_oldvm_retire.sh stop         health timer, dashboard and nginx stopped AND disabled (not at boot)
#   sudo sh /tmp/_step41b_oldvm_retire.sh stop-agent   workato-agent (Workato OPA) stopped and disabled: ONLY after the owner has
#                                                      confirmed that no Workato recipe still uses this agent
#   sudo sh /tmp/_step41b_oldvm_retire.sh revert       everything above enabled and started again
# N9 retirement (owner go 2026-12-17). The new VM surface-oi-01 (192.168.35.200) serves the dashboard; the PC tasks point there;
# step 41A already turned off this VM's Salesforce refresh and signed its session out. Approvals and create records are
# authoritative on the PC (this VM only showed display copies), so nothing here has to be copied before the stop.
# Deletes nothing: app trees, data, logs, keys and units stay, so revert or a power-on brings it back as it was.
# Power-off is the owner's or IT's (vCenter), after this.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
ip -4 -o addr show | grep -q ' 172\.26\.37\.20/' || { echo "this is not the old VM 172.26.37.20 (host: $(hostname)): stop here"; exit 1; }
[ "$(hostname)" != surface-oi-01 ] || { echo "this is the NEW VM: stop here"; exit 1; }
HEALTH=surface-onboarding-health.timer
HEALTH_SVC=surface-onboarding-health.service
DASH=surface-onboarding-dashboard.service
AGENT=workato-agent.service
MODE=${1:-check}

st() { printf '%s / %s' "$(systemctl is-enabled "$1" 2>/dev/null || true)" "$(systemctl is-active "$1" 2>/dev/null || true)"; }

state() {
  echo "-- state ($(date -u +%Y-%m-%dT%H:%M:%SZ)) host $(hostname), up since $(uptime -s)"
  echo "health timer:  $(st $HEALTH)"
  echo "dashboard:     $(st $DASH)"
  echo "nginx:         $(st nginx.service)"
  echo "sf-refresh:    $(st surface-onboarding-sf-refresh.timer) (step 41A)"
  echo "workato-agent: $(st $AGENT)"
  echo "timers (surface|workato):"
  systemctl list-timers --all --no-pager | grep -iE 'surface|workato' || echo "  none"
}

check() {
  state
  echo "== listeners (address:port and program only) =="
  ss -ltnpH 2>/dev/null | awk '{print $4, $6}' | sed -E 's/users:\(\("([^"]+)".*/\1/' | sort -u
  echo "== nginx sites enabled (names only) =="
  ls -1 /etc/nginx/sites-enabled 2>/dev/null || echo "  none"
  echo "== hand-started OPA services (phase1_validator / phase2 intake): process count =="
  echo "phase1_validator: $(pgrep -fc 'phase1_validator' 2>/dev/null || true)   phase2 intake: $(pgrep -fc 'phase2_leonardo' 2>/dev/null || true)"
  echo "== workato-agent use (times and counts only; nothing of the messages) =="
  if systemctl cat $AGENT >/dev/null 2>&1; then
    echo "active since:     $(systemctl show -p ActiveEnterTimestamp --value $AGENT)"
    echo "journal lines, last 1 day:  $(journalctl -u $AGENT --since -1d -o cat --no-pager 2>/dev/null | wc -l)"
    echo "journal lines, last 30 days: $(journalctl -u $AGENT --since -30d -o cat --no-pager 2>/dev/null | wc -l)"
    echo "newest journal entry: $(journalctl -u $AGENT -n 1 -o short-iso --no-pager 2>/dev/null | awk 'NR==1{print $1}')"
    echo "ESTABLISHED outbound connections of the agent: $(ss -tnpH state established 2>/dev/null | grep -c 'workato\|java' || true)"
  else
    echo "no workato-agent unit"
  fi
  echo "== newest file under /home/workato (OPA work folders; time and folder only) =="
  find /home/workato -xdev -type f -not -path '*/.cache/*' -not -path '*/.ssh/*' -printf '%TY-%Tm-%Td %TH:%TM  %h\n' 2>/dev/null | sort | tail -n 3
  echo "== dashboard: sign-ins and page requests (counts only) =="
  echo "nginx requests last 1 day:  $(find /var/log/nginx -name 'access.log*' -mtime -2 -type f 2>/dev/null | head -1 | xargs -r cat 2>/dev/null | wc -l)"
}

case "$MODE" in
  check)
    check
    ;;
  stop)
    echo "== 1. health timer off first (it would restart the dashboard) =="
    systemctl disable --now $HEALTH
    systemctl stop $HEALTH_SVC 2>/dev/null || true
    echo "== 2. dashboard off =="
    systemctl disable --now $DASH
    echo "== 3. nginx off (the VPN sign-in page and the tunnel site on 8443 end here) =="
    systemctl disable --now nginx.service
    echo "== 4. result =="
    state
    echo "stopped (nothing deleted). workato-agent is still $(systemctl is-active $AGENT 2>/dev/null || true): stop-agent needs the owner's Workato check."
    echo "undo: sudo sh /tmp/_step41b_oldvm_retire.sh revert"
    ;;
  stop-agent)
    systemctl disable --now $AGENT
    state
    echo "workato-agent stopped and disabled. undo: sudo systemctl enable --now $AGENT"
    ;;
  revert)
    systemctl enable --now nginx.service $DASH $HEALTH
    if systemctl cat $AGENT >/dev/null 2>&1; then systemctl enable --now $AGENT; fi
    state
    echo "reverted. (The Salesforce refresh stays off: step 41A revert for that.)"
    ;;
  *)
    echo "usage: sudo sh $0 check|stop|stop-agent|revert"; exit 64
    ;;
esac
