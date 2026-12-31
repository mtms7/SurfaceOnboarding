#!/bin/sh
# REVIEW ARTIFACT - Step 50 (operator-run on the NEW VM surface-oi-01 as root):
#   sudo sh /tmp/r56-upload/_step50_newvm_r56.sh stage      verify, unpack into a NEW folder, CR check, full suite, guards
#                                                           (runs in the background: it survives a dropped SSH session;
#                                                           the terminal follows the log until it ends)
#   sudo sh /tmp/r56-upload/_step50_newvm_r56.sh activate   app r55 -> r56, restart ONLY the dashboard, status-code checks
#   sudo sh /tmp/r56-upload/_step50_newvm_r56.sh rollback   app r56 -> r55, restart the dashboard
#   sudo sh /tmp/r56-upload/_step50_newvm_r56.sh clean      only after a FAILED stage: removes the r56 folders so that stage can run
#                                                           again; refuses while app points to r56 or a stage run is active
#   sudo sh /tmp/r56-upload/_step50_newvm_r56.sh check      read-only: where app points, dashboard state, last stage result
# Release r56 = r55 + the owner's reports of 2026-12-30 (CO-0920, CO-0895): BackOffice opens sooner after the click, the pages of an
# onboarded CO show the result and what is left to do by hand, and the "need attention" list uses the Salesforce stage. The menu shows
# "Release r56 - code <fingerprint>", the same pair on the PC dashboard. The SAME commit must run on the PC (tools/pc_release.ps1): put
# the PC on r56 first, roll the PC back first.
# No new data, no new permission. The list of open COs is now read whole (Salesforce sends 25 rows unless a limit is given). The remote-start switch (step 43B drop-in) is unchanged and stays ON.
# stage does not touch `app`, the dashboard, nginx, the accounts store/key, Salesforce, the timers or the push gate.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
OPT=/opt/surface-onboarding
UP=/tmp/r56-upload
NAME=__ARCHIVE_NAME__
EXPECTED=__SHA256__
INC=$OPT/incoming-r56
RFROM=$OPT/app-r55-4065b92
RTO=$OPT/app-r56-__TREE__
RUNAS=surface-onboarding
UNIT=surface-onboarding-dashboard
PY=$OPT/runtime/python-3.12.14/bin/python3.12
VMIP=192.168.35.200
LOG=/var/log/surface-r56-stage.log
BGUNIT=surface-r56-stage
CURRENT=$(readlink "$OPT/app" || echo not-a-symlink)

identity() {
  echo "-- release and code fingerprint (compare with tools/pc_release.ps1 -Mode Status on the PC):"
  (cd "$1" && runuser -u "$RUNAS" -- env PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent "$PY" -m integration.onboarding.release_identity 2>/dev/null) \
    || echo "no release label"
}

checks() {
  echo "-- checks (status codes only):"
  curl -sk -m 10 -o /dev/null -w "tunnel GET /login -> %{http_code} (expect 200)\n" https://localhost:8443/login || true
  curl -sk -m 10 -o /dev/null -w "tunnel GET / -> %{http_code} (expect 303 to /login)\n" https://localhost:8443/ || true
  curl -s  -m 10 -o /dev/null -w "direct dashboard without secret -> %{http_code} (expect 403)\n" http://127.0.0.1:8000/login || true
  curl -sk -m 10 -o /dev/null -w "tunnel POST /attended/validate -> %{http_code} (expect 303 to /login, nothing done)\n" \
    -X POST -H "Origin: https://localhost:8443" https://localhost:8443/attended/validate || true
}

