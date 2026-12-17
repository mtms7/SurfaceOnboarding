#!/bin/sh
# REVIEW ARTIFACT - Step 40F = N9 part 1 (operator-run on the NEW VM surface-oi-01 as root):
#   sudo sh /tmp/newvm-upload/_step40f_newvm_sf_login_and_refresh.sh check     read-only state
#   sudo sh /tmp/newvm-upload/_step40f_newvm_sf_login_and_refresh.sh install   programs, memory folder, units, marker, timer, hide drop-in
#   sudo sh /tmp/newvm-upload/_step40f_newvm_sf_login_and_refresh.sh revert    log out, remove all of it, restart the dashboard once
# Port of steps 28A + 28C (old VM) without any "workato" name (owner go 2026-12-17). The VM refreshes its own Salesforce data
# (read-only, every 10 minutes) from the owner's attended sign-in: SSO and MFA in the owner's own browser over the SSH forward
# -L 1717. The CLI session lives ONLY in memory (/run/surface-onboarding-sf, gone at reboot). Installs, and nothing else:
#   /usr/local/sbin/surface-sf-login  and  surface-sf-logout   (the same programs as 28A; they never see a password, code or token)
#   /etc/tmpfiles.d/surface-onboarding-sf.conf                 the memory folder after every reboot
#   /etc/surface-onboarding/sf-login-url                       the My Domain URL (not secret)
#   /etc/surface-onboarding/approved-sf-reader                 the approval marker the refresh unit requires (this run IS the go)
#   surface-onboarding-sf-refresh.service/.timer               from the active release's templates (read-only queries, 10 minutes)
#   dashboard drop-in hide-sf-session.conf                     step 28C: InaccessiblePaths=-/run/surface-onboarding-sf, so the
#                                                              web-facing dashboard cannot see the CLI session (one restart)
# Touches no snapshot, sshd, nginx site, firewall, push gate, Redash collector or Salesforce record. No Salesforce write.
# Then sign in from the PC:  ssh -t -L 1717:127.0.0.1:1717 surface-oi@192.168.35.200 "sudo /usr/local/sbin/surface-sf-login"
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
OPT=/opt/surface-onboarding
ETC=/etc/surface-onboarding
SF=$OPT/sf-cli/bin/sf
LOGIN=/usr/local/sbin/surface-sf-login
LOGOUT=/usr/local/sbin/surface-sf-logout
TMPFILES=/etc/tmpfiles.d/surface-onboarding-sf.conf
MARKER=$ETC/approved-sf-reader
URLFILE=$ETC/sf-login-url
LOGIN_URL=https://pentera.my.salesforce.com
UNIT_DIR=/etc/systemd/system
SERVICE=surface-onboarding-sf-refresh.service
TIMER=surface-onboarding-sf-refresh.timer
TEMPLATES=$OPT/app/integration/deployment/vm_pilot
DASH=surface-onboarding-dashboard.service
HIDE=$UNIT_DIR/$DASH.d/hide-sf-session.conf

