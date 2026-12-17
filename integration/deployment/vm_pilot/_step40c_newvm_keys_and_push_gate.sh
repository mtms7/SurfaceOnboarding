#!/bin/sh
# REVIEW ARTIFACT - Step 40C = N8 (operator-run on the NEW VM surface-oi-01 as root):
#   sudo sh /tmp/newvm-upload/_step40c_newvm_keys_and_push_gate.sh check     read-only state
#   sudo sh /tmp/newvm-upload/_step40c_newvm_keys_and_push_gate.sh run       install (idempotent; a re-run replaces our own lines)
#   sudo sh /tmp/newvm-upload/_step40c_newvm_keys_and_push_gate.sh revert    remove everything this step added (the push stops at once)
# Port of steps 22A + 22B + 15C (old VM) without any "workato" name (owner decisions 2026-12-17, docs/70 section 2.1):
#   - login `surface-push`: NOT in sudo or any admin group, locked (keys only), shell /bin/sh (sshd runs the forced command through
#     the login's shell, so nologin would block the push; sh reads no rc file), home with no skeleton files;
#   - /usr/local/sbin/surface-clone-push-gate   sshd forced command (runs as surface-push): runs the ingest as surface-onboarding
#                                               through the argument-free sudoers rule (the marker is checked by the ingest);
#   - /usr/local/sbin/surface-clone-push-ingest runs as surface-onboarding: marker check, lock, tools/ingest_clone_push.py with a clean
#                                               environment, a 5 minute limit and the bundle on stdin (same program as step 22A);
#   - /etc/sudoers.d/surface-clone-push         surface-push may run exactly that one program as surface-onboarding, no arguments;
#   - two lines in surface-push's authorized_keys (public halves uploaded from the PC; the private keys never leave the PC):
#       clone push: command="/usr/local/sbin/surface-clone-push-gate",from="10.213.213.0/24",restrict           tag surface-clone-push
#       tunnel:     command="/bin/false",restrict,port-forwarding,permitopen="127.0.0.1:8443"                   tag surface-vm-tunnel
#   - the marker /etc/surface-onboarding/approved-clone-push (running `run` IS the owner's approval);
#   - copies of the step scripts and templates from /tmp/newvm-upload to /opt/surface-onboarding/ops (/tmp is cleared at reboot).
# Does NOT touch sshd, nginx, any service or timer, the snapshots, the admin login surface-oi or the old VM. No restart.
# Upload first (PC tab): this script, clone_push_ed25519.pub and vm_tunnel_ed25519.pub into /tmp/newvm-upload.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
PUSH_USER=surface-push
RUNAS=surface-onboarding
OPT=/opt/surface-onboarding
ETC=/etc/surface-onboarding
STATE=/var/lib/surface-onboarding
OPS=$OPT/ops
UP=/tmp/newvm-upload
PY=$OPT/runtime/python-3.12.14/bin/python3.12
SNAPKEY=$ETC/snapshot.key
GATE=/usr/local/sbin/surface-clone-push-gate
INGEST=/usr/local/sbin/surface-clone-push-ingest
SUDOERS=/etc/sudoers.d/surface-clone-push
MARKER=$ETC/approved-clone-push
PUSH_PUB=$UP/clone_push_ed25519.pub
TUNNEL_PUB=$UP/vm_tunnel_ed25519.pub
PUSH_TAG=surface-clone-push
TUNNEL_TAG=surface-vm-tunnel
PUSH_FROM=10.213.213.0/24
PC_PROBE=10.213.213.13   # the PC's VPN address seen on 2026-12-16; used only to evaluate sshd Match rules

push_home() { getent passwd "$PUSH_USER" | cut -d: -f6; }
sshd_for_push() { sshd -T -C "user=$PUSH_USER,host=pc,addr=$PC_PROBE" 2>/dev/null; }
drop_tagged() {  # drop_tagged FILE TAG: remove only our own line(s), keep every other line
  [ -f "$1" ] || return 0
  grep -v " $2\$" "$1" > "$1.new" || true; cat "$1.new" > "$1"; rm -f "$1.new"
}
pubkey() {  # pubkey FILE: print "ssh-ed25519 <base64>" of a one-line plain public key, or stop
  [ -f "$1" ] || { echo "public key file missing: $1: stop here" >&2; return 1; }
  [ "$(grep -c . "$1")" -eq 1 ] || { echo "$1 must hold exactly one line: stop here" >&2; return 1; }
  L=$(head -n 1 "$1" | tr -d '\r')   # a key file written on Windows ends with CR LF
  echo "$L" | grep -E -q '^ssh-ed25519 AAAA[A-Za-z0-9+/=]{20,} [A-Za-z0-9._@-]{1,64}$' \
    || { echo "$1 is not a plain ssh-ed25519 public key line: stop here" >&2; return 1; }
  echo "$L" | cut -d' ' -f1,2
}

