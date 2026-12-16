#!/bin/sh
# REVIEW ARTIFACT - Step 37C (operator-run on the VM as root): sudo sh /tmp/r46-upload/_step37c_vm_activate_r46.sh [rollback]
# Points `app` at the staged, tested r46 and restarts ONLY the dashboard if it is running (a stopped pilot stays stopped).
# The local-accounts switch stays OFF here: sign-in is unchanged (basic auth on the LAN site, the tunnel as before);
# step 37D turns it on. The release `app` pointed to before is recorded, and `rollback` points `app` back at it.
# Does not touch nginx, the approval marker, /etc/surface-onboarding, snapshots, boot enablement, the firewall or any
# external system.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
OPT=/opt/surface-onboarding
R46=$OPT/app-r46-staged-20261216
PREV_FILE=$OPT/.app-before-r46
UNIT=surface-onboarding-dashboard
CURRENT=$(readlink "$OPT/app" || echo not-a-symlink)
case "${1:-}" in
"")
  [ -d "$R46/integration" ] || { echo "missing $R46: run step 37B first"; exit 1; }
  [ "$CURRENT" != "$R46" ] || { echo "app already -> r46: nothing to do"; exit 0; }
  case "$CURRENT" in $OPT/app-r4[0-9]-staged-*) ;; *) echo "app is not -> an r40-r49 release (is: $CURRENT): stop here"; exit 1;; esac
  [ -d "$CURRENT/integration" ] || { echo "current target $CURRENT is missing: stop here"; exit 1; }
  echo "$CURRENT" > "$PREV_FILE"; TO=$R46;;
rollback)
  [ -f "$PREV_FILE" ] || { echo "no recorded previous release: stop here"; exit 1; }
  TO=$(cat "$PREV_FILE")
  [ "$CURRENT" = "$R46" ] || { echo "app is not -> r46 (is: $CURRENT): stop here"; exit 1; }
  [ -d "$TO/integration" ] || { echo "recorded previous release $TO is missing: stop here"; exit 1; };;
*) echo "usage: sh _step37c_vm_activate_r46.sh [rollback]"; exit 1;;
esac

echo "== 1. state before =="
ls -ld "$OPT/app"; systemctl is-active $UNIT nginx || true
WAS_ACTIVE=no; systemctl is-active --quiet $UNIT && WAS_ACTIVE=yes
if [ -f /etc/systemd/system/$UNIT.service.d/local-accounts.conf ] && [ "${1:-}" = rollback ]; then
  echo "local accounts are ON: run step 37D off first (the previous release has no VM sign-in): stop here"; exit 1
fi

echo "== 2. repoint app -> $TO =="
ln -sfn "$TO" "$OPT/app.new" && mv -T "$OPT/app.new" "$OPT/app"
ls -ld "$OPT/app"

if [ "$WAS_ACTIVE" = yes ]; then
  echo "== 3. restart the dashboard only =="
  systemctl restart $UNIT
  sleep 3
  systemctl is-active $UNIT || { journalctl -u $UNIT -n 25 --no-pager; echo "FAILED: run this script with: rollback"; exit 1; }
  echo "== 4. checks (status codes only) =="
  ss -ltnp | grep -E ':8000|:8443' || true
  curl -sk -o /dev/null -w "tunnel GET / -> %{http_code} (expect 200, sign-in unchanged)\n" https://localhost:8443/
  curl -sk -o /dev/null -w "tunnel POST / -> %{http_code} (expect 403/405)\n" -X POST https://localhost:8443/
  curl -s -o /dev/null -w "direct dashboard without secret -> %{http_code} (expect 4xx)\n" http://127.0.0.1:8000/
else
  echo "== 3. pilot was stopped: left stopped =="
fi
echo "rollback: sudo sh /tmp/r46-upload/_step37c_vm_activate_r46.sh rollback"
