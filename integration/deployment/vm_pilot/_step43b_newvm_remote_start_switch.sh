#!/bin/sh
# REVIEW ARTIFACT - Step 43B (operator-run on the NEW VM surface-oi-01 as root):
#   sudo sh /tmp/r49-upload/_step43b_newvm_remote_start_switch.sh on <owner-username-or-email> | off | status
# Port of step 28D (owner decision 2026-10-27, docs/62) for the new VM, with dashboard accounts (owner report 2026-12-17, CO-0906:
# onboarding must start from the VM page). It switches the VM button "Start onboarding on my PC" on or off by adding or removing
# ONE systemd drop-in on the DASHBOARD unit (Environment=SURFACE_ONBOARDING_REMOTE_START=1 plus the ONE account allowed to ask:
# the super admin's dashboard USERNAME, e.g. mmachados) and restarts the dashboard once (signed-in users sign in again).
# The request only writes a short-lived file; the PC polls for it over the existing restricted push key, runs every create gate
# again and waits for your SSO and MFA in the BackOffice window. Nothing is created on the VM. Needs release r49 or later
# (r48 and older accept only an e-mail and refuse a username).
# It touches no snapshot, no marker, no key, no firewall rule, no other unit and no Salesforce data.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
UNIT=surface-onboarding-dashboard.service
DROPIN_DIR=/etc/systemd/system/$UNIT.d
DROPIN=$DROPIN_DIR/remote-start.conf
APP=/opt/surface-onboarding/app
case "${1:-}" in
status)
  echo "remote start drop-in: $([ -f "$DROPIN" ] && echo ON || echo off)"
  [ -f "$DROPIN" ] && sed -n 's/^Environment=SURFACE_ONBOARDING_REMOTE_START_OWNER=/owner: /p' "$DROPIN"
  echo "app: $(readlink "$APP")"
  systemctl is-active "$UNIT" || true
  exit 0;;
on)
  OWNER=${2:-}
  printf '%s' "$OWNER" | grep -Eq '^([a-z][a-z0-9._-]{2,31}|[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,80})$' \
    || { echo "usage: sh _step43b_newvm_remote_start_switch.sh on <owner-username-or-email>"; exit 1; }
  grep -q '_IDENTITY' "$APP/integration/onboarding/remote_start.py" \
    || { echo "the active app is older than r49 (it refuses a username): activate r49 first; stop here"; exit 1; }
  [ -f "/etc/systemd/system/$UNIT" ] || [ -f "/lib/systemd/system/$UNIT" ] || { echo "dashboard unit not found: stop here"; exit 1; }
  install -d -m 0755 -o root -g root "$DROPIN_DIR"
  printf '[Service]\nEnvironment=SURFACE_ONBOARDING_REMOTE_START=1\nEnvironment=SURFACE_ONBOARDING_REMOTE_START_OWNER=%s\n' "$OWNER" > "$DROPIN.new"
  chmod 0644 "$DROPIN.new"; mv "$DROPIN.new" "$DROPIN"
  systemctl daemon-reload; systemctl restart "$UNIT";;
off)
  rm -f "$DROPIN"
  systemctl daemon-reload; systemctl restart "$UNIT";;
*) echo "usage: sh _step43b_newvm_remote_start_switch.sh on <owner-username-or-email> | off | status"; exit 1;;
esac
sleep 3
systemctl is-active "$UNIT" || { journalctl -u "$UNIT" -n 20 --no-pager -o cat | cut -c1-160; echo "dashboard did not start: run this script with off"; exit 1; }
curl -sk -m 10 -o /dev/null -w "tunnel GET /login -> %{http_code} (expect 200)\n" https://localhost:8443/login
echo "remote start drop-in: $([ -f "$DROPIN" ] && echo ON || echo off)"
