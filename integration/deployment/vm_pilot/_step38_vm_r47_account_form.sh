#!/bin/sh
# REVIEW ARTIFACT - Step 38 (operator-run on the VM as root):
#   sudo sh /tmp/r47-upload/_step38_vm_r47_account_form.sh stage|activate|rollback
# (Second build of r47: the first, staged as app-r47-staged-20261216, carried this script under a name the artifact
# guard refuses; it was never activated and can be deleted. This build stages into app-r47-staged-20261216b.)
# Release r47 = r46 + the VM keeps the signed-in user's own Change password form (owner report 2026-12-16: the read-only
# filter removed it, so a new user saw "Choose your own password" with nothing to type into) and the account panel shows
# the role, Change password and Sign out. Every onboarding action stays removed and refused.
#   stage    verify the SHA-256 sidecar, unpack as surface-onboarding into a NEW folder, CR check, full suite, both guards.
#            Does not touch `app`, the dashboard, nginx, the accounts store/key or the step 37D switch.
#   activate app r46 -> r47, restart ONLY the dashboard, status-code checks. The 37D switch and nginx stay as they are.
#   rollback app r47 -> r46 (r46 also has VM sign-in, so the 37D switch may stay ON).
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
OPT=/opt/surface-onboarding
UP=/tmp/r47-upload
NAME=__ARCHIVE_NAME__
EXPECTED=__SHA256__
INC=$OPT/incoming-r47b
R46=$OPT/app-r46-staged-20261216
R47=$OPT/app-r47-staged-20261216b
RUNAS=surface-onboarding
UNIT=surface-onboarding-dashboard
PY=$OPT/runtime/python-3.12.14/bin/python3.12
CURRENT=$(readlink "$OPT/app" || echo not-a-symlink)

checks() {
  echo "-- checks (status codes only):"
  curl -sk -o /dev/null -w "tunnel GET /login -> %{http_code} (expect 200)\n" https://localhost:8443/login
  curl -sk -o /dev/null -w "tunnel GET / -> %{http_code} (expect 303 to /login)\n" https://localhost:8443/
  curl -s -o /dev/null -w "direct dashboard without secret -> %{http_code} (expect 403)\n" http://127.0.0.1:8000/login
  curl -sk -o /dev/null -w "tunnel POST /attended/validate -> %{http_code} (expect 303 to /login, nothing done)\n" \
    -X POST -H "Origin: https://localhost:8443" https://localhost:8443/attended/validate
}

case "${1:-}" in
stage)
  case "$NAME$EXPECTED" in *__*) echo "this script was not filled in after the build: stop here"; exit 1;; esac
  [ -f "$UP/$NAME" ] && [ -f "$UP/$NAME.sha256" ] || { echo "missing upload in $UP"; exit 1; }
  [ ! -e "$INC" ] || { echo "$INC already exists: stop here"; exit 1; }
  [ ! -e "$R47" ] || { echo "$R47 already exists: stop here"; exit 1; }
  echo "== 1. verify SHA-256 =="
  ACTUAL=$(sha256sum "$UP/$NAME" | cut -d' ' -f1 | tr a-f A-F)
  SIDECAR=$(cut -d' ' -f1 "$UP/$NAME.sha256")
  echo "expected $EXPECTED"; echo "actual   $ACTUAL"; echo "sidecar  $SIDECAR"
  [ "$ACTUAL" = "$EXPECTED" ] && [ "$SIDECAR" = "$EXPECTED" ] || { echo "CHECKSUM MISMATCH: stop here"; exit 1; }
  echo OK
  echo "== 2. copy to incoming-r47 and check member paths =="
  install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$INC"
  install -o "$RUNAS" -g "$RUNAS" -m 0640 "$UP/$NAME" "$UP/$NAME.sha256" "$INC/"
  tar -tzf "$INC/$NAME" | grep -E '(^/|(^|/)\.\.(/|$))' && { echo "unsafe member path: stop here"; exit 1; } || echo "no absolute or .. paths"
  echo "members: $(tar -tzf "$INC/$NAME" | wc -l)"
  echo "== 3. unpack as $RUNAS into $R47 =="
  install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$R47"
  sudo -u "$RUNAS" tar -xzf "$INC/$NAME" -C "$R47" --no-same-owner
  echo "== 4. CR byte check in text files (expect none) =="
  if grep -rIl "$(printf '\r')" "$R47" --include='*.py' --include='*.sh' --include='*.md' --include='*.template' --include='*.sql' --include='*.lock' --include='*.txt'; then
    echo "CR bytes found: stop here"; exit 1
  fi
  echo none
  echo "== 5. full suite and both guards (managed Python, no network, no activation) =="
  sudo -u "$RUNAS" "$PY" -c 'import cryptography' || { echo "cryptography missing (step 37A): stop here"; exit 1; }
  cd "$R47"
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest discover -s integration/tests -t . 2>&1 1>/dev/null | tail -4
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest integration.tests.test_vm_local_accounts_2026_12_16 2>&1 | tail -3
  sudo -u "$RUNAS" "$PY" tools/check_integration_artifacts.py
  sudo -u "$RUNAS" "$PY" tools/check_integration_offline_boundary.py
  ls -ld "$OPT/app" "$R47"
  echo "staged only; nothing activated. next: sudo sh $UP/_step38_vm_r47_account_form.sh activate";;
activate|rollback)
  if [ "$1" = activate ]; then
    [ -d "$R47/integration" ] || { echo "missing $R47: run stage first"; exit 1; }
    [ "$CURRENT" != "$R47" ] || { echo "app already -> r47: nothing to do"; exit 0; }
    [ "$CURRENT" = "$R46" ] || { echo "app is not -> r46 (is: $CURRENT): stop here"; exit 1; }
    TO=$R47
  else
    [ "$CURRENT" = "$R47" ] || { echo "app is not -> r47 (is: $CURRENT): stop here"; exit 1; }
    [ -d "$R46/integration" ] || { echo "missing $R46: stop here"; exit 1; }
    TO=$R46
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
    systemctl is-active $UNIT || { journalctl -u $UNIT -n 25 --no-pager; echo "FAILED: run this script with: rollback"; exit 1; }
    checks
  else
    echo "== 3. dashboard was stopped: left stopped =="
  fi
  echo "undo: sudo sh $UP/_step38_vm_r47_account_form.sh rollback";;
*) echo "usage: sh _step38_vm_r47_account_form.sh stage|activate|rollback"; exit 1;;
esac
