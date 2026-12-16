#!/bin/sh
# REVIEW ARTIFACT - Step 37A (operator-run on the VM as root): sudo sh /tmp/r46-upload/_step37a_vm_python_cryptography.sh [check|rollback]
# Installs the `cryptography` package (needed by the dashboard's encrypted account store, owner decision 2026-12-16) into
# the managed Python 3.12 runtime, OFFLINE, from the wheels the owner downloaded from PyPI on the PC, with pip checking
# every wheel against the SHA-256 in wheels-requirements.txt (--require-hashes). No internet access, no apt, no other
# package. Does NOT touch the app, the dashboard, nginx, /etc/surface-onboarding or any external system.
#   check     only reports whether the runtime can import cryptography (and AES-GCM works under the service's hardening)
#   rollback  uninstalls exactly the packages this step installed (recorded in /opt/surface-onboarding/runtime/.step37a-installed)
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
PY=/opt/surface-onboarding/runtime/python-3.12.14/bin/python3.12
UP=/tmp/r46-upload
WHEELS=$UP/wheels
REQ=$UP/wheels-requirements.txt
RECORD=/opt/surface-onboarding/runtime/.step37a-installed
RUNAS=surface-onboarding
[ -x "$PY" ] || { echo "managed python not found at $PY: stop here"; exit 1; }

probe() {
  echo "-- import as $RUNAS:"
  sudo -u "$RUNAS" env PYTHONDONTWRITEBYTECODE=1 "$PY" -c 'import cryptography; print("cryptography", cryptography.__version__)' || return 1
  echo "-- AES-GCM round trip under the dashboard unit's hardening (MemoryDenyWriteExecute, ProtectSystem=strict):"
  systemd-run --quiet --wait --pipe --collect --uid="$RUNAS" --gid="$RUNAS" \
    -p MemoryDenyWriteExecute=yes -p ProtectSystem=strict -p NoNewPrivileges=yes -p PrivateTmp=yes \
    -p Environment=PYTHONDONTWRITEBYTECODE=1 \
    "$PY" -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM; k=AESGCM.generate_key(bit_length=256); a=AESGCM(k); n=b"0"*12; assert a.decrypt(n, a.encrypt(n, b"ok", b"t"), b"t")==b"ok"; print("AES-GCM OK")' || return 1
}

case "${1:-}" in
check)
  probe && echo "READY" || echo "NOT READY"; exit 0;;
rollback)
  [ -f "$RECORD" ] || { echo "nothing recorded by this step: nothing to uninstall"; exit 0; }
  echo "uninstalling: $(cat "$RECORD")"
  # shellcheck disable=SC2046
  "$PY" -m pip uninstall -y $(cat "$RECORD")
  rm -f "$RECORD"
  echo "rolled back"; exit 0;;
"") ;;
*) echo "usage: sh _step37a_vm_python_cryptography.sh [check|rollback]"; exit 1;;
esac

echo "== 1. already available? =="
if probe; then
  echo "cryptography already works for the dashboard: nothing installed"; exit 0
fi

echo "== 2. preconditions =="
"$PY" -m pip --version || { echo "pip is not available in the managed runtime: stop here (tell Claude)"; exit 1; }
[ -f "$REQ" ] && [ -d "$WHEELS" ] || { echo "missing $REQ or $WHEELS: upload them first"; exit 1; }
echo "wheels:"; ls -l "$WHEELS"
echo "pinned (name==version --hash=sha256:...):"; cat "$REQ"
ls "$WHEELS" | grep -v -E '\.whl$' && { echo "non-wheel file in $WHEELS: stop here"; exit 1; } || true
BEFORE=$("$PY" -m pip freeze --all | sort)

echo "== 3. offline install with hash checking =="
"$PY" -m pip install --no-index --find-links "$WHEELS" --only-binary=:all: --require-hashes --no-cache-dir \
  --disable-pip-version-check -r "$REQ"
AFTER=$("$PY" -m pip freeze --all | sort)
echo "$BEFORE" > /tmp/.step37a-before; echo "$AFTER" > /tmp/.step37a-after
comm -13 /tmp/.step37a-before /tmp/.step37a-after | cut -d= -f1 | tr '\n' ' ' > "$RECORD"
rm -f /tmp/.step37a-before /tmp/.step37a-after
echo "newly installed: $(cat "$RECORD")"

echo "== 4. verify =="
probe || { echo "FAILED: run this script with: rollback"; exit 1; }
echo "done. rollback: sudo sh /tmp/r46-upload/_step37a_vm_python_cryptography.sh rollback"