state() {
  echo "-- state"
  if getent passwd "$PUSH_USER" >/dev/null; then
    H=$(push_home)
    echo "push login: $(getent passwd "$PUSH_USER" | cut -d: -f1,6,7)  lock status: $(passwd -S "$PUSH_USER" | cut -d' ' -f2) (L = locked)"
    echo "groups: $(id -nG "$PUSH_USER")"
    echo "sudo rules for $PUSH_USER:"; sudo -l -U "$PUSH_USER" 2>&1 | sed -n '/may run/,$p' | sed 1d || true
    if [ -f "$H/.ssh/authorized_keys" ]; then
      echo "authorized_keys ($(grep -c . "$H/.ssh/authorized_keys") lines; keys shortened):"
      sed -E 's#(ssh-ed25519 [A-Za-z0-9+/]{12})[A-Za-z0-9+/=]*#\1...#' "$H/.ssh/authorized_keys"
    else echo "authorized_keys: none"; fi
    ls -ld "$H" "$H/.ssh" 2>/dev/null || true
  else
    echo "push login: missing"
  fi
  for F in "$GATE" "$INGEST" "$SUDOERS" "$MARKER"; do
    if [ -e "$F" ]; then ls -l "$F" | awk '{print $1, $3, $4, $NF}'; else echo "missing: $F"; fi
  done
  echo "ops copies in $OPS: $(find "$OPS" -maxdepth 1 -type f 2>/dev/null | wc -l) files"
  echo "sshd settings that apply to $PUSH_USER from $PC_PROBE:"
  sshd_for_push | grep -E -i '^(pubkeyauthentication|usepam|authorizedkeysfile|allowusers|allowgroups|denyusers|denygroups) ' || echo "  (sshd -T failed)"
  echo "recent sshd lines for $PUSH_USER (last 2 h):"
  journalctl -t sshd -t sshd-session --since "-2h" --no-pager -q 2>/dev/null | grep " $PUSH_USER " | tail -n 5 || true
  if grep -rqi workato /etc/passwd /etc/group /etc/sudoers.d /usr/local/sbin 2>/dev/null; then
    echo "WARNING: the word workato appears in users, groups, sudoers or /usr/local/sbin"
  else echo "no workato names in users, groups, sudoers or /usr/local/sbin"; fi
}

case "${1:-}" in
check) state; exit 0;;
revert)
  if getent passwd "$PUSH_USER" >/dev/null; then
    H=$(push_home)
    drop_tagged "$H/.ssh/authorized_keys" "$PUSH_TAG"
    drop_tagged "$H/.ssh/authorized_keys" "$TUNNEL_TAG"
  fi
  rm -f "$MARKER" "$GATE" "$INGEST" "$SUDOERS"
  if getent passwd "$PUSH_USER" >/dev/null; then
    userdel -r "$PUSH_USER" 2>&1 | grep -v 'mail spool' || true
  fi
  getent passwd "$PUSH_USER" >/dev/null && echo "WARNING: $PUSH_USER still exists (running processes?)" || echo "login $PUSH_USER removed"
  echo "removed: key lines, marker, gate, ingest program, sudoers rule. Kept: the copies in $OPS (inactive files)."
  state; exit 0;;
run) ;;
*) echo "usage: sh _step40c_newvm_keys_and_push_gate.sh check|run|revert"; exit 1;;
esac

echo "== 1. checks (nothing is changed before all of them pass) =="
[ -f "$OPT/app/tools/ingest_clone_push.py" ] || { echo "tools/ingest_clone_push.py is not in the active app: stop here"; exit 1; }
[ -x "$PY" ] && [ -f "$SNAPKEY" ] || { echo "missing python or $SNAPKEY (step 40B config): stop here"; exit 1; }
id "$RUNAS" >/dev/null || { echo "service user $RUNAS missing: stop here"; exit 1; }
for C in flock sudo visudo timeout sshd useradd userdel passwd runuser; do
  command -v "$C" >/dev/null || { echo "$C missing: stop here"; exit 1; }
