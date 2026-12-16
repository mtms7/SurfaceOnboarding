#!/bin/sh
# REVIEW ARTIFACT - Step 37D (operator-run on the VM as root, in an interactive terminal; owner decision 2026-12-16):
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh prepare        store folder + key (nothing visible changes)
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh account init-superadmin --username mmachados
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh account add-user --username omri.haring --role viewer
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh account status | reset-password|disable|enable|remove --username X
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh on             THE SWITCH: dashboard sign-in on the VM
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh off            undo `on` exactly (backups restored)
#   sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh status
# Passwords are typed only at the hidden prompts of tools/dashboard_accounts.py (never on the command line, never shown,
# only salted scrypt hashes inside the AES-256-GCM store). `on` changes exactly two things: a systemd drop-in for the
# dashboard (3 variables) and the LAN nginx site (basic auth -> dashboard sign-in, Origin/Referer translation for its own
# address only). The VPN allow-list, certificate, tunnel site, users.txt, htpasswd, marker and firewall are not touched.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
OPT=/opt/surface-onboarding
PY=$OPT/runtime/python-3.12.14/bin/python3.12
RUNAS=surface-onboarding
UNIT=surface-onboarding-dashboard
STORE=/var/lib/surface-onboarding/accounts
KEY=/etc/surface-onboarding/accounts.key
DROPIN_DIR=/etc/systemd/system/$UNIT.service.d
DROPIN=$DROPIN_DIR/local-accounts.conf
SITE=/etc/nginx/sites-available/surface-onboarding-lan.conf
BACKUP=/etc/nginx/sites-available/surface-onboarding-lan.conf.basic-auth-step37d
UP=/tmp/r46-upload
OLD_TPL=$UP/nginx-surface-onboarding-lan.conf.template
NEW_TPL=$UP/nginx-surface-onboarding-lan-accounts.conf.template
VMIP=172.26.37.20

accounts_cli() {
  case "${1:-}" in init-superadmin|add-user|reset-password)
    [ -t 0 ] || { echo "needs an interactive terminal (password prompt): use ssh -t"; exit 1; };; esac
  [ -f "$OPT/app/tools/dashboard_accounts.py" ] || { echo "the active release has no dashboard_accounts.py: activate r46 first"; exit 1; }
  grep -q "add-user" "$OPT/app/tools/dashboard_accounts.py" || { echo "the active release is older than r46: activate r46 first"; exit 1; }
  cd /
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 SURFACE_DASHBOARD_ACCOUNTS_DIR="$STORE" SURFACE_DASHBOARD_ACCOUNTS_KEY="$KEY" \
    "$PY" "$OPT/app/tools/dashboard_accounts.py" --dir "$STORE" --key "$KEY" "$@"
}

checks() {
  echo "-- checks (status codes only):"
  curl -sk -m 10 -o /dev/null -w "tunnel GET /login -> %{http_code}\n" https://localhost:8443/login
  curl -sk -m 10 -o /dev/null -w "tunnel GET / -> %{http_code}\n" https://localhost:8443/
  curl -s  -m 10 -o /dev/null -w "direct dashboard without secret -> %{http_code} (expect 403)\n" http://127.0.0.1:8000/login
  curl -sk -m 10 -o /dev/null -w "LAN path from the VM itself (outside the allowed range) -> %{http_code} (expect 403)\n" https://$VMIP:8443/
}

case "${1:-}" in
prepare)
  echo "== prepare: store folder and key (no service or site change) =="
  [ -x "$PY" ] || { echo "managed python missing: stop here"; exit 1; }
  sudo -u "$RUNAS" "$PY" -c 'import cryptography' 2>/dev/null || { echo "cryptography missing: run step 37A first"; exit 1; }
  install -d -o "$RUNAS" -g "$RUNAS" -m 0700 "$STORE"
  if [ -e "$KEY" ]; then
    echo "key already exists: kept"
  else
    umask 077
    head -c 32 /dev/urandom > "$KEY.new"
    [ "$(wc -c < "$KEY.new")" -eq 32 ] || { rm -f "$KEY.new"; echo "key generation failed: stop here"; exit 1; }
    chown root:"$RUNAS" "$KEY.new"; chmod 0440 "$KEY.new"; mv "$KEY.new" "$KEY"
    echo "key created (32 random bytes, 0440 root:$RUNAS; never printed)"
  fi
  ls -ld "$STORE"; ls -l "$KEY"
  echo "back up $KEY and $STORE together (without the key the accounts cannot be read)"
  echo "next: ... account init-superadmin --username mmachados"
  exit 0;;
account)
  shift
  [ -d "$STORE" ] && [ -f "$KEY" ] || { echo "run prepare first"; exit 1; }
  accounts_cli "$@"; exit $?;;
