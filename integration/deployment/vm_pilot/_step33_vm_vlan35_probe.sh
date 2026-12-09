#!/bin/bash
# REVIEW ARTIFACT - Step 33 (operator-run on the VM as root: sudo bash /tmp/vlan35/_step33_vm_vlan35_probe.sh [check|probe] [iface]).
# Tests whether VLAN 35 reaches redash.pentera.io, WITHOUT touching the VM's working network (ens192 on VLAN 226, SSH, nginx, routes).
#   check : read-only. Shows interfaces, routes, netplan and which DHCP client exists. Changes nothing.
#   probe : needs a SECOND network adapter on VLAN 35 (added by the operator in vCenter). Moves ONLY that new adapter into a private network
#           namespace, asks VLAN 35's DHCP for a temporary address there, tests HTTPS to redash.pentera.io (and builds.pentera.io) from inside
#           it and, for comparison, from the normal VLAN 226 side, then releases the lease and deletes the namespace (always, even on error).
#           The main routing table, DNS settings and netplan are never changed. No Redash key or credential is used: status codes only.
set -u
MODE=${1:-check}
NS=v35probe
RUN=/run/v35probe
HOSTS="redash.pentera.io builds.pentera.io"
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo bash ...)"; exit 1; }
DEFIF=$(ip -4 route show default | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')

if [ "$MODE" = check ]; then
  echo "== interfaces (expect ens192 UP with 172.26.37.20; a new VLAN 35 adapter shows with no IPv4) =="; ip -br addr
  echo "== default route (expect via ens192) =="; ip -4 route show default
  echo "== netplan (expect only ens192 configured; a match like en* with dhcp4 would auto-configure a new adapter: stop and tell Claude) =="
  grep -HnE 'ethernets:|^ {4}[a-z0-9*]+:|match:|name:|dhcp4|addresses|via|routes' /etc/netplan/*.yaml 2>/dev/null || echo "(no netplan files)"
  echo "== DHCP clients available =="; command -v dhclient dhcpcd 2>/dev/null || echo "none (tell Claude)"
  echo "== reach from VLAN 226 today (expect 000 for both) =="
  for h in $HOSTS; do echo "$h -> $(curl -s -o /dev/null -m 8 -w '%{http_code}' "https://$h/")"; done
  exit 0
fi
[ "$MODE" = probe ] || { echo "usage: $0 check|probe [iface]"; exit 1; }

IF=${2:-}
if [ -z "$IF" ]; then
  CAND=$(ip -o link show | awk -F': ' '{print $2}' | cut -d@ -f1 | grep -vE "^(lo|$DEFIF)$" | while read -r i; do
    [ -z "$(ip -4 -o addr show dev "$i")" ] && echo "$i"; done)
  [ "$(echo "$CAND" | grep -c .)" -eq 1 ] || { echo "found these spare interfaces: [$CAND] - need exactly one; rerun with its name"; exit 1; }
  IF=$CAND
fi
[ "$IF" != "$DEFIF" ] && [ "$IF" != lo ] || { echo "refusing: $IF carries the default route"; exit 1; }
[ -z "$(ip -4 -o addr show dev "$IF" 2>/dev/null)" ] || { echo "refusing: $IF already has an IPv4 address"; exit 1; }
ip netns list | grep -qw "$NS" && { echo "namespace $NS already exists: stop here"; exit 1; }

DHCLIENT=$(command -v dhclient || true); DHCPCD=$(command -v dhcpcd || true)
[ -n "$DHCLIENT$DHCPCD" ] || { echo "no DHCP client on the VM: stop here"; exit 1; }

# resolve with the VM's normal DNS before anything moves (expect internal 10.10.x addresses)
declare -A IPS
for h in $HOSTS; do IPS[$h]=$(getent ahostsv4 "$h" | awk '{print $1}' | sort -u | tr '\n' ' '); echo "$h resolves to: ${IPS[$h]:-NOTHING}"; done

cleanup() {
  echo "== cleanup =="
  if [ -n "$DHCLIENT" ] && [ -f "$RUN/dhclient.pid" ]; then
    ip netns exec "$NS" "$DHCLIENT" -r -sf "$RUN/hook.sh" -pf "$RUN/dhclient.pid" -lf "$RUN/dhclient.leases" "$IF" >/dev/null 2>&1
  fi
  [ -n "$DHCPCD" ] && ip netns exec "$NS" "$DHCPCD" -k "$IF" >/dev/null 2>&1
  ip netns del "$NS" 2>/dev/null
  rm -rf "$RUN" /etc/netns/"$NS"
  sleep 1; ip link set "$IF" down 2>/dev/null
  echo "namespace removed; $IF is back in the main namespace, down, with no address"
  echo "default route still: $(ip -4 route show default)"
  echo "NEXT: remove Network adapter 2 in vCenter (Edit Settings > hover adapter 2 > X > OK)"
}
trap cleanup EXIT

mkdir -p "$RUN" /etc/netns/"$NS"
cp /etc/resolv.conf /etc/netns/"$NS"/resolv.conf   # only the namespace sees this copy
cat >"$RUN/hook.sh" <<'EOF'
#!/bin/sh
case "$reason" in BOUND|RENEW|REBOOT|REBIND)
  if [ -n "${new_subnet_cidr:-}" ]; then P=$new_subnet_cidr; else P=$new_subnet_mask; fi
  ip addr add "$new_ip_address/$P" dev "$interface" 2>/dev/null
  R=$(echo "${new_routers:-}" | awk '{print $1}')
  [ -n "$R" ] && ip route replace default via "$R" dev "$interface"
  echo "lease: ip=$new_ip_address/$P gateway=$R dns=${new_domain_name_servers:-}" > /run/v35probe/lease.txt ;;
esac
exit 0
EOF
chmod 0755 "$RUN/hook.sh"

echo "== move $IF into namespace $NS (main network untouched) =="
ip netns add "$NS"
ip link set "$IF" netns "$NS"
ip netns exec "$NS" ip link set lo up
ip netns exec "$NS" ip link set "$IF" up
sleep 3

echo "== DHCP on VLAN 35 (up to ~40 s) =="
if [ -n "$DHCLIENT" ]; then
  ip netns exec "$NS" timeout 45 "$DHCLIENT" -1 -4 -sf "$RUN/hook.sh" -pf "$RUN/dhclient.pid" -lf "$RUN/dhclient.leases" "$IF" 2>&1 | tail -3
else
  ip netns exec "$NS" timeout 45 "$DHCPCD" -1 -4 -B -c "$RUN/hook.sh" "$IF" 2>&1 | tail -3
fi
[ -f "$RUN/lease.txt" ] && cat "$RUN/lease.txt"
ip netns exec "$NS" ip -br addr show dev "$IF"
ip netns exec "$NS" ip -4 route
if [ -z "$(ip netns exec "$NS" ip -4 -o addr show dev "$IF")" ]; then
  echo "RESULT: no DHCP address on VLAN 35 (no DHCP there, or the port blocks this VM). Nothing more to test; ask IT for a test IP."
  exit 0
fi

echo "== HTTPS from VLAN 35 (namespace) vs VLAN 226 (normal) - status codes only =="
for h in $HOSTS; do
  for ip in ${IPS[$h]}; do
    v35=$(ip netns exec "$NS" curl -s -o /dev/null -m 10 -w '%{http_code}' --resolve "$h:443:$ip" "https://$h/")
    v226=$(curl -s -o /dev/null -m 8 -w '%{http_code}' --resolve "$h:443:$ip" "https://$h/")
    echo "$h ($ip): VLAN35 -> $v35   VLAN226 -> $v226"
  done
done
echo "Reading: 302/200/401/403 = reachable; 000 = no connection."
echo "RESULT: see the VLAN35 column above."
