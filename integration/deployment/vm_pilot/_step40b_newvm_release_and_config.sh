#!/bin/sh
# REVIEW ARTIFACT - Step 40B = N6+N7 (operator-run on the NEW VM surface-oi-01 as root), one sub-step per go:
#   sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh stage      release r47 -> app (full suite, both guards)
#   sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh config     secrets, cert, nginx sites, units (nothing started)
#   sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh account <dashboard_accounts.py arguments>   (hidden prompts)
#   sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh start      dashboard + nginx + health timer on, checks
#   sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh stop       everything this step started off again
#   sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh check      read-only state
# Same setup as the old VM (inventory step 39A, 2026-12-16) without any "workato" name:
#   - the r47 build the old VM runs (surface-onboarding-r47-120c313.tar.gz, SHA-256 below), in app-r47-120c313;
#   - FRESH proxy secret and accounts key (never printed); snapshot.key COPIED from the PC (the PC signs the pushes with
#     it), uploaded to the admin's home and moved here; a self-signed TLS certificate for localhost and 192.168.35.200;
#   - nginx: loopback tunnel site (127.0.0.1:8443) + VPN site with dashboard sign-in (192.168.35.200:8443),
#     allow-list 10.213.213.0/24 (the FortiClient range on the old VM), no basic auth;
#   - dashboard unit (read-only VM mode) + self-heal + local-accounts drop-ins; health check every 2 minutes.
# NOT here (cutover N9, separate go): Salesforce sign-in programs and the 10-minute refresh, the PC clone/records push
# gate, the PC tunnel key. Until then the new dashboard has no snapshot to show (it says so); the old VM keeps serving.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
OPT=/opt/surface-onboarding
ETC=/etc/surface-onboarding
STATE=/var/lib/surface-onboarding
UP=/tmp/newvm-upload
ADMIN_HOME=/home/surface-oi
RUNAS=surface-onboarding
PY=$OPT/runtime/python-3.12.14/bin/python3.12
NAME=surface-onboarding-r47-120c313.tar.gz
EXPECTED=D79717F047233DE922F8E6AA77DE2D46F59E766401EFE208A7D127A41577EC2A
REL=$OPT/app-r47-120c313
INC=$OPT/incoming-r47-120c313
VMIP=192.168.35.200
OWNER=milton.stevenson@pentera.io
LAN_RANGE=10.213.213.0/24
UNIT=surface-onboarding-dashboard
UNITF=/etc/systemd/system/$UNIT.service
DROP=/etc/systemd/system/$UNIT.service.d
NGX_DROP=/etc/systemd/system/nginx.service.d
TLS=/etc/nginx/surface-onboarding/tls
STORE=$STATE/accounts
KEY=$ETC/accounts.key
T=$OPT/app/integration/deployment/vm_pilot

checks() {
  echo "-- checks (status codes only):"
  curl -sk -m 10 -o /dev/null -w "tunnel GET /login -> %{http_code} (expect 200)\n" https://localhost:8443/login
  curl -sk -m 10 -o /dev/null -w "tunnel GET / -> %{http_code} (expect 303 to /login)\n" https://localhost:8443/
  curl -s  -m 10 -o /dev/null -w "direct dashboard without secret -> %{http_code} (expect 403)\n" http://127.0.0.1:8000/login
  curl -sk -m 10 -o /dev/null -w "VPN site from the VM itself (outside the allowed range) -> %{http_code} (expect 403)\n" https://$VMIP:8443/login
  curl -sk -m 10 -o /dev/null -w "tunnel POST /attended/validate -> %{http_code} (expect 303 to /login, nothing done)\n" \
    -X POST -H "Origin: https://localhost:8443" https://localhost:8443/attended/validate
}

accounts_cli() {
  cd /
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" "$OPT/app/tools/dashboard_accounts.py" --dir "$STORE" --key "$KEY" "$@"
}

