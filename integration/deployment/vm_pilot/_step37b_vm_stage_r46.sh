#!/bin/sh
# REVIEW ARTIFACT - Step 37B (operator-run on the VM as root: sudo sh /tmp/r46-upload/_step37b_vm_stage_r46.sh).
# Stages release r46 only (VM sign-in with local dashboard accounts, built switched OFF): verifies the SHA-256 sidecar,
# unpacks as surface-onboarding into a NEW staged folder, checks for CR bytes, runs the full suite and both guards with
# the managed Python. Run step 37A first so the account-store tests run instead of being skipped.
# Does NOT touch the `app` symlink, the running dashboard/nginx, /etc/surface-onboarding, snapshots, or any external
# system. Activation is step 37C.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
OPT=/opt/surface-onboarding
UP=/tmp/r46-upload
NAME=surface-onboarding-r46-4507a0b.tar.gz
EXPECTED=D73F5FA3B073DB2A9C5DEBC7DB5E00067852D684CEC7BA1E929BC18D44FB4682
INC=$OPT/incoming-r46
NEW=$OPT/app-r46-staged-20261216
RUNAS=surface-onboarding
case "$NAME$EXPECTED" in *__*) echo "this script was not filled in after the build: stop here"; exit 1;; esac
[ -f "$UP/$NAME" ] && [ -f "$UP/$NAME.sha256" ] || { echo "missing upload in $UP"; exit 1; }
[ ! -e "$INC" ] || { echo "$INC already exists: stop here"; exit 1; }
[ ! -e "$NEW" ] || { echo "$NEW already exists: stop here"; exit 1; }

echo "== 1. verify SHA-256 =="
ACTUAL=$(sha256sum "$UP/$NAME" | cut -d' ' -f1 | tr a-f A-F)
SIDECAR=$(cut -d' ' -f1 "$UP/$NAME.sha256")
echo "expected $EXPECTED"; echo "actual   $ACTUAL"; echo "sidecar  $SIDECAR"
[ "$ACTUAL" = "$EXPECTED" ] && [ "$SIDECAR" = "$EXPECTED" ] || { echo "CHECKSUM MISMATCH: stop here"; exit 1; }
echo OK

echo "== 2. copy to incoming-r46 and list members for review =="
install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$INC"
install -o "$RUNAS" -g "$RUNAS" -m 0640 "$UP/$NAME" "$UP/$NAME.sha256" "$INC/"
tar -tzf "$INC/$NAME" | grep -E '(^/|(^|/)\.\.(/|$))' && { echo "unsafe member path: stop here"; exit 1; } || echo "no absolute or .. paths"
echo "members: $(tar -tzf "$INC/$NAME" | wc -l)"

echo "== 3. unpack as $RUNAS into $NEW =="
install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$NEW"
sudo -u "$RUNAS" tar -xzf "$INC/$NAME" -C "$NEW" --no-same-owner
ls "$NEW"

echo "== 4. CR byte check in text files (expect none) =="
if grep -rIl "$(printf '\r')" "$NEW" --include='*.py' --include='*.sh' --include='*.md' --include='*.template' --include='*.sql' --include='*.lock' --include='*.txt'; then
  echo "CR bytes found: stop here"; exit 1
fi
echo none

echo "== 5. full suite and both guards (managed Python, no network, no activation) =="
PY=$OPT/runtime/python-3.12.14/bin/python3.12
[ -x "$PY" ] || { echo "managed python not found at $PY"; exit 1; }
"$PY" --version
sudo -u "$RUNAS" "$PY" -c 'import cryptography' 2>/dev/null && echo "cryptography present: account-store tests will run" \
  || echo "WARNING: cryptography missing: account-store tests will be SKIPPED (run step 37A first)"
cd "$NEW"
sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest discover -s integration/tests -t . 2>&1 1>/dev/null | tail -4
sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest integration.tests.test_vm_local_accounts_2026_12_16 2>&1 | tail -3
sudo -u "$RUNAS" "$PY" tools/check_integration_artifacts.py
sudo -u "$RUNAS" "$PY" tools/check_integration_offline_boundary.py

echo "== 6. state (expect app unchanged, dashboard and nginx unchanged) =="
ls -ld "$OPT/app" "$NEW" "$INC"
systemctl is-active surface-onboarding-dashboard nginx || true
echo "staged only; nothing activated"
