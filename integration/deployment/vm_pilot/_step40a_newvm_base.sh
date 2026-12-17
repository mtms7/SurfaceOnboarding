#!/bin/sh
# REVIEW ARTIFACT - Step 40A = N5 (operator-run on the NEW VM surface-oi-01 as root):
#   sudo sh /tmp/newvm-upload/_step40a_newvm_base.sh            build the base (idempotent: finished parts are skipped)
#   sudo sh /tmp/newvm-upload/_step40a_newvm_base.sh check      read-only state
#   sudo sh /tmp/newvm-upload/_step40a_newvm_base.sh bg         same build as a background unit (survives a dropped SSH
#                                                               connection; log /var/log/surface-newvm-n5.log, followed here)
# Base layer of the new VM, the same layout as the old VM without any "workato" name (owner decisions 2026-12-16):
#   - apt: nginx (left STOPPED and DISABLED, default site removed) and the Python build dependencies;
#   - service user `surface-onboarding` (no login) and the folders /opt/surface-onboarding, /etc/surface-onboarding,
#     /var/lib/surface-onboarding;
#   - Python 3.12.14 compiled from the python.org source (SHA-256 published on python.org) into
#     /opt/surface-onboarding/runtime/python-3.12.14, then cryptography 46.0.7 + cffi 2.1.1 + pycparser 3.12 from the
#     uploaded wheels (pip --no-index --require-hashes, as step 37A);
#   - Salesforce CLI 2.162.7 (SHA-256 from Salesforce's build manifest) into /opt/surface-onboarding/sf-cli.
# Creates NO secret, site, unit, release, account or marker; starts nothing. Next: step 40B (secrets and nginx sites).
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
OPT=/opt/surface-onboarding
RT=$OPT/runtime/python-3.12.14
PY=$RT/bin/python3.12
SFDIR=$OPT/sf-cli
UP=/tmp/newvm-upload
RUNAS=surface-onboarding
BUILD=/root/surface-build
PY_URL=https://www.python.org/ftp/python/3.12.14/Python-3.12.14.tar.xz
PY_SHA=5C8462AF5790BAF43A321A1559DBE0DB06D1BE4300FB85FB53C40060668E548A
SF_URL=https://developer.salesforce.com/media/salesforce-cli/sf/versions/2.162.7/fae5504/sf-v2.162.7-fae5504-linux-x64.tar.xz
SF_SHA=D61CE56DBF1DEA404E79C0EF6D30443CB83D2641BAC7F06F62C73D536EEB78BA

state() {
  echo "-- state"
  echo "host: $(hostname)  $(grep PRETTY /etc/os-release | cut -d= -f2)"
  echo "nginx: installed=$(command -v nginx >/dev/null && echo yes || echo no) enabled=$(systemctl is-enabled nginx 2>/dev/null || true) active=$(systemctl is-active nginx 2>/dev/null || true)"
  echo "service user: $(getent passwd $RUNAS | cut -d: -f1,7 || echo missing)"
  ls -ld "$OPT" /etc/surface-onboarding /var/lib/surface-onboarding 2>/dev/null || true
  [ -x "$PY" ] && "$PY" -V || echo "python: missing"
  [ -x "$PY" ] && sudo -u $RUNAS "$PY" -c 'import ssl, sqlite3, ctypes, lzma, bz2, zlib, cryptography; print("modules ok; openssl", ssl.OPENSSL_VERSION, "; cryptography", cryptography.__version__)' 2>&1 || true
  [ -x "$SFDIR/bin/sf" ] && sudo -u $RUNAS env HOME=/tmp SF_DISABLE_TELEMETRY=true SF_AUTOUPDATE_DISABLE=true SF_SKIP_NEW_VERSION_CHECK=true "$SFDIR/bin/sf" --version 2>/dev/null | head -1 || echo "sf cli: missing"
  if grep -rqi workato /etc/passwd /etc/group /etc/systemd /etc/sudoers.d 2>/dev/null; then echo "WARNING: the word workato appears in system config"; else echo "no workato names in users, groups, units or sudoers"; fi
}

fetch() {  # fetch URL FILE SHA: download over HTTPS only and refuse on a hash mismatch (nothing is run before the check)
  curl -fSL --proto '=https' --tlsv1.2 --connect-timeout 20 --max-time 900 --max-filesize 600000000 -o "$2" "$1"
  ACTUAL=$(sha256sum "$2" | cut -d' ' -f1 | tr a-f A-F)
  echo "expected $3"; echo "actual   $ACTUAL"
  [ "$ACTUAL" = "$3" ] || { rm -f "$2"; echo "HASH MISMATCH: deleted; stop here"; exit 1; }
  tar -tJf "$2" | grep -E '(^/|(^|/)\.\.(/|$))' && { echo "unsafe member path: stop here"; exit 1; } || true
}