done
PUSH_KEY=$(pubkey "$PUSH_PUB")
TUNNEL_KEY=$(pubkey "$TUNNEL_PUB")
[ "$PUSH_KEY" != "$TUNNEL_KEY" ] || { echo "the clone-push and tunnel files hold the same key: stop here"; exit 1; }
echo "keys: clone push $(echo "$PUSH_KEY" | cut -c1-24)...  tunnel $(echo "$TUNNEL_KEY" | cut -c1-24)..."
S=$(sshd_for_push) || { echo "sshd -T failed: stop here"; exit 1; }
echo "$S" | grep -i -q '^pubkeyauthentication yes' || { echo "public-key login is disabled for $PUSH_USER: stop here"; exit 1; }
# With UsePAM yes, OpenSSH lets a locked login (shadow field starting with !) in by key; with UsePAM no it refuses it.
echo "$S" | grep -i -q '^usepam yes' || { echo "UsePAM is not yes: sshd would refuse the locked login: stop here"; exit 1; }
echo "$S" | grep -i -q '^authorizedkeysfile .*\.ssh/authorized_keys' || { echo "sshd does not read ~/.ssh/authorized_keys: stop here"; exit 1; }
if echo "$S" | grep -E -i -q '^(allowusers|allowgroups|denyusers|denygroups) '; then
  echo "$S" | grep -E -i '^(allowusers|allowgroups|denyusers|denygroups) '
  echo "sshd limits logins by user or group: $PUSH_USER may not be allowed; stop here (owner decision needed)"; exit 1
fi
if getent passwd "$PUSH_USER" >/dev/null; then
  for G in $(id -nG "$PUSH_USER"); do
    case "$G" in sudo|admin|adm|wheel|root|lxd|docker|"$RUNAS") echo "$PUSH_USER is in group $G: stop here"; exit 1;; esac
  done
fi
echo "checks passed"

echo "== 2. login $PUSH_USER (no sudo, locked, keys only, shell /bin/sh, no skeleton files) =="
if getent passwd "$PUSH_USER" >/dev/null; then echo "already exists"; else
  SKEL=$(mktemp -d)
  useradd --create-home --skel "$SKEL" --shell /bin/sh --user-group --comment "Surface onboarding PC push (keys only)" "$PUSH_USER"
  rmdir "$SKEL"
fi
[ "$(getent passwd "$PUSH_USER" | cut -d: -f7)" = /bin/sh ] || usermod --shell /bin/sh "$PUSH_USER"
[ "$(passwd -S "$PUSH_USER" | cut -d' ' -f2)" = L ] || passwd -l "$PUSH_USER" >/dev/null
H=$(push_home)
chown "$PUSH_USER:$PUSH_USER" "$H"; chmod 0750 "$H"
echo "$(getent passwd "$PUSH_USER" | cut -d: -f1,6,7)  lock status: $(passwd -S "$PUSH_USER" | cut -d' ' -f2)  groups: $(id -nG "$PUSH_USER")"

echo "== 3. the ingest program (runs as $RUNAS; same as step 22A) =="
cat > "$INGEST.new" <<'EOF_INGEST'
#!/bin/sh
# Installed by step 40C. Runs as surface-onboarding via sudo. The bundle is read from stdin by the Python ingest.
set -eu
umask 077
OPT=/opt/surface-onboarding
STATE=/var/lib/surface-onboarding
# The approval is enforced HERE, where the privilege changes: the sudoers rule is useless without the owner's marker.
[ -f /etc/surface-onboarding/approved-clone-push ] || { echo "refused:not_approved"; exit 3; }
exec 9>"$STATE/clone-push.lock"
flock -w 120 9 || { echo "refused:busy"; exit 75; }
cd "$OPT/app"
timeout 300 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 SURFACE_ONBOARDING_STATE_DIR="$STATE" \
  "$OPT/runtime/python-3.12.14/bin/python3.12" tools/ingest_clone_push.py --key-file /etc/surface-onboarding/snapshot.key
EOF_INGEST
install -m 0755 -o root -g root "$INGEST.new" "$INGEST"; rm -f "$INGEST.new"