state() {
  echo "app -> $(readlink "$OPT/app" 2>/dev/null || echo missing)"
  echo "units: dashboard=$(systemctl is-active $UNIT 2>/dev/null || true)/$(systemctl is-enabled $UNIT 2>/dev/null || true)" \
       "nginx=$(systemctl is-active nginx 2>/dev/null || true)/$(systemctl is-enabled nginx 2>/dev/null || true)" \
       "health=$(systemctl is-active surface-onboarding-health.timer 2>/dev/null || true)"
  ls -l "$ETC" 2>/dev/null | sed 1d
  ls -l /etc/nginx/sites-enabled 2>/dev/null | sed 1d
  [ -f "$TLS/surface-onboarding.crt" ] && openssl x509 -in "$TLS/surface-onboarding.crt" -noout -ext subjectAltName -enddate | tr -s ' ' || true
  [ -d "$STORE" ] && [ -f "$KEY" ] && [ -f "$OPT/app/tools/dashboard_accounts.py" ] && accounts_cli status || echo "accounts: none yet"
  ss -ltn | grep -E ':8000|:8443' || echo "listeners: none on 8000/8443"
}

case "${1:-}" in
check) state; exit 0;;

stage)
  echo "== stage 1. preconditions =="
  [ -x "$PY" ] && sudo -u "$RUNAS" "$PY" -c 'import cryptography' || { echo "base (step 40A) not complete: stop here"; exit 1; }
  [ -f "$UP/$NAME" ] && [ -f "$UP/$NAME.sha256" ] || { echo "missing $UP/$NAME (+ .sha256)"; exit 1; }
  [ ! -e "$REL" ] && [ ! -e "$INC" ] || { echo "$REL or $INC already exists: stop here"; exit 1; }
  echo "== stage 2. verify SHA-256 =="
  ACTUAL=$(sha256sum "$UP/$NAME" | cut -d' ' -f1 | tr a-f A-F)
  SIDECAR=$(cut -d' ' -f1 "$UP/$NAME.sha256")
  echo "expected $EXPECTED"; echo "actual   $ACTUAL"; echo "sidecar  $SIDECAR"
  [ "$ACTUAL" = "$EXPECTED" ] && [ "$SIDECAR" = "$EXPECTED" ] || { echo "CHECKSUM MISMATCH: stop here"; exit 1; }
  echo OK
  echo "== stage 3. member paths, unpack as $RUNAS into $REL =="
  install -d -o "$RUNAS" -g "$RUNAS" -m 0750 "$INC" "$REL"
  install -o "$RUNAS" -g "$RUNAS" -m 0640 "$UP/$NAME" "$UP/$NAME.sha256" "$INC/"
  tar -tzf "$INC/$NAME" | grep -E '(^/|(^|/)\.\.(/|$))' && { echo "unsafe member path: stop here"; exit 1; } || echo "no absolute or .. paths"
  echo "members: $(tar -tzf "$INC/$NAME" | wc -l)"
  sudo -u "$RUNAS" tar -xzf "$INC/$NAME" -C "$REL" --no-same-owner
  if grep -rIl "$(printf '\r')" "$REL" --include='*.py' --include='*.sh' --include='*.md' --include='*.template' --include='*.txt'; then
    echo "CR bytes found: stop here"; exit 1; fi
  echo "no CR bytes"
  echo "== stage 4. full suite and both guards (as $RUNAS, nothing started) =="
  cd "$REL"
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 HOME=/nonexistent "$PY" -m unittest discover -s integration/tests -t . > /tmp/newvm-suite.txt 2>&1 || true
  grep -E '^(Ran |OK|FAILED)' /tmp/newvm-suite.txt || tail -5 /tmp/newvm-suite.txt
  grep -q '^OK' /tmp/newvm-suite.txt || { echo "suite not OK (full output: /tmp/newvm-suite.txt): stop here"; exit 1; }
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest integration.tests.test_vm_local_accounts_2026_12_16 2>&1 | tail -3
  sudo -u "$RUNAS" "$PY" tools/check_integration_artifacts.py
  sudo -u "$RUNAS" "$PY" tools/check_integration_offline_boundary.py
  echo "== stage 5. app -> $REL (nothing is running yet) =="
  ln -sfn "$REL" "$OPT/app.new" && mv -T "$OPT/app.new" "$OPT/app"
  ls -ld "$OPT/app"
  echo "staged. next: sudo sh $UP/_step40b_newvm_release_and_config.sh config";;