stage_run() {
  case "$NAME$EXPECTED$RTO" in *__*) echo "this script was not filled in after the build: stop here"; exit 1;; esac
  [ -f "$UP/$NAME" ] && [ -f "$UP/$NAME.sha256" ] || { echo "missing upload in $UP"; exit 1; }
  [ ! -e "$INC" ] || { echo "$INC already exists (an earlier stage run): use 'clean' first, then stage again"; exit 1; }
  [ ! -e "$RTO" ] || { echo "$RTO already exists (an earlier stage run): use 'clean' first, then stage again"; exit 1; }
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
  runuser -u "$RUNAS" -- env PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent "$PY" -m unittest discover -s integration/tests -t . > /tmp/r56-suite.txt 2>&1 || true
  grep -E '^(Ran |OK|FAILED)' /tmp/r56-suite.txt || tail -5 /tmp/r56-suite.txt
  grep -q '^OK' /tmp/r56-suite.txt || { grep -E '^(FAIL|ERROR): ' /tmp/r56-suite.txt || true
    echo "suite not OK (full output: /tmp/r56-suite.txt): stop here"; exit 1; }
  runuser -u "$RUNAS" -- env PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent "$PY" -m unittest integration.tests.test_local_accounts_2026_11_12 integration.tests.test_remote_run_status_2026_12_30 integration.tests.test_production_co_page integration.tests.test_vm_local_accounts_2026_12_16 integration.tests.test_remote_start integration.tests.test_remote_start_dashboard integration.tests.test_co_onboard_card integration.tests.test_viewer_view_2026_12_28 integration.tests.test_vm_refresh_snapshot integration.tests.test_surface_only_create_2026_12_30 integration.tests.test_release_identity_2026_12_30 integration.tests.test_faster_start_and_lists_2026_12_30 integration.tests.test_vm_salesforce_reader 2>&1 | tail -3
  runuser -u "$RUNAS" -- "$PY" tools/check_integration_artifacts.py
  runuser -u "$RUNAS" -- "$PY" tools/check_integration_offline_boundary.py
  ls -ld "$OPT/app" "$RTO"
  identity "$RTO"
  echo "STAGED: nothing activated. next: sudo sh $UP/_step50_newvm_r56.sh activate"
}

case "${1:-}" in
check)
  ls -ld "$OPT/app"; systemctl is-active $UNIT nginx || true
  identity "$OPT/app"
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
clean)
  case "$RTO" in *__*) echo "this script was not filled in after the build: stop here"; exit 1;; esac
  ! systemctl is-active --quiet $BGUNIT || { echo "a stage run is active: stop here"; exit 1; }
  [ "$CURRENT" != "$RTO" ] || { echo "app -> r56: nothing is removed"; exit 1; }
  rm -rf "$INC" "$RTO"; rm -f "$LOG"
  echo "removed $INC and $RTO; next: stage"; exit 0;;
activate|rollback)
  if [ "$1" = activate ]; then
    [ -d "$RTO/integration" ] || { echo "missing $RTO: run stage first"; exit 1; }
    grep -q '^STAGED' "$LOG" 2>/dev/null || { echo "stage did not finish OK (see $LOG): stop here"; exit 1; }
    [ "$CURRENT" != "$RTO" ] || { echo "app already -> r56: nothing to do"; exit 0; }
    [ "$CURRENT" = "$RFROM" ] || { echo "app is not -> r55 (is: $CURRENT): stop here"; exit 1; }
    TO=$RTO
  else
    [ "$CURRENT" = "$RTO" ] || { echo "app is not -> r56 (is: $CURRENT): stop here"; exit 1; }
    [ -d "$RFROM/integration" ] || { echo "missing $RFROM: stop here"; exit 1; }
    TO=$RFROM
  fi
  echo "== 1. state before =="
  ls -ld "$OPT/app"; systemctl is-active $UNIT nginx || true
  # A rollback always starts the dashboard: after a failed activate it is not "active", and that is when it is needed.
  WAS_ACTIVE=no; if [ "$1" = rollback ] || systemctl is-active --quiet $UNIT; then WAS_ACTIVE=yes; fi
  echo "== 2. repoint app -> $TO =="
  ln -sfn "$TO" "$OPT/app.new" && mv -T "$OPT/app.new" "$OPT/app"
  ls -ld "$OPT/app"
  if [ "$WAS_ACTIVE" = yes ]; then
    echo "== 3. restart the dashboard only (signed-in users sign in again) =="
    systemctl restart $UNIT
    sleep 3
    systemctl is-active $UNIT || { journalctl -u $UNIT -n 25 --no-pager -o cat | cut -c1-200
      if [ "$1" = activate ]; then echo "FAILED: run this script with: rollback"; else echo "FAILED: the dashboard does not start on r55"; fi; exit 1; }
    checks
    identity "$OPT/app"
  else
    echo "== 3. dashboard was stopped: left stopped =="
  fi
  if [ "$TO" = "$RTO" ]; then echo "undo: sudo sh $UP/_step50_newvm_r56.sh rollback"
  else echo "rolled back to r55"; fi;;
*) echo "usage: sudo sh _step50_newvm_r56.sh check|stage|clean|activate|rollback"; exit 1;;
esac