state() {
  echo "-- state"
  echo "programs:   $([ -x "$LOGIN" ] && echo surface-sf-login || echo 'login missing')  $([ -x "$LOGOUT" ] && echo surface-sf-logout || echo 'logout missing')"
  echo "marker:     $([ -f "$MARKER" ] && echo present || echo absent)    login url: $([ -f "$URLFILE" ] && cat "$URLFILE" || echo absent)"
  echo "memory dir: $(ls -ld /run/surface-onboarding-sf 2>/dev/null | awk '{print $1, $3, $4}' || echo absent)  ($(find /run/surface-onboarding-sf -mindepth 1 -maxdepth 1 2>/dev/null | wc -l) entries)"
  echo "timer:      $(systemctl is-enabled "$TIMER" 2>/dev/null || echo not-installed) / $(systemctl is-active "$TIMER" 2>/dev/null || echo inactive)"
  systemctl list-timers "$TIMER" --no-pager 2>/dev/null | sed -n '2p' || true
  echo "dashboard:  $(systemctl is-active "$DASH" 2>/dev/null || true); hide drop-in $([ -f "$HIDE" ] && echo present || echo absent); InaccessiblePaths: $(systemctl show "$DASH" -p InaccessiblePaths --value 2>/dev/null)"
  echo "last refresh results (journal, codes only):"
  journalctl -u "$SERVICE" -o cat -n 40 --no-pager 2>/dev/null | grep -E 'refreshed|refused|session|error|failed' | tail -n 3 | cut -c1-200 || true
  [ -f /var/lib/surface-onboarding/refresh-status.json ] && { echo "refresh-status.json:"; cut -c1-300 /var/lib/surface-onboarding/refresh-status.json; echo; } || true
  if grep -qi workato "$LOGIN" "$LOGOUT" "$TMPFILES" 2>/dev/null; then echo "WARNING: workato named in the installed programs"; else echo "no workato names in the installed programs"; fi
}
dashboard_ok() {
  sleep 3
  systemctl is-active --quiet "$DASH" || { journalctl -u "$DASH" -n 20 --no-pager | cut -c1-160; echo "dashboard did not start"; return 1; }
  curl -sk -m 10 -o /dev/null -w "dashboard GET /login -> %{http_code} (expect 200)\n" https://localhost:8443/login
}

case "${1:-}" in
check) state; exit 0;;
revert)
  systemctl disable --now "$TIMER" 2>/dev/null || true
  [ -x "$LOGOUT" ] && "$LOGOUT" || true
  rm -f "$UNIT_DIR/$SERVICE" "$UNIT_DIR/$TIMER" "$MARKER" "$URLFILE" "$TMPFILES" "$LOGIN" "$LOGOUT" "$HIDE"
  systemctl daemon-reload
  systemctl restart "$DASH"; dashboard_ok || true
  echo "removed: timer, units, marker, login url, tmpfiles entry, both programs, the hide drop-in (snapshots and CLI untouched)"
  state; exit 0;;
install) ;;
*) echo "usage: sh _step40f_newvm_sf_login_and_refresh.sh check|install|revert"; exit 1;;
esac

echo "== 1. checks (nothing is changed before all of them pass) =="
[ -x "$SF" ] || { echo "Salesforce CLI missing at $SF: stop here"; exit 1; }
[ -f "$ETC/snapshot.key" ] || { echo "snapshot key missing: stop here"; exit 1; }
[ -f "$OPT/app/tools/vm_refresh_snapshot.py" ] || { echo "the active app has no tools/vm_refresh_snapshot.py: stop here"; exit 1; }
[ -f "$TEMPLATES/$SERVICE.template" ] && [ -f "$TEMPLATES/$TIMER.template" ] || { echo "unit templates missing in the active app: stop here"; exit 1; }
if grep -qi workato "$TEMPLATES/$SERVICE.template" "$TEMPLATES/$TIMER.template"; then echo "a template names workato: stop here"; exit 1; fi
id surface-onboarding >/dev/null || { echo "service user missing: stop here"; exit 1; }
[ -f "$UNIT_DIR/$DASH" ] || { echo "dashboard unit missing: stop here"; exit 1; }
for C in systemctl systemd-tmpfiles sudo curl; do command -v "$C" >/dev/null || { echo "$C missing: stop here"; exit 1; }; done
CODE=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "$LOGIN_URL" 2>/dev/null || true)
echo "$LOGIN_URL -> HTTP ${CODE:-none}"
case "${CODE:-}" in ''|000) echo "Salesforce not reachable from this VM: stop here"; exit 1;; esac
echo "checks passed"