config)
  echo "== config 1. preconditions =="
  [ -d "$OPT/app/integration" ] || { echo "app missing: run stage first"; exit 1; }
  for f in nginx-surface-onboarding-tunnel.conf.template nginx-surface-onboarding-lan-accounts.conf.template surface-onboarding-dashboard.service.template; do
    [ -f "$T/$f" ] || { echo "missing $T/$f: stop here"; exit 1; }; done
  [ -f "$ADMIN_HOME/snapshot.key" ] || [ -f "$ETC/snapshot.key" ] || { echo "upload the PC's snapshot.key to $ADMIN_HOME first: stop here"; exit 1; }
  ! systemctl is-active --quiet $UNIT || { echo "dashboard already running: stop it first (stop)"; exit 1; }
  echo ok

  echo "== config 2. secrets (values never printed) =="
  umask 0137
  [ -e "$ETC/proxy-secret" ] || openssl rand -hex 32 > "$ETC/proxy-secret"
  chown root:"$RUNAS" "$ETC/proxy-secret"; chmod 0640 "$ETC/proxy-secret"
  printf 'set $surface_proxy_secret "%s";\n' "$(cat "$ETC/proxy-secret")" > /etc/nginx/surface-onboarding-proxy-secret.conf
  chown root:www-data /etc/nginx/surface-onboarding-proxy-secret.conf; chmod 0640 /etc/nginx/surface-onboarding-proxy-secret.conf
  if [ -f "$ADMIN_HOME/snapshot.key" ]; then
    [ -e "$ETC/snapshot.key" ] && { echo "$ETC/snapshot.key already exists and a new upload is in $ADMIN_HOME: stop here"; exit 1; }
    [ "$(wc -c < "$ADMIN_HOME/snapshot.key")" -ge 32 ] || { echo "uploaded snapshot.key is too short: stop here"; exit 1; }
    install -o root -g "$RUNAS" -m 0640 "$ADMIN_HOME/snapshot.key" "$ETC/snapshot.key"
    rm -f "$ADMIN_HOME/snapshot.key"
  fi
  cd / && sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$OPT/app" "$PY" -c \
    "import sys; from integration.onboarding import vm_snapshot as v; v.load_key('$ETC/snapshot.key'); print('snapshot.key loads')" 2>&1 \
    || echo "note: could not load snapshot.key with vm_snapshot.load_key (check the module path)"
  if [ ! -e "$KEY" ]; then
    umask 077; head -c 32 /dev/urandom > "$KEY.new"
    [ "$(wc -c < "$KEY.new")" -eq 32 ] || { rm -f "$KEY.new"; echo "accounts key generation failed"; exit 1; }
    chown root:"$RUNAS" "$KEY.new"; chmod 0440 "$KEY.new"; mv "$KEY.new" "$KEY"
  fi
  install -d -o "$RUNAS" -g "$RUNAS" -m 0700 "$STORE"
  umask 0027
  [ -e "$ETC/users.txt" ] || echo "$OWNER" > "$ETC/users.txt"
  chown root:"$RUNAS" "$ETC/users.txt"; chmod 0640 "$ETC/users.txt"
  [ -e "$ETC/approved-web-identity" ] || : > "$ETC/approved-web-identity"
  chown root:"$RUNAS" "$ETC/approved-web-identity"; chmod 0640 "$ETC/approved-web-identity"
  umask 0022

  echo "== config 3. TLS certificate (self-signed, 365 days; SAN localhost, 127.0.0.1, $VMIP) =="
  install -d -m 0750 -o root -g www-data "$TLS"
  if [ ! -e "$TLS/surface-onboarding.crt" ]; then
    openssl req -x509 -newkey rsa:3072 -sha256 -days 365 -nodes -subj "/CN=localhost/O=Surface onboarding" \
      -addext "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:$VMIP" \
      -keyout "$TLS/surface-onboarding.key" -out "$TLS/surface-onboarding.crt" 2>/dev/null
  fi
  chown root:www-data "$TLS/surface-onboarding.key" "$TLS/surface-onboarding.crt"
  chmod 0640 "$TLS/surface-onboarding.key"; chmod 0644 "$TLS/surface-onboarding.crt"
  openssl x509 -in "$TLS/surface-onboarding.crt" -noout -ext subjectAltName -enddate -fingerprint -sha256

  echo "== config 4. nginx sites (tunnel + VPN sign-in) and allow-list =="
  sed "s#<OWNER_EMAIL>#$OWNER#" "$T/nginx-surface-onboarding-tunnel.conf.template" > /etc/nginx/sites-available/surface-onboarding-tunnel.conf
  sed -e 's#172\\\.26\\\.37\\\.20#192\\.168\\.35\\.200#g' -e "s#172\.26\.37\.20#$VMIP#g" \
    "$T/nginx-surface-onboarding-lan-accounts.conf.template" > /etc/nginx/sites-available/surface-onboarding-lan.conf
  chmod 0644 /etc/nginx/sites-available/surface-onboarding-*.conf
  ! grep -n -e '<OWNER_EMAIL>' -e '172' /etc/nginx/sites-available/surface-onboarding-*.conf || { echo "placeholder or old address left: stop here"; exit 1; }
  grep -n "listen\|server_name\|\"https://\|~^https" /etc/nginx/sites-available/surface-onboarding-lan.conf
  printf 'allow %s;\ndeny all;\n' "$LAN_RANGE" > /etc/nginx/surface-onboarding/lan-allow.conf
  chmod 0644 /etc/nginx/surface-onboarding/lan-allow.conf; cat /etc/nginx/surface-onboarding/lan-allow.conf
  rm -f /etc/nginx/sites-enabled/default
  ln -sfn /etc/nginx/sites-available/surface-onboarding-tunnel.conf /etc/nginx/sites-enabled/surface-onboarding-tunnel.conf
  ln -sfn /etc/nginx/sites-available/surface-onboarding-lan.conf /etc/nginx/sites-enabled/surface-onboarding-lan.conf
  nginx -t

  echo "== config 5. dashboard unit, drop-ins, health check (installed, NOT started) =="
  sed 's#^Environment=SURFACE_ONBOARDING_PUBLIC_ORIGIN=.*#Environment=SURFACE_ONBOARDING_PUBLIC_ORIGIN=https://localhost:8443#' \
    "$T/surface-onboarding-dashboard.service.template" > "$UNITF"
  chmod 0644 "$UNITF"
  install -d -m 0755 "$DROP" "$NGX_DROP"
  for d in "$DROP" "$NGX_DROP"; do
    printf '[Unit]\nStartLimitIntervalSec=0\n\n[Service]\nRestart=always\nRestartSec=5\n' > "$d/10-self-heal.conf"; chmod 0644 "$d/10-self-heal.conf"
  done
  printf '[Service]\nEnvironment=SURFACE_ONBOARDING_VM_LOCAL_ACCOUNTS=1\nEnvironment=SURFACE_DASHBOARD_ACCOUNTS_DIR=%s\nEnvironment=SURFACE_DASHBOARD_ACCOUNTS_KEY=%s\n' \
    "$STORE" "$KEY" > "$DROP/local-accounts.conf"; chmod 0644 "$DROP/local-accounts.conf"
  install -d -o root -g root -m 0755 "$OPT/ops"
  cat > "$OPT/ops/pilot_health.sh" <<'EOF'