echo "== 4. the forced-command gate (runs as $PUSH_USER; reads nothing from the client except the bundle on stdin) =="
# No marker check here (unlike 22A): /etc/surface-onboarding is 0750 root:surface-onboarding on this VM, so surface-push cannot
# see the marker (first run 2026-12-17: refused:not_approved). The ingest program checks it as surface-onboarding, before anything else.
cat > "$GATE.new" <<'EOF_GATE'
#!/bin/sh
# Installed by step 40C. sshd runs this for the clone-push key whatever command the client asked for.
# The approval marker is checked by the ingest program (this login cannot read /etc/surface-onboarding).
set -eu
exec sudo -n -u surface-onboarding /usr/local/sbin/surface-clone-push-ingest
EOF_GATE
install -m 0755 -o root -g root "$GATE.new" "$GATE"; rm -f "$GATE.new"

echo "== 5. sudoers rule (validated before it is installed) =="
# The draft lives outside /etc/sudoers.d, so sudo never reads a half-written or invalid rule.
NEWRULE=$(mktemp /root/surface-clone-push-sudoers.XXXXXX)
printf '%s\n' 'surface-push ALL=(surface-onboarding) NOPASSWD: /usr/local/sbin/surface-clone-push-ingest ""' > "$NEWRULE"
chmod 0440 "$NEWRULE"
visudo -cf "$NEWRULE" || { rm -f "$NEWRULE"; echo "sudoers rule invalid: stop here (gate and ingest installed but unusable; revert removes them)"; exit 1; }
install -m 0440 -o root -g root "$NEWRULE" "$SUDOERS"; rm -f "$NEWRULE"
visudo -c >/dev/null || { rm -f "$SUDOERS"; echo "the full sudoers no longer parses: rule removed again; stop here"; exit 1; }

echo "== 6. the two restricted keys (a re-run replaces our own lines) =="
install -d -o "$PUSH_USER" -g "$PUSH_USER" -m 0700 "$H/.ssh"
AK=$H/.ssh/authorized_keys
touch "$AK"; chown "$PUSH_USER:$PUSH_USER" "$AK"; chmod 0600 "$AK"
for K in "$PUSH_KEY" "$TUNNEL_KEY"; do
  if grep -F "$K" "$AK" | grep -v -e " $PUSH_TAG\$" -e " $TUNNEL_TAG\$" | grep -q .; then
    echo "a key is already authorized WITHOUT our restrictions: remove that line by hand, stop here"; exit 1
  fi
done
drop_tagged "$AK" "$PUSH_TAG"
drop_tagged "$AK" "$TUNNEL_TAG"
printf 'command="/usr/local/sbin/surface-clone-push-gate",from="%s",restrict %s %s\n' "$PUSH_FROM" "$PUSH_KEY" "$PUSH_TAG" >> "$AK"
printf 'command="/bin/false",restrict,port-forwarding,permitopen="127.0.0.1:8443" %s %s\n' "$TUNNEL_KEY" "$TUNNEL_TAG" >> "$AK"
sed -E 's#(ssh-ed25519 [A-Za-z0-9+/]{12})[A-Za-z0-9+/=]*#\1...#' "$AK"

echo "== 7. approval marker (the owner's go) =="
printf 'approved by the owner for the clone push to surface-oi-01, %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$MARKER"
chown root:root "$MARKER"; chmod 0644 "$MARKER"
cat "$MARKER"

echo "== 8. self-test: gate -> sudo -> ingest with EMPTY input (nothing is ingested; expect refused:empty_input) =="
OUT=$(runuser -u "$PUSH_USER" -- "$GATE" </dev/null 2>&1 | head -n 3) || true
echo "$OUT"
case "$OUT" in
  refused:empty_input) echo "self-test OK: the gate reaches the ingest program as $RUNAS";;
  *) echo "self-test FAILED: the PC push would not work; nothing ingested. Paste this output to Claude (revert removes it all)"; exit 1;;
esac

echo "== 9. copies of the step scripts and templates in $OPS =="
install -d -o root -g root -m 0755 "$OPS"
N=0
for F in "$UP"/*.sh "$UP"/*.template; do
  [ -f "$F" ] || continue
  install -m 0644 -o root -g root "$F" "$OPS/"; N=$((N + 1))
done
echo "copied $N files"

echo "== 10. result =="
state
echo "done. Next (PC tab): one manual run_clone_push.ps1 -VmHost 192.168.35.200 -User $PUSH_USER -PushSnapshot."
echo "Undo: sudo sh $OPS/_step40c_newvm_keys_and_push_gate.sh revert"