LOG=/var/log/surface-newvm-n5.log
case "${1:-}" in
check) state; exit 0;;
bg)
  # 2026-12-16: the first run lost its SSH connection during apt (client_loop: Connection reset) and stopped with it.
  if systemctl is-active --quiet surface-newvm-n5; then echo "already running: following the log"; else
    if pgrep -f "_step40a_newvm_base.sh( run)?$" >/dev/null; then echo "another run is still active: stop here"; exit 1; fi
    systemctl reset-failed surface-newvm-n5 2>/dev/null || true
    systemd-run --unit=surface-newvm-n5 --collect -p StandardOutput=truncate:$LOG -p StandardError=inherit /bin/sh "$0" run
  fi
  sleep 1
  PID=$(systemctl show -p MainPID --value surface-newvm-n5 2>/dev/null || echo 0)
  if [ "${PID:-0}" -gt 0 ]; then tail -n +1 -f --pid="$PID" "$LOG"; else cat "$LOG"; fi
  echo "-- the background run has ended (log: $LOG). Re-check any time with: check"
  exit 0;;
run|"") ;;
*) echo "usage: sh _step40a_newvm_base.sh [check|bg]"; exit 1;;
esac

echo "== 1. apt: nginx and build dependencies =="
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
dpkg --configure -a
apt-get update -q
apt-get install -y -q nginx build-essential pkg-config libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev \
  libffi-dev liblzma-dev uuid-dev libgdbm-dev libncurses-dev xz-utils curl ca-certificates
systemctl disable --now nginx
rm -f /etc/nginx/sites-enabled/default
echo "nginx installed, stopped and disabled; default site removed"

echo "== 2. service user and folders =="
getent group $RUNAS >/dev/null || groupadd --system $RUNAS
getent passwd $RUNAS >/dev/null || useradd --system --gid $RUNAS --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin $RUNAS
install -d -o root -g root -m 0755 "$OPT" "$OPT/runtime" "$OPT/ops"
install -d -o root -g $RUNAS -m 0750 /etc/surface-onboarding
install -d -o $RUNAS -g $RUNAS -m 0750 /var/lib/surface-onboarding
install -d -o root -g root -m 0700 "$BUILD"
getent passwd $RUNAS

echo "== 3. Python 3.12.14 from source =="
if [ -x "$PY" ]; then echo "already built: $("$PY" -V)"; else
  fetch "$PY_URL" "$BUILD/Python-3.12.14.tar.xz" "$PY_SHA"
  rm -rf "$BUILD/Python-3.12.14"; tar -xJf "$BUILD/Python-3.12.14.tar.xz" -C "$BUILD" --no-same-owner
  cd "$BUILD/Python-3.12.14"
  ./configure --prefix="$RT" --with-ensurepip=install >"$BUILD/configure.log" 2>&1 || { tail -20 "$BUILD/configure.log"; exit 1; }
  echo "compiling (about 5-10 minutes on 2 vCPU)..."
  make -j"$(nproc)" >"$BUILD/make.log" 2>&1 || { tail -30 "$BUILD/make.log"; exit 1; }
  grep -A8 "necessary bits to build these optional modules were not found" "$BUILD/make.log" || echo "all optional modules built"
  make install >"$BUILD/install.log" 2>&1 || { tail -20 "$BUILD/install.log"; exit 1; }
  chown -R root:root "$RT"; chmod -R go-w "$RT"
  cd /
  "$PY" -V
fi

echo "== 4. cryptography from the uploaded wheels (offline, hash-checked) =="
if sudo -u $RUNAS "$PY" -c 'import cryptography' 2>/dev/null; then echo "already present"; else
  [ -f "$UP/wheels-requirements.txt" ] && ls "$UP"/wheels/*.whl >/dev/null || { echo "missing $UP/wheels or wheels-requirements.txt: stop here"; exit 1; }
  for f in "$UP"/wheels/*; do case "$f" in *.whl) ;; *) echo "not a wheel: $f: stop here"; exit 1;; esac; done
  "$PY" -m pip install --no-index --find-links "$UP/wheels" --only-binary=:all: --require-hashes --root-user-action=ignore \
    -r "$UP/wheels-requirements.txt"
  chmod -R go-w "$RT"
fi
echo "-- AES-GCM round trip as the service user under the dashboard unit's hardening:"
systemd-run --wait --pipe --quiet --uid=$RUNAS --gid=$RUNAS -p MemoryDenyWriteExecute=yes -p ProtectSystem=strict \
  -p NoNewPrivileges=yes -p PrivateTmp=yes "$PY" -c \
  'import os; from cryptography.hazmat.primitives.ciphers.aead import AESGCM; k=AESGCM.generate_key(256); n=os.urandom(12); a=AESGCM(k); assert a.decrypt(n, a.encrypt(n, b"x", b"ad"), b"ad")==b"x"; print("AES-GCM OK")'

echo "== 5. Salesforce CLI 2.162.7 =="
if [ -x "$SFDIR/bin/sf" ]; then echo "already installed"; else
  fetch "$SF_URL" "$BUILD/sf-linux-x64.tar.xz" "$SF_SHA"
  install -d -o root -g root -m 0755 "$SFDIR"
  tar -xJf "$BUILD/sf-linux-x64.tar.xz" -C "$SFDIR" --strip-components 1 --no-same-owner
  chown -R root:root "$SFDIR"; chmod -R go-w "$SFDIR"
fi

echo "== 6. result =="
state
echo "base done; nothing started, no secret created. Next: step 40B."
