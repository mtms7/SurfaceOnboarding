#!/bin/sh
# REVIEW ARTIFACT - Step 46 (operator-run on the NEW VM surface-oi-01 as root):
#   sudo sh /tmp/r52-upload/_step46_newvm_r52.sh stage      verify, unpack into a NEW folder, CR check, full suite, guards
#                                                           (runs in the background: it survives a dropped SSH session;
#                                                           the terminal follows the log until it ends)
#   sudo sh /tmp/r52-upload/_step46_newvm_r52.sh activate   app r50 (or r51) -> r52, restart ONLY the dashboard, status-code checks
#   sudo sh /tmp/r52-upload/_step46_newvm_r52.sh rollback   app r52 -> the release that was active before, restart the dashboard
#   sudo sh /tmp/r52-upload/_step46_newvm_r52.sh check      read-only: where app points, dashboard state, last stage result
# Release r52 = r51 (the view-only pages, the plain words when the PC is offline, the CE-only edit fix) + the owner's request of
# 2026-12-29: viewers also get Tenants (search) and Approvals, and the super admin gets the Users page on this VM.
# r51 may be skipped: r52 contains it. The remote-start switch (step 43B drop-in) is unchanged and stays ON.
# After activate, the next Salesforce refresh (timer) also runs two new read-only queries: COs completed in the last 90 days, and
# the record IDs of the queued COs. That is their first live run. Viewers see no "Ready" and no Done list before it.
# stage does not touch `app`, the dashboard, nginx, the accounts store/key, Salesforce, the timers or the push gate.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
OPT=/opt/surface-onboarding
UP=/tmp/r52-upload
NAME=__ARCHIVE_NAME__
EXPECTED=__SHA256__
INC=$OPT/incoming-r52
RFROM=$OPT/app-r50-b7c46fa
RFROM2=$OPT/app-r51-45619ef
RTO=$OPT/app-r52-__TREE__
RUNAS=surface-onboarding
UNIT=surface-onboarding-dashboard
PY=$OPT/runtime/python-3.12.14/bin/python3.12
VMIP=192.168.35.200
LOG=/var/log/surface-r52-stage.log
PREV=/var/log/surface-r52-previous-app  # root-owned folder: the service user cannot redirect this write
BGUNIT=surface-r52-stage
CURRENT=$(readlink "$OPT/app" || echo not-a-symlink)

checks() {
  echo "-- checks (status codes only):"
  curl -sk -m 10 -o /dev/null -w "tunnel GET /login -> %{http_code} (expect 200)\n" https://localhost:8443/login
  curl -sk -m 10 -o /dev/null -w "tunnel GET / -> %{http_code} (expect 303 to /login)\n" https://localhost:8443/
  curl -s  -m 10 -o /dev/null -w "direct dashboard without secret -> %{http_code} (expect 403)\n" http://127.0.0.1:8000/login
  curl -sk -m 10 -o /dev/null -w "tunnel POST /attended/validate -> %{http_code} (expect 303 to /login, nothing done)\n" \
    -X POST -H "Origin: https://localhost:8443" https://localhost:8443/attended/validate
}

stage_run() {
  case "$NAME$EXPECTED$RTO" in *__*) echo "this script was not filled in after the build: stop here"; exit 1;; esac
  [ -f "$UP/$NAME" ] && [ -f "$UP/$NAME.sha256" ] || { echo "missing upload in $UP"; exit 1; }
  [ ! -e "$INC" ] || { echo "$INC already exists: stop here"; exit 1; }
  [ ! -e "$RTO" ] || { echo "$RTO already exists: stop here"; exit 1; }
  echo "== 1. verify SHA-256 =="
  ACTUAL=$(sha256sum "$UP/$NAME" | cut -d' ' -f1 | tr a-f A-F)
  SIDECAR=$(cut -d' ' -f1 "$UP/$NAME.sha256")
  echo "expected $EXPECTED"; echo "actual   $ACTUAL"; echo "sidecar  $SIDECAR"
  [ "$ACTUAL" = "$EXPECTED" ] && [ "$SIDECAR" = "$EXPECTED" ] || { echo "CHECKSUM MISMATCH: stop here"; exit 1; }
  echo OK
  echo "== 2. copy to $INC and check member paths =="
  install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$INC"
  install -o "$RUNAS" -g "$RUNAS" -m 0640 "$UP/$NAME" "$UP/$NAME.sha256" "$INC/"
  if tar -tzf "$INC/$NAME" | grep -E '(^/|(^|/)\.\.(/|$))'; then echo "unsafe member path: stop here"; exit 1; fi
  echo "no absolute or .. paths; members: $(tar -tzf "$INC/$NAME" | wc -l)"
  echo "== 3. unpack as $RUNAS into $RTO =="
  install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$RTO"
  runuser -u "$RUNAS" -- tar -xzf "$INC/$NAME" -C "$RTO" --no-same-owner
  echo "== 4. CR byte check in text files (expect none) =="
  if grep -rIl "$(printf '\r')" "$RTO" --include='*.py' --include='*.sh' --include='*.md' --include='*.template' --include='*.sql' --include='*.lock' --include='*.txt'; then
    echo "CR bytes found: stop here"; exit 1
  fi
  echo none
  echo "== 5. full suite and both guards (managed Python, no network, no activation; about 5 min) =="
  cd "$RTO"
  runuser -u "$RUNAS" -- env PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent "$PY" -m unittest discover -s integration/tests -t . > /tmp/r52-suite.txt 2>&1 || true
  grep -E '^(Ran |OK|FAILED)' /tmp/r52-suite.txt || tail -5 /tmp/r52-suite.txt
  grep -q '^OK' /tmp/r52-suite.txt || { echo "suite not OK (full output: /tmp/r52-suite.txt): stop here"; exit 1; }
  runuser -u "$RUNAS" -- env PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent "$PY" -m unittest integration.tests.test_local_accounts_2026_11_12 integration.tests.test_production_co_page integration.tests.test_vm_local_accounts_2026_12_16 integration.tests.test_remote_start integration.tests.test_remote_start_dashboard integration.tests.test_co_onboard_card integration.tests.test_viewer_view_2026_12_28 integration.tests.test_vm_refresh_snapshot 2>&1 | tail -3
  runuser -u "$RUNAS" -- "$PY" tools/check_integration_artifacts.py
  runuser -u "$RUNAS" -- "$PY" tools/check_integration_offline_boundary.py
  ls -ld "$OPT/app" "$RTO"
  echo "STAGED: nothing activated. next: sudo sh $UP/_step46_newvm_r52.sh activate"
}

