#!/bin/sh
# REVIEW ARTIFACT - Step 40E (operator-run on the NEW VM surface-oi-01 as root), one sub-step per go:
#   sudo sh /tmp/newvm-upload/_step40e_newvm_redash_collector.sh check     read-only state (no key shown, no Redash call)
#   sudo sh /tmp/newvm-upload/_step40e_newvm_redash_collector.sh key       type the query-253 API key at a HIDDEN prompt, then one
#                                                                          read-only probe (GET of the cached result; shape and counts)
#   sudo sh /tmp/newvm-upload/_step40e_newvm_redash_collector.sh enable    marker + hourly service/timer, one collection run now
#   sudo sh /tmp/newvm-upload/_step40e_newvm_redash_collector.sh revert    timer and units off and removed, marker and key removed
#                                                                          (the collected clone stays)
# The new VM collects the production clone from Redash itself (owner go 2026-12-17), so the PC no longer has to push it.
# Port of steps 18A/18B/18C (old VM, never enabled there: no network path to Redash) with the owner's later decisions:
#   - query 253 (v2, with the CE scan fields; owner decision 2026-10-28), the same query the PC collects today;
#   - key file /etc/surface-onboarding/redash-key-253, root:surface-onboarding 0640 (no surface-redash-reader group on this VM,
#     owner decision 2026-12-16; the collector refuses a link, a group-writable file or any access for others);
#   - the key is typed at a hidden prompt: never an argument, never printed, logged or kept in shell history;
#   - the unit keeps the hardening of the October template; --cached-ok: when the key may not re-run the query, the latest cached
#     result is read and its age recorded (the 6 h gate downstream decides trust).
# The collector writes <state>/clone-inventory/prod-clone (the folder the dashboard trusts, also used by the PC clone push).
# Does NOT touch sshd, nginx, the dashboard unit, the push gate, Salesforce or the old VM. Redash calls: GET/POST of query 253 only.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
[ "$(hostname)" = surface-oi-01 ] || { echo "this is not surface-oi-01 (is: $(hostname)): stop here"; exit 1; }
RUNAS=surface-onboarding
OPT=/opt/surface-onboarding
ETC=/etc/surface-onboarding
STATE=/var/lib/surface-onboarding
PY=$OPT/runtime/python-3.12.14/bin/python3.12
COLLECTOR=$OPT/app/tools/redash_inventory_collector.py
QUERY=253
KEYF=$ETC/redash-key-$QUERY
MARKER=$ETC/approved-redash-collector
UNIT=surface-onboarding-redash-collect
SYSTEMD=/etc/systemd/system
LATEST=$STATE/clone-inventory/prod-clone/latest.json
LOG=$STATE/redash/collector.log
REDASH=https://redash.pentera.io/

summary() {  # one JSON report line on stdin -> the safe fields only (codes, counts, times)
  "$PY" -I -c 'import json,sys
line=sys.stdin.readline()
try: d=json.loads(line)
except Exception: print("unreadable output"); sys.exit(0)
keys=("result","row_count","data_age_minutes","normalize","refreshed","refresh_failed","refresh_reason","missing_columns","unexpected_columns")
print(" ".join("%s=%s" % (k, d[k]) for k in keys if k in d))'
}
as_collector() {  # run the collector as the service user with only the environment the unit gives it
  cd "$OPT/app"
  runuser -u "$RUNAS" -- env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 SURFACE_ONBOARDING_STATE_DIR="$STATE" \
    "SURFACE_REDASH_KEY_FILE_$QUERY=$KEYF" "$PY" "$COLLECTOR" "$@" --query-id "$QUERY"
}
key_ok() { [ -f "$KEYF" ] && [ ! -L "$KEYF" ] && [ "$(stat -c '%U:%G %a' "$KEYF")" = "root:$RUNAS 640" ]; }

