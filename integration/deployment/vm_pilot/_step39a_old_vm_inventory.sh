#!/bin/sh
# REVIEW ARTIFACT - Step 39A (operator-run on the OLD VM 172.26.37.20 as root):
#   sudo sh /tmp/_step39a_old_vm_inventory.sh
# READ-ONLY inventory for the move to the new VM surface-oi-01 (192.168.35.200). It prints names, owners, modes,
# unit definitions, timers, listeners, sudo rules and package names, so the new VM can be built the same way without
# any "workato" names. It never prints key, password, secret or session VALUES: files under /etc/surface-onboarding,
# the nginx secret include, htpasswd, the accounts store and the Salesforce session folder are listed by name only,
# and unit/sudoers lines that look like secrets are dropped. Changes nothing.
set -u
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
OPT=/opt/surface-onboarding
hide() { grep -v -i -E '(secret|token|passw|cookie|bearer)[a-z_]*[ =:]' || true; }
section() { echo; echo "== $1 =="; }

section "system"
hostnamectl --static; grep PRETTY /etc/os-release; uname -r; nproc; free -h | sed -n 2p; df -h / | tail -1
timedatectl show -p Timezone -p NTPSynchronized 2>/dev/null

section "local users and groups (names only)"
getent passwd | awk -F: '$3>=1000 && $3<65534 || $1 ~ /surface|workato|nginx|www-data/ {print $1" uid="$3" home="$6" shell="$7}'
getent group | awk -F: '$1 ~ /surface|workato|sudo|adm/ {print $1": "$4}'

section "units and drop-ins (secret-looking lines removed)"
systemctl list-unit-files 'surface*' 'workato*' 'opa*' nginx.service --no-pager 2>/dev/null
for u in $(systemctl list-unit-files 'surface*' 'workato*' 'opa*' --no-legend --no-pager 2>/dev/null | awk '{print $1}'); do
  echo "---- $u"; systemctl cat "$u" --no-pager 2>/dev/null | hide
done

section "timers"
systemctl list-timers --all --no-pager | grep -i -E 'surface|workato|NEXT' || true

section "listeners"
ss -ltnp | sed 's/,fd=[0-9]*//g'

section "firewall"
ufw status verbose 2>/dev/null || echo "ufw not installed"
nft list ruleset 2>/dev/null | grep -c . | sed 's/^/nft rule lines: /'

section "layout under /opt/surface-onboarding"
ls -la "$OPT"; readlink "$OPT/app"
ls -la "$OPT/ops" "$OPT/runtime" "$OPT/sf-cli" 2>/dev/null | head -40
"$OPT/runtime/python-3.12.14/bin/python3.12" -V 2>&1
"$OPT/runtime/python-3.12.14/bin/python3.12" -m pip list --format=freeze 2>/dev/null
"$OPT/sf-cli/bin/sf" --version 2>/dev/null | head -1
du -sh "$OPT"/app-r* 2>/dev/null | tail -5

section "config names (no contents)"
ls -la /etc/surface-onboarding /etc/surface-onboarding/* 2>/dev/null
ls -la /etc/nginx/sites-enabled /etc/nginx/sites-available /etc/nginx/surface-onboarding /etc/nginx/surface-onboarding-* 2>/dev/null
ls -la /etc/ssl/surface-onboarding /etc/nginx/ssl 2>/dev/null
ls -la /etc/tmpfiles.d | grep -i surface || true
ls -la /usr/local/sbin /usr/local/bin

section "nginx site structure (server/listen/location/include lines only)"
for f in /etc/nginx/sites-enabled/*; do echo "---- $f"; grep -E '^\s*(server_name|listen|location|include|ssl_certificate|proxy_pass|auth_basic|allow|deny|return)\b' "$f" | hide; done

section "sudo rules (names and commands)"
ls -la /etc/sudoers.d; for f in /etc/sudoers.d/*; do echo "---- $f"; grep -v '^\s*#' "$f" | grep -v '^\s*$' | hide; done

section "ssh: who may log in, forced commands (no key material)"
grep -E '^\s*(PasswordAuthentication|PermitRootLogin|AllowUsers|AllowGroups|Match|ForceCommand|AuthorizedKeysFile)' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/* 2>/dev/null
for h in /home/*; do
  k="$h/.ssh/authorized_keys"; [ -f "$k" ] || continue
  echo "---- $k: $(grep -c . "$k") key line(s); options and comments:"
  sed -E 's/(ssh-(ed25519|rsa)|ecdsa-sha2-[a-z0-9]+) [A-Za-z0-9+\/=]+/\1 <key>/' "$k"
done

section "state (names, sizes, modes; no contents)"
ls -la /var/lib/surface-onboarding
find /var/lib/surface-onboarding -maxdepth 2 -type d -printf '%M %u %g %p\n' 2>/dev/null | head -40
du -sh /var/lib/surface-onboarding 2>/dev/null
ls -la /run/surface-onboarding-sf 2>/dev/null | head -5

section "cron"
ls -la /etc/cron.d; crontab -l -u workato 2>/dev/null | grep -v '^#' || echo "no workato crontab"; crontab -l 2>/dev/null | grep -v '^#' || echo "no root crontab"

section "packages installed on purpose"
apt-mark showmanual | tr '\n' ' '; echo
dpkg -l nginx openssl curl git 2>/dev/null | awk '/^ii/ {print $2" "$3}'

section "every place the word workato appears in names"
find /etc /opt /usr/local /var/lib/surface-onboarding /home -xdev -iname '*workato*' 2>/dev/null | head -40
grep -rl -i workato /etc/systemd /etc/nginx /etc/sudoers.d /etc/tmpfiles.d /etc/surface-onboarding 2>/dev/null | head -40
echo; echo "inventory done; nothing was changed"