case "${1:-}" in
check)
  ls -ld "$OPT/app"; systemctl is-active $UNIT nginx || true
  [ -f "$LOG" ] && { echo "-- last stage log (tail):"; tail -n 12 "$LOG"; } || echo "no stage run yet"
  exit 0;;
stage)
  if systemctl is-active --quiet $BGUNIT; then echo "a stage run is already active: following its log"; else
    systemctl reset-failed $BGUNIT 2>/dev/null || true
    systemd-run --unit=$BGUNIT --collect -p StandardOutput=truncate:$LOG -p StandardError=inherit /bin/sh "$0" stage-run
  fi
  sleep 1
  PID=$(systemctl show -p MainPID --value $BGUNIT 2>/dev/null || echo 0)
  if [ "${PID:-0}" -gt 0 ]; then tail -n +1 -f --pid="$PID" "$LOG"; else cat "$LOG"; fi
  echo "-- the background stage run has ended (log: $LOG). Re-check any time with: check"
  exit 0;;
stage-run)
  stage_run; exit 0;;
activate|rollback)
  if [ "$1" = activate ]; then
    [ -d "$RTO/integration" ] || { echo "missing $RTO: run stage first"; exit 1; }
    grep -q '^STAGED' "$LOG" 2>/dev/null || { echo "stage did not finish OK (see $LOG): stop here"; exit 1; }
    [ "$CURRENT" != "$RTO" ] || { echo "app already -> r52: nothing to do"; exit 0; }
    [ "$CURRENT" = "$RFROM" ] || [ "$CURRENT" = "$RFROM2" ] || { echo "app is not -> r50 or r51 (is: $CURRENT): stop here"; exit 1; }
    printf '%s\n' "$CURRENT" > "$PREV"
    TO=$RTO
  else
    [ "$CURRENT" = "$RTO" ] || { echo "app is not -> r52 (is: $CURRENT): stop here"; exit 1; }
    TO=$(cat "$PREV" 2>/dev/null || echo "$RFROM")
    [ "$TO" = "$RFROM" ] || [ "$TO" = "$RFROM2" ] || { echo "unexpected previous release ($TO): stop here"; exit 1; }
    [ -d "$TO/integration" ] || { echo "missing $TO: stop here"; exit 1; }
  fi
  echo "== 1. state before =="
  ls -ld "$OPT/app"; systemctl is-active $UNIT nginx || true
  WAS_ACTIVE=no; systemctl is-active --quiet $UNIT && WAS_ACTIVE=yes
  echo "== 2. repoint app -> $TO =="
  ln -sfn "$TO" "$OPT/app.new" && mv -T "$OPT/app.new" "$OPT/app"
  ls -ld "$OPT/app"
  if [ "$WAS_ACTIVE" = yes ]; then
    echo "== 3. restart the dashboard only (signed-in users sign in again) =="
    systemctl restart $UNIT
    sleep 3
    systemctl is-active $UNIT || { journalctl -u $UNIT -n 25 --no-pager -o cat | cut -c1-200; echo "FAILED: run this script with: rollback"; exit 1; }
    checks
  else
    echo "== 3. dashboard was stopped: left stopped =="
  fi
  if [ "$TO" = "$RTO" ]; then echo "undo: sudo sh $UP/_step46_newvm_r52.sh rollback"
  elif [ "$TO" = "$RFROM" ]; then echo "AFTER ROLLBACK to r50: records from the PC are refused (name_not_allowed) until one Salesforce refresh has run on r50"
  else echo "rolled back to r51"; fi;;
*) echo "usage: sudo sh _step46_newvm_r52.sh check|stage|activate|rollback"; exit 1;;
esac