state() {
  echo "-- state"
  if [ -f "$KEYF" ]; then echo "key file: present ($(stat -c '%U:%G %a' "$KEYF"); value not shown)"; else echo "key file: missing"; fi
  if [ -f "$MARKER" ]; then echo "approval marker: present"; else echo "approval marker: missing"; fi
  for F in "$SYSTEMD/$UNIT.service" "$SYSTEMD/$UNIT.timer"; do [ -f "$F" ] && echo "unit: $F" || echo "unit missing: $F"; done
  printf 'timer active=%s enabled=%s\n' "$(systemctl is-active $UNIT.timer 2>/dev/null || true)" "$(systemctl is-enabled $UNIT.timer 2>/dev/null || true)"
  systemctl list-timers $UNIT.timer --no-pager 2>/dev/null | head -n 2 || true
  systemctl show $UNIT.service -p Result -p ExecMainStatus -p ExecMainExitTimestamp 2>/dev/null || true
  if [ -f "$LATEST" ]; then
    CAP=$(sed -n 's/.*"captured_at": *"\([^"]*\)".*/\1/p' "$LATEST" | head -n 1)
    ROWS=$(sed -n 's/.*"row_count": *\([0-9]*\).*/\1/p' "$LATEST" | head -n 1)
    echo "clone latest.json: captured_at ${CAP:-unknown}  tenants ${ROWS:-unknown}  file time $(date -u -r "$LATEST" +%Y-%m-%dT%H:%M:%SZ)"
    if [ -n "$CAP" ]; then
      THEN=$(date -u -d "$CAP" +%s 2>/dev/null || echo 0)
      if [ "$THEN" -gt 0 ]; then
        AGE=$(( ($(date -u +%s) - THEN) / 60 ))
        if [ "$AGE" -le 360 ]; then echo "clone age: $AGE min -> trusted (6 h or less)"; else echo "clone age: $AGE min -> NOT trusted (older than 6 h)"; fi
      fi
    fi
  else echo "clone latest.json: none"; fi
  # The run's report line is in the journal (first run 2026-12-17: the journal had it, the log file check said "none yet").
  J=$(journalctl -u "$UNIT.service" -o cat --no-pager -n 50 2>/dev/null | grep '^{' | tail -n 1 || true)
  if [ -n "$J" ]; then echo "last run (journal): $(printf '%s\n' "$J" | summary)"; else echo "last run (journal): none"; fi
  if [ -f "$LOG" ]; then echo "last collector log line:"; tail -n 1 "$LOG" | summary_line; else echo "collector log file: none"; fi
}
summary_line() {  # a log line is "<time> <text>"; show the time, and the safe fields when the text is a JSON report
  IFS= read -r L || L=
  T=${L%% *}; J=${L#* }
  case "$J" in "{"*) echo "  $T $(printf '%s\n' "$J" | summary)";; *) echo "  $(printf '%s' "$L" | cut -c1-120)";; esac
}

case "${1:-}" in
check) state; exit 0;;

revert)
  systemctl disable --now "$UNIT.timer" 2>/dev/null || true
  systemctl stop "$UNIT.service" 2>/dev/null || true
  rm -f "$SYSTEMD/$UNIT.service" "$SYSTEMD/$UNIT.timer" "$MARKER" "$KEYF" "$KEYF.new"
  systemctl daemon-reload
  echo "removed: timer, service, marker and key file. Kept: the collected clone and the log."
  state; exit 0;;

key)
  echo "== key 1. checks =="
  [ -f "$COLLECTOR" ] && [ -x "$PY" ] || { echo "collector or python missing in the active app: stop here"; exit 1; }
  id "$RUNAS" >/dev/null || { echo "service user $RUNAS missing: stop here"; exit 1; }
  [ -t 0 ] || { echo "needs an interactive terminal (hidden prompt; use ssh -t): stop here"; exit 1; }
  [ -f "$KEYF" ] && echo "a key file exists: it is REPLACED only if the new value has the right shape"
  echo "== key 2. the query-$QUERY API key (Redash: query $QUERY -> Show API Key). Input is HIDDEN; paste, then Enter =="
  printf 'Redash query-%s API key: ' "$QUERY"
  stty -echo
  trap 'stty echo' EXIT INT TERM
  IFS= read -r VALUE || VALUE=
  stty echo
  trap - EXIT INT TERM
  echo
  VALUE=$(printf '%s' "$VALUE" | tr -d '\r\n ')
  case "$VALUE" in
    ''|*[!A-Za-z0-9]*) VALUE=; echo "not the shape of a Redash key (letters and digits only): nothing written"; exit 1;;
  esac
  LEN=$(printf '%s' "$VALUE" | wc -c | tr -d ' ')
  if [ "$LEN" -lt 20 ] || [ "$LEN" -gt 64 ]; then VALUE=; echo "wrong length: nothing written"; exit 1; fi
  echo "== key 3. write root:$RUNAS 0640 =="
  umask 0137
  printf '%s\n' "$VALUE" > "$KEYF.new"
  VALUE=
  chown root:"$RUNAS" "$KEYF.new"; chmod 0640 "$KEYF.new"
  mv "$KEYF.new" "$KEYF"
  echo "key file: $(stat -c '%U:%G %a' "$KEYF"), $LEN characters (value not shown)"
  echo "== key 4. read-only probe as $RUNAS (GET of the cached result; codes and counts only) =="
  OUT=$(as_collector --probe 2>/dev/null | tail -n 1) || true
  echo "$OUT" | summary
  case "$OUT" in
    *'"normalize": "ok"'*) echo "probe OK: the key reads query $QUERY. Next: enable (separate go).";;
    *) echo "probe did NOT pass: nothing else was changed. Check the key (or run revert to remove it) and paste this output to Claude"; exit 1;;
  esac
  exit 0;;