#!/bin/sh
# Restart the dashboard (then nginx) if https://localhost:8443/ does not answer. Status codes only, no secret.
code=$(curl -sk -m 10 -o /dev/null -w '%{http_code}' https://localhost:8443/ 2>/dev/null || true)
case "$code" in
  2??|3??|4??) exit 0;;
esac
logger -t surface-onboarding-health "GET / -> ${code:-none}: restarting dashboard"
systemctl restart surface-onboarding-dashboard
sleep 8
code=$(curl -sk -m 10 -o /dev/null -w '%{http_code}' https://localhost:8443/ 2>/dev/null || true)
case "$code" in
  2??|3??|4??) logger -t surface-onboarding-health "recovered after dashboard restart ($code)"; exit 0;;
esac
logger -t surface-onboarding-health "still ${code:-none}: restarting nginx"
systemctl restart nginx
sleep 3
code=$(curl -sk -m 10 -o /dev/null -w '%{http_code}' https://localhost:8443/ 2>/dev/null || true)
logger -t surface-onboarding-health "after nginx restart: ${code:-none}"
EOF
  chmod 0755 "$OPT/ops/pilot_health.sh"
  printf '[Unit]\nDescription=Surface onboarding health check (restarts the dashboard if it does not answer)\nAfter=surface-onboarding-dashboard.service nginx.service\n\n[Service]\nType=oneshot\nExecStart=%s/ops/pilot_health.sh\nNoNewPrivileges=yes\nPrivateTmp=yes\nProtectHome=yes\n' \
    "$OPT" > /etc/systemd/system/surface-onboarding-health.service
  printf '[Unit]\nDescription=Surface onboarding health check every 2 minutes\n\n[Timer]\nOnBootSec=3min\nOnUnitActiveSec=2min\nAccuracySec=15s\n\n[Install]\nWantedBy=timers.target\n' \
    > /etc/systemd/system/surface-onboarding-health.timer
  chmod 0644 /etc/systemd/system/surface-onboarding-health.service /etc/systemd/system/surface-onboarding-health.timer
  systemctl daemon-reload
  systemd-analyze verify "$UNITF" /etc/systemd/system/surface-onboarding-health.service 2>&1 | grep -v -i "REVIEW ARTIFACT" || true
  state
  echo "configured; nothing started. next: create the accounts (account init-superadmin ...), then start";;

account)
  shift
  [ -d "$STORE" ] && [ -f "$KEY" ] || { echo "run config first"; exit 1; }
  case "${1:-}" in init-superadmin|add-user|reset-password) [ -t 0 ] || { echo "needs ssh -t (hidden password prompt)"; exit 1; };; esac
  accounts_cli "$@";;

start)
  echo "== start 1. preconditions =="
  [ -f "$UNITF" ] && [ -f "$DROP/local-accounts.conf" ] || { echo "run config first"; exit 1; }
  [ "$(accounts_cli status | grep -c '  superadmin' || true)" = 1 ] || { echo "no super admin yet: run account init-superadmin first"; exit 1; }
  nginx -t
  echo "== start 2. dashboard, nginx, health timer (on now and at boot) =="
  systemctl enable --now $UNIT
  sleep 3
  systemctl is-active --quiet $UNIT || { journalctl -u $UNIT -n 30 --no-pager; echo "dashboard did not start: run stop"; exit 1; }
  systemctl enable nginx; systemctl restart nginx
  systemctl enable --now surface-onboarding-health.timer
  sleep 2
  ss -ltn | grep -E ':8000|:8443'
  checks
  echo "from the PC on the VPN: https://$VMIP:8443/ (certificate warning: the self-signed one above). Undo: stop";;

stop)
  systemctl disable --now surface-onboarding-health.timer $UNIT nginx 2>/dev/null || true
  state;;

*) sed -n 2,8p "$0"; exit 1;;
esac