echo "== 2. the login program (runs as root through sudo; the browser step is the owner's) =="
cat > "$LOGIN.new" <<'EOF_LOGIN'
#!/bin/sh
# Installed by step 40F (port of 28A). Attended Salesforce sign-in for the VM refresher. The session lives only in /run/surface-onboarding-sf.
# Run from the PC:  ssh -t -L 1717:127.0.0.1:1717 surface-oi@192.168.35.200 "sudo /usr/local/sbin/surface-sf-login"
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
SF=/opt/surface-onboarding/sf-cli/bin/sf
SESSION=/run/surface-onboarding-sf
HOOKDIR=/opt/surface-onboarding/ops/sf-login-hook
RUNAS=surface-onboarding
ALIAS=surface-onboarding
URLFILE=$SESSION/login-url.txt
LOG=$SESSION/login.log
LOGIN_URL=$(cat /etc/surface-onboarding/sf-login-url)
printf '%s' "$LOGIN_URL" | grep -Eq '^https://[a-z0-9.-]+\.salesforce\.com$' || { echo "bad /etc/surface-onboarding/sf-login-url"; exit 1; }
install -d -m 0700 -o "$RUNAS" -g "$RUNAS" "$SESSION"
install -d -m 0755 -o root -g root "$HOOKDIR"
cat > "$HOOKDIR/open-url.sh" <<'HOOK_EOF'
#!/bin/sh
# Records the URL the CLI wants opened; opens nothing. The URL is one-time and holds no secret of ours.
printf '%s\n' "${1:-}" > /run/surface-onboarding-sf/login-url.txt
HOOK_EOF
chown root:root "$HOOKDIR/open-url.sh"
chmod 0755 "$HOOKDIR/open-url.sh"
rm -f "$URLFILE" "$LOG"
echo "== starting the login (the CLI waits on localhost:1717 for your browser; keep this SSH session open) =="
sudo -u "$RUNAS" env HOME="$SESSION" BROWSER="$HOOKDIR/open-url.sh" PATH="/usr/local/bin:/usr/bin:/bin" \
  SF_USE_GENERIC_UNIX_KEYCHAIN=true SF_DISABLE_TELEMETRY=true SF_AUTOUPDATE_DISABLE=true SFDX_AUTOUPDATE_DISABLE=true \
  SF_SKIP_NEW_VERSION_CHECK=true SF_WEB_OAUTH_SERVER_TIMEOUT=300000 \
  "$SF" org login web --alias "$ALIAS" --instance-url "$LOGIN_URL" --no-prompt > "$LOG" 2>&1 &
PID=$!
i=0
while [ $i -lt 20 ] && [ ! -s "$URLFILE" ] && kill -0 "$PID" 2>/dev/null; do i=$((i+1)); sleep 1; done
if [ ! -s "$URLFILE" ]; then
  echo "no sign-in URL was produced. CLI output (no token):"
  sed -n '1,8p' "$LOG" | cut -c1-200
  kill "$PID" 2>/dev/null || true
  exit 1
fi
echo "Open this URL in YOUR browser (the one with your SSO), sign in with SSO and MFA, then wait here:"
echo
cat "$URLFILE"
echo
echo "== waiting for the sign-in to complete (up to 5 min) =="
i=0
while kill -0 "$PID" 2>/dev/null && [ $i -lt 300 ]; do i=$((i+1)); sleep 1; done
if kill -0 "$PID" 2>/dev/null; then kill "$PID" 2>/dev/null || true; echo "timed out: no sign-in was completed (is the SSH forward -L 1717 open?)"; rm -f "$URLFILE"; exit 1; fi
wait "$PID" || { echo "the CLI reported a failure (no token shown):"; sed -n '1,10p' "$LOG" | cut -c1-200; rm -f "$URLFILE"; exit 1; }
rm -f "$URLFILE" "$LOG"
echo "== verify with one tiny read-only query (status only, no values) =="
sudo -u "$RUNAS" env HOME="$SESSION" SF_USE_GENERIC_UNIX_KEYCHAIN=true SF_DISABLE_TELEMETRY=true \
  "$SF" data query --query "SELECT Id FROM Organization LIMIT 1" --target-org "$ALIAS" --json 2>/dev/null | grep -o '"status": *[0-9]*' | head -1