enable) ;;
*) echo "usage: sh _step40e_newvm_redash_collector.sh check|key|enable|revert"; exit 1;;
esac

echo "== 1. checks (nothing is changed before all of them pass) =="
[ -f "$COLLECTOR" ] && [ -x "$PY" ] || { echo "collector or python missing in the active app: stop here"; exit 1; }
key_ok || { echo "key file missing, a link, or not root:$RUNAS 640: run 'key' first: stop here"; exit 1; }
CODE=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "$REDASH" 2>/dev/null || true)
echo "$REDASH -> HTTP ${CODE:-none} (no key sent)"
case "${CODE:-}" in ''|000) echo "Redash not reachable from this VM: nothing installed"; exit 1;; esac
OUT=$(as_collector --probe 2>/dev/null | tail -n 1) || true
echo "probe: $(echo "$OUT" | summary)"
case "$OUT" in *'"normalize": "ok"'*) ;; *) echo "probe did not pass: nothing installed; stop here"; exit 1;; esac

echo "== 2. approval marker (this is the owner's go) =="
printf 'approved by the owner for the Redash query-%s collection on surface-oi-01, %s\n' "$QUERY" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$MARKER"
chown root:root "$MARKER"; chmod 0644 "$MARKER"
cat "$MARKER"

echo "== 3. service and timer (October template, query $QUERY, no extra group) =="
cat > "$SYSTEMD/$UNIT.service.new" <<EOF_SERVICE
# Installed by step 40E (surface-oi-01). Read-only collection of the production clone (Redash query $QUERY) into
# $STATE/clone-inventory. No secret here: a path only.
[Unit]
Description=Surface onboarding: read-only Redash production-clone collection (query $QUERY)
After=network-online.target
Wants=network-online.target
ConditionPathExists=$MARKER
ConditionPathExists=$KEYF

[Service]
Type=oneshot
User=$RUNAS
Group=$RUNAS
UMask=0077
WorkingDirectory=$OPT/app
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=SURFACE_ONBOARDING_STATE_DIR=$STATE
Environment=SURFACE_REDASH_KEY_FILE_$QUERY=$KEYF
ExecStart=$PY $COLLECTOR --collect --cached-ok --query-id $QUERY
TimeoutStartSec=420
SuccessExitStatus=2
StateDirectory=surface-onboarding
StateDirectoryMode=0750
ReadWritePaths=$STATE
ReadOnlyPaths=$OPT
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
PrivateTmp=yes
PrivateDevices=yes
ProtectHome=yes
ProtectSystem=strict
ProtectClock=yes
ProtectHostname=yes
ProtectKernelLogs=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ProtectProc=invisible
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
MemoryMax=1G
CPUQuota=50%
TasksMax=64
LimitNOFILE=512
EOF_SERVICE
cat > "$SYSTEMD/$UNIT.timer.new" <<EOF_TIMER
# Installed by step 40E (surface-oi-01).
[Unit]
Description=Surface onboarding: refresh the production clone from Redash hourly (clone is trusted up to 6 hours)

[Timer]
OnBootSec=5min
OnUnitActiveSec=1h
RandomizedDelaySec=120
AccuracySec=1min
Unit=$UNIT.service

[Install]
WantedBy=timers.target
EOF_TIMER
install -m 0644 -o root -g root "$SYSTEMD/$UNIT.service.new" "$SYSTEMD/$UNIT.service"
install -m 0644 -o root -g root "$SYSTEMD/$UNIT.timer.new" "$SYSTEMD/$UNIT.timer"
rm -f "$SYSTEMD/$UNIT.service.new" "$SYSTEMD/$UNIT.timer.new"
systemctl daemon-reload
systemd-analyze verify "$SYSTEMD/$UNIT.service" "$SYSTEMD/$UNIT.timer" 2>&1 | head -n 10 || true

echo "== 4. one collection run now (up to 7 minutes) =="
systemctl start "$UNIT.service" || echo "the run ended with an error (see the log line below)"
systemctl show "$UNIT.service" -p Result -p ExecMainStatus

echo "== 5. hourly timer on =="
systemctl enable --now "$UNIT.timer"
systemctl list-timers "$UNIT.timer" --no-pager | head -n 2 || true

echo "== 6. result =="
state
echo "done. The VM now collects the clone itself every hour. Undo: sudo sh $0 revert"
