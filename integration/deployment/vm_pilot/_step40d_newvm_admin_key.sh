#!/bin/sh
# REVIEW ARTIFACT - Step 40D (operator-run on the NEW VM surface-oi-01 as the admin login surface-oi, WITHOUT sudo):
#   sh /tmp/newvm-upload/_step40d_newvm_admin_key.sh check     read-only: our line, shortened
#   sh /tmp/newvm-upload/_step40d_newvm_admin_key.sh add       add the owner's admin public key (owner decision 2026-12-17, option B)
#   sh /tmp/newvm-upload/_step40d_newvm_admin_key.sh revert    remove exactly that line (sign-in by typing the login secret again)
# Lets the owner sign in as surface-oi with a passphrase-protected key held in the PC's ssh-agent, instead of typing the login
# secret at every ssh/scp. sudo still asks as before: this changes NO sudo rule. The private key and its passphrase stay on the PC.
# The line is restricted to the VPN range and blocks agent and X11 forwarding; tagged `surface-oi-admin` so revert removes only it.
# Changes nothing else: no sshd change, no restart, no other login.
set -eu
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
[ "$(id -un)" = surface-oi ] || { echo "run as surface-oi without sudo (is: $(id -un)): stop here"; exit 1; }
TAG=surface-oi-admin
FROM=10.213.213.0/24
PUB=/tmp/newvm-upload/surface_oi_admin_ed25519.pub
AK=$HOME/.ssh/authorized_keys

show() {
  if [ -f "$AK" ]; then
    echo "authorized_keys of surface-oi: $(grep -c . "$AK") lines; ours (key shortened):"
    grep " $TAG\$" "$AK" | sed -E 's#(ssh-ed25519 [A-Za-z0-9+/]{12})[A-Za-z0-9+/=]*#\1...#' || echo "  none"
  else echo "authorized_keys of surface-oi: none"; fi
}
drop_ours() {
  [ -f "$AK" ] || return 0
  grep -v " $TAG\$" "$AK" > "$AK.new" || true; cat "$AK.new" > "$AK"; rm -f "$AK.new"
}

case "${1:-}" in
check) show; exit 0;;
revert) drop_ours; echo "removed lines tagged $TAG"; show; exit 0;;
add) ;;
*) echo "usage: sh _step40d_newvm_admin_key.sh check|add|revert"; exit 1;;
esac

echo "== 1. checks =="
[ -f "$PUB" ] || { echo "public key file missing: $PUB: stop here"; exit 1; }
[ "$(grep -c . "$PUB")" -eq 1 ] || { echo "the file must hold exactly one line: stop here"; exit 1; }
LINE=$(head -n 1 "$PUB" | tr -d '\r')   # a key file written on Windows ends with CR LF
echo "$LINE" | grep -E -q '^ssh-ed25519 AAAA[A-Za-z0-9+/=]{20,} [A-Za-z0-9._@-]{1,64}$' || { echo "not a plain ssh-ed25519 public key line: stop here"; exit 1; }
KEY=$(echo "$LINE" | cut -d' ' -f1,2)
if [ -f "$AK" ] && grep -F "$KEY" "$AK" | grep -v " $TAG\$" | grep -q .; then
  echo "this key is already authorized WITHOUT the $TAG restrictions: remove that line by hand, stop here"; exit 1
fi

echo "== 2. add the key (a re-run replaces our own line) =="
umask 077
mkdir -p "$HOME/.ssh"; chmod 0700 "$HOME/.ssh"
touch "$AK"; chmod 0600 "$AK"
drop_ours
printf 'from="%s",no-agent-forwarding,no-X11-forwarding %s %s\n' "$FROM" "$KEY" "$TAG" >> "$AK"
rm -f "$PUB"
show
echo "done. Test from the PC: ssh -o BatchMode=yes surface-oi@192.168.35.200 \"sh /tmp/newvm-upload/_step40d_newvm_admin_key.sh check\""
echo "Undo: sh /tmp/newvm-upload/_step40d_newvm_admin_key.sh revert"