status)
  echo "app -> $(readlink "$OPT/app" || echo not-a-symlink)"
  systemctl is-active $UNIT nginx || true
  [ -f "$DROPIN" ] && { echo "switch: ON"; cat "$DROPIN"; } || echo "switch: OFF (no drop-in)"
  grep -q "auth_basic " "$SITE" 2>/dev/null && echo "LAN site: basic auth" || echo "LAN site: dashboard sign-in (or missing)"
  [ -d "$STORE" ] && [ -f "$KEY" ] && accounts_cli status || echo "store: not readable"
  exit 0;;
on)
  echo "== on: 1. preconditions =="
  [ -f "$OPT/app/integration/tests/test_vm_local_accounts_2026_12_16.py" ] || { echo "the active release is not r46: run step 37C first"; exit 1; }
  [ -d "$STORE" ] && [ -f "$KEY" ] || { echo "run prepare first"; exit 1; }
  [ ! -f "$DROPIN" ] || { echo "already ON ($DROPIN exists)"; exit 1; }
  [ -f "$OLD_TPL" ] && [ -f "$NEW_TPL" ] || { echo "upload both LAN templates to $UP first"; exit 1; }
  [ -f "$SITE" ] || { echo "$SITE missing (step 16B not installed): stop here"; exit 1; }
  [ ! -e "$BACKUP" ] || { echo "$BACKUP already exists: stop here (a previous on/off did not finish)"; exit 1; }
  SUPER=$(cd / && sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" "$OPT/app/tools/dashboard_accounts.py" --dir "$STORE" --key "$KEY" status | grep -c "  superadmin" || true)
  [ "$SUPER" = 1 ] || { echo "no super admin in the store: run 'account init-superadmin --username mmachados' first"; exit 1; }
  echo "accounts:"; cd / && sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" "$OPT/app/tools/dashboard_accounts.py" --dir "$STORE" --key "$KEY" status
  echo "-- the live LAN site must equal the step 16B template (only reviewed differences are replaced):"
  if ! diff -u "$OLD_TPL" "$SITE"; then echo "the live LAN site differs from the reviewed template: stop here (paste the diff to Claude)"; exit 1; fi
  echo identical

  echo "== on: 2. dashboard drop-in (3 variables, no secret) =="
  install -d -m 0755 "$DROPIN_DIR"
  cat > "$DROPIN" <<EOF
# Step 37D (owner decision 2026-12-16): VM sign-in with local dashboard accounts. Remove with: _step37d ... off
[Service]
Environment=SURFACE_ONBOARDING_VM_LOCAL_ACCOUNTS=1
Environment=SURFACE_DASHBOARD_ACCOUNTS_DIR=$STORE
Environment=SURFACE_DASHBOARD_ACCOUNTS_KEY=$KEY
EOF
  chmod 0644 "$DROPIN"; cat "$DROPIN"

  echo "== on: 3. LAN site: basic auth -> dashboard sign-in (backup kept) =="
  cp -p "$SITE" "$BACKUP"
  install -o root -g root -m 0644 "$NEW_TPL" "$SITE"
  if ! nginx -t; then
    cp -p "$BACKUP" "$SITE"; rm -f "$BACKUP" "$DROPIN"; echo "nginx -t failed: site and drop-in restored, nothing reloaded"; exit 1
  fi

  echo "== on: 4. apply (dashboard restart, nginx reload) =="
  systemctl daemon-reload
  systemctl restart $UNIT
  sleep 3
  if ! systemctl is-active --quiet $UNIT; then
    journalctl -u $UNIT -n 25 --no-pager
    echo "dashboard did not start: run: sudo sh $UP/_step37d_vm_local_accounts.sh off"; exit 1
  fi
  systemctl reload nginx
  sleep 1
  checks
  echo "expect: tunnel /login 200 (the sign-in form), tunnel / 303 (to /login), direct 403, LAN-from-VM 403"
  echo "browser on the VPN: https://$VMIP:8443/  -> sign-in form (accept the certificate warning)"
  echo "undo: sudo sh $UP/_step37d_vm_local_accounts.sh off"
  exit 0;;
off)
  echo "== off: restore the basic-auth LAN site and remove the drop-in =="
  [ -f "$DROPIN" ] || [ -f "$BACKUP" ] || { echo "already OFF"; exit 0; }
  if [ -f "$BACKUP" ]; then
    cp -p "$BACKUP" "$SITE"
    nginx -t || { echo "nginx -t failed after restoring the backup: stop here (tell Claude)"; exit 1; }
  fi
  rm -f "$DROPIN"
  systemctl daemon-reload
  systemctl restart $UNIT
  sleep 3
  systemctl is-active $UNIT || { journalctl -u $UNIT -n 25 --no-pager; exit 1; }
  systemctl reload nginx
  [ -f "$BACKUP" ] && rm -f "$BACKUP"
  checks
  echo "expect: tunnel / 200 again (proxy identity), direct 4xx. The store and key are kept (delete only with your go)."
  exit 0;;
*)
  sed -n 2,13p "$0"; exit 1;;
esac