echo "== starting one refresh now =="
systemctl start --no-block surface-onboarding-sf-refresh.service 2>/dev/null || echo "(refresh unit not installed)"
echo "signed in (memory only, ends at reboot). to end it now: sudo /usr/local/sbin/surface-sf-logout"
EOF_LOGIN
install -m 0755 -o root -g root "$LOGIN.new" "$LOGIN"; rm -f "$LOGIN.new"

echo "== 3. the logout program =="
cat > "$LOGOUT.new" <<'EOF_LOGOUT'
#!/bin/sh
# Installed by step 40F (port of 28A). Revokes the CLI session at Salesforce (best effort) and empties the memory folder. Safe with no session.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
SF=/opt/surface-onboarding/sf-cli/bin/sf
SESSION=/run/surface-onboarding-sf
RUNAS=surface-onboarding
ALIAS=surface-onboarding
[ -d "$SESSION" ] || { echo "no session folder: nothing to do"; exit 0; }
case "$SESSION" in /run/*) ;; *) echo "unexpected session path"; exit 1;; esac
if [ -x "$SF" ]; then
  sudo -u "$RUNAS" env HOME="$SESSION" SF_USE_GENERIC_UNIX_KEYCHAIN=true SF_DISABLE_TELEMETRY=true \
    "$SF" org logout --target-org "$ALIAS" --no-prompt 2>&1 | sed 's/[A-Za-z0-9_.-]*@[A-Za-z0-9_.-]*/<user>/g' | cut -c1-160 || true
fi
find "$SESSION" -mindepth 1 -delete
echo "session ended; the next refresh will say 'Salesforce session needed' until someone signs in again"
EOF_LOGOUT
install -m 0755 -o root -g root "$LOGOUT.new" "$LOGOUT"; rm -f "$LOGOUT.new"

echo "== 4. memory folder after every reboot, login url, units, marker =="
printf 'd /run/surface-onboarding-sf 0700 surface-onboarding surface-onboarding -\n' > "$TMPFILES"
chmod 0644 "$TMPFILES"
systemd-tmpfiles --create "$TMPFILES"
printf '%s\n' "$LOGIN_URL" > "$URLFILE"
chown root:root "$URLFILE"; chmod 0644 "$URLFILE"
install -m 0644 -o root -g root "$TEMPLATES/$SERVICE.template" "$UNIT_DIR/$SERVICE"
install -m 0644 -o root -g root "$TEMPLATES/$TIMER.template" "$UNIT_DIR/$TIMER"
printf 'approved by the owner for the read-only Salesforce refresh on surface-oi-01, %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$MARKER"
chown root:root "$MARKER"; chmod 0644 "$MARKER"

echo "== 5. hide the CLI session from the web-facing dashboard (step 28C; one dashboard restart) =="
install -d -m 0755 -o root -g root "$UNIT_DIR/$DASH.d"
printf '[Service]\nInaccessiblePaths=-/run/surface-onboarding-sf\n' > "$HIDE"
chmod 0644 "$HIDE"
systemctl daemon-reload
systemctl restart "$DASH"
dashboard_ok || { rm -f "$HIDE"; systemctl daemon-reload; systemctl restart "$DASH"; echo "hide drop-in removed again; stop here (run revert)"; exit 1; }

echo "== 6. refresh timer on (until someone signs in, each run records 'session needed' and keeps the last data) =="
systemctl enable --now "$TIMER"
systemctl list-timers "$TIMER" --no-pager | sed -n '1,2p' || true

echo "== 7. result =="
state
echo "installed. Next (PC tab): ssh -t -L 1717:127.0.0.1:1717 surface-oi@192.168.35.200 \"sudo /usr/local/sbin/surface-sf-login\""
echo "undo everything: sudo sh /tmp/newvm-upload/_step40f_newvm_sf_login_and_refresh.sh revert"
