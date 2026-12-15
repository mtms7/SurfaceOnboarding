# Restart the PC dashboard (2026-12-15) - PC tab, PowerShell, in the repo folder; ONLY after your go and when no create or renewal is running

Picks up two local fixes: Surface renewals (CO-0897) now appear under "Ready to onboard" on the main list, and the Case 3 operator-menu close fix (written after the 2026-12-14 restart).

    powershell -ExecutionPolicy Bypass -File tools/start_attended_dashboard.ps1 -Restart -ProductionSessions -PythonPath .venv-renewal-playwright/Scripts/python.exe

Expect "Dashboard is ready". Then sign in (SSO) in the automation window and open the main list, tab "Ready to onboard": CO-0897 should be listed with "Surface renewal · one Edit Account". If it shows under "Blocked" instead, open its check chip and tell Claude the reason (for example "Not in production" or "Clone stale").


# Unattended dashboards, no windows (2026-12-14) - PC tab, PowerShell, in the repo folder; each step ONLY after your go

What changed (local files, nothing committed): tools/keep_vm_tunnel.ps1 (the loop no longer dies on ssh's stderr; logs exit code + reason, backs off, one "VM unreachable since ..." line per hour), tools/register_vm_tunnel_task.ps1 (task runs through conhost --headless = no window), NEW tools/keep_attended_dashboard.ps1 + tools/register_attended_dashboard_task.ps1 (PC dashboard watchdog, same hidden launcher).
The VM 172.26.37.20 itself is still down (IT): these steps do not fix that; the tunnel connects by itself once the VM answers.
Do NOT run these while a production create is running. None of them stops the running PC dashboard.

DONE 2026-12-15 10:09 local (owner's go "Go, Production"): steps 1 and 2 applied and checked. Both tasks Running via conhost --headless, no windows; watchdog found the dashboard on 8012 (PID 44852) and left it alone. A manual `start_attended_dashboard.ps1 -Restart` still works with the watchdog registered (it waits while a dashboard python is alive).

## Step 1 - PC: re-register the VM tunnel task with the hidden launcher (replaces SurfaceOnboarding-VmTunnel; no password)

    powershell -ExecutionPolicy Bypass -File tools/register_vm_tunnel_task.ps1 -WhatIf
    powershell -ExecutionPolicy Bypass -File tools/register_vm_tunnel_task.ps1

Expect a warning "The VM 172.26.37.20 does not answer now ..." (VM down), then "Registered and started SurfaceOnboarding-VmTunnel (replaced 1 running loop(s))". Check: `Get-Content $env:LOCALAPPDATA/SurfaceOnboarding/vm-tunnel.log -Tail 5`.
Undo: `powershell -ExecutionPolicy Bypass -File tools/register_vm_tunnel_task.ps1 -Remove`

## Step 2 - PC: register the PC dashboard watchdog (new task SurfaceOnboarding-Dashboard). -Mode is YOUR choice

Production = every automatic start opens the guarded production create path (-ProductionSessions, as you start it today); DevOnly = closed. Never -Restart, never -RemoteStart.

    powershell -ExecutionPolicy Bypass -File tools/register_attended_dashboard_task.ps1 -Mode Production -PythonPath .venv-renewal-playwright/Scripts/python.exe -WhatIf
    powershell -ExecutionPolicy Bypass -File tools/register_attended_dashboard_task.ps1 -Mode Production -PythonPath .venv-renewal-playwright/Scripts/python.exe

Expect "Registered and started SurfaceOnboarding-Dashboard (mode Production)". With the dashboard already up, the log only says "dashboard is listening ... (PID ...)": `Get-Content $env:LOCALAPPDATA/SurfaceOnboarding/dashboard-watchdog.log -Tail 5`.
From the next sign-in it starts the dashboard hidden and opens it in the automation Chrome window; you sign in (SSO) yourself, BackOffice SSO + MFA stay yours. You can close this PowerShell tab afterwards.
Undo: `powershell -ExecutionPolicy Bypass -File tools/register_attended_dashboard_task.ps1 -Remove` (stops the watchdog only; the dashboard keeps running)


# Dashboard down 2026-12-14: VM 172.26.37.20 does not answer (ssh 22 and 8443) - run ONLY after your go (PC tab, PowerShell)

Diagnosis (read-only, 2026-12-14 ~09:55 local): the tunnel task SurfaceOnboarding-VmTunnel is running and retries every 5 min, but nothing listens on 127.0.0.1:8443 and the VM gives no answer on TCP 22, TCP 8443 or ping. FortiClient VPN is up (Ethernet 4, route 172.26.0.0/16). Failing without a break since 2026-12-13 20:48. Start-ScheduledTask will NOT help.

## Step A - you: disconnect and reconnect the Pentera FortiClient VPN, then tell Claude "reconnected" (Claude re-tests port 22)

## Step B - PC, only once port 22 answers: is the dashboard running, which release is active (one password prompt, no sudo)

    ssh -t workato@172.26.37.20 "systemctl is-active surface-onboarding-dashboard nginx; readlink /opt/surface-onboarding/app; uptime"

Expect two "active" lines, then app-r45-staged-20261210 (r45 activated) or app-r44-staged-20261210 (r45 only staged), then the uptime. Paste the output to Claude.

If port 22 still gives no answer after the VPN reconnect, the VM itself is off or unreachable: it has to be powered on from the virtualisation console (IT). Nothing here can fix that.

Re-test after the VPN reconnect (2026-12-14 ~10:00 local): STILL no answer from 172.26.37.20 (22, 8443, ping). The VPN path works: the gateway 172.26.0.1 answers ping. The other lab VM 172.26.37.12 does not answer either. So the VM (or its host/segment) is down: ask IT to check and power on 172.26.37.20. Once it answers, run Step B above.

## While the VM is down: CO-0895 from the PC's own dashboard (the create runs on the PC anyway) - each ONLY after your go

The PC's Redash clone is fresh (collected 2026-12-14 17:51 UTC); only the push to the VM fails.

Step C - Claude runs (read-only Salesforce reads through the PC's sf alias, no browser, no write): `production_review_inputs("CO-0895")` and the duplicate check against the PC's clone.

Step C result (2026-12-14): CO-0895 is Case 3 (Surface + CE), duplicate check clear, but its term starts 2027-01-01, so the production create opens only from 2026-12-30 (timing gate).
Owner decision 2026-12-14: early activation is now allowed for Case 3 (uncommitted change). On the CO-0895 page tick "Early activation (CSM exception)", then click "Onboard in production" - only after Claude reports the full test suite green.

2026-12-14 after the first run stopped (duplicate_check_stale, nothing created): ONE duplicate check per run now. Restart the PC dashboard (PC PowerShell tab, repo folder), then re-open CO-0895 and click "Onboard in production" only after Claude reports the full suite green (the early activation is already recorded on the approval):

    powershell -ExecutionPolicy Bypass -File tools/start_attended_dashboard.ps1 -Restart -ProductionSessions -PythonPath .venv-renewal-playwright/Scripts/python.exe

Step D - PC PowerShell tab in the repo folder: start the PC dashboard with the production create path open (no -RemoteStart). Then sign in at http://127.0.0.1:8012/login in the automation Chrome window (you type your own sign-in; never paste it to Claude) and open the CO-0895 page from the queue.

    powershell -ExecutionPolicy Bypass -File tools/start_attended_dashboard.ps1 -ProductionSessions -PythonPath .venv-renewal-playwright/Scripts/python.exe


# Release r45 to the VM (main 8d4f6bc: identity clone check also uses the route's tenant name) - 3 steps, each ONLY after the owner's go (PC tab, PowerShell; 2026-12-10)

Pentera VPN on. NEW PC PowerShell tab. `workato` password (and the sudo password where sudo appears), typed by you; never paste them to Claude.
Archive: surface-onboarding-r45-8d4f6bc.tar.gz, SHA-256 C71CA7E292A01F3AAF4287DE6BA3AC1F5D92C466F45869D1451F8BF166662310, 1,918,440 bytes, 485 members, unpacked 7,703,717 (cap 8 MiB), LF only, checker passed. docs/ and diagrams/ are left out.

## Step 1 - PC: upload the archive, its checksum and the two scripts (two password prompts)

    ssh workato@172.26.37.20 'mkdir -p /tmp/r45-upload'
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r45-8d4f6bc.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r45-8d4f6bc.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step36a_vm_stage_r45.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step36b_vm_activate_r45.sh" workato@172.26.37.20:/tmp/r45-upload/

Expect four "100%" lines.

## Step 2 - PC (runs on the VM): stage r45 and run its tests; NOTHING is activated

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r45-upload/_step36a_vm_stage_r45.sh"

Expect: checksum OK, "no absolute or .. paths", CR check "none", the suite ending "OK (skipped=...)", both guards passing, and "app" still -> app-r44-staged-20261210. Paste the output to Claude before step 3.

## Step 3 - PC (runs on the VM): activate r45 (restarts only the dashboard)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r45-upload/_step36b_vm_activate_r45.sh"

Expect: app -> app-r45-staged-20261210, dashboard active, GET / -> 200, POST / -> 403/405, direct dashboard -> 4xx.
Rollback (back to r44, any time):

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r45-upload/_step36b_vm_activate_r45.sh rollback"


# Release r44 to the VM (main bb93108: CE term of a co-termed upsell deal) - 3 steps, each ONLY after the owner's go (PC tab, PowerShell; 2026-12-10)

Pentera VPN on. NEW PC PowerShell tab. `workato` password (and the sudo password where sudo appears), typed by you; never paste them to Claude.
Archive: surface-onboarding-r44-bb93108.tar.gz, SHA-256 86A7A2B740BC1E56409E833005FE15491481DA87A3C1F8B21D6B646177436F92, 1,915,214 bytes, 482 members, unpacked 7,685,544 (cap 8 MiB), LF only, checker passed. docs/ and diagrams/ are left out.

## Step 1 - PC: upload the archive, its checksum and the two scripts (two password prompts)

    ssh workato@172.26.37.20 'mkdir -p /tmp/r44-upload'
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r44-bb93108.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r44-bb93108.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step35a_vm_stage_r44.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step35b_vm_activate_r44.sh" workato@172.26.37.20:/tmp/r44-upload/

Expect four "100%" lines.

## Step 2 - PC (runs on the VM): stage r44 and run its tests; NOTHING is activated

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r44-upload/_step35a_vm_stage_r44.sh"

Expect: checksum OK, "no absolute or .. paths", CR check "none", the suite ending "OK (skipped=...)", both guards passing, and "app" still -> app-r43-staged-20261209. Paste the output to Claude before step 3.

## Step 3 - PC (runs on the VM): activate r44 (restarts only the dashboard)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r44-upload/_step35b_vm_activate_r44.sh"

Expect: app -> app-r44-staged-20261210, dashboard active, GET / -> 200, POST / -> 403/405, direct dashboard -> 4xx.
Rollback (back to r43, any time):

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r44-upload/_step35b_vm_activate_r44.sh rollback"


# Release r43 to the VM (main cace728: CE-only country fix + twice-a-day clone) - 3 steps, each ONLY after the owner's go (PC tab, PowerShell; 2026-12-09)

Pentera VPN on. NEW PC PowerShell tab. `workato` password (and the sudo password where sudo appears), typed by you; never paste them to Claude.
Archive: surface-onboarding-r43-cace728.tar.gz, SHA-256 8FD6D43EB1AFCB640A3DC70563A63CAF7D91F1625A572645158A793D235B3306, 1,908,687 bytes, 479 members, unpacked 7,655,141 (cap 8 MiB), LF only, checker passed. docs/ and diagrams/ are left out (documentation only; nothing reads them).

## Step 1 - PC: upload the archive, its checksum and the two scripts (two password prompts)

    ssh workato@172.26.37.20 'mkdir -p /tmp/r43-upload'
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r43-cace728.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r43-cace728.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step34a_vm_stage_r43.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step34b_vm_activate_r43.sh" workato@172.26.37.20:/tmp/r43-upload/

Expect four "100%" lines.

## Step 2 - PC (runs on the VM): stage r43 and run its tests; NOTHING is activated

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r43-upload/_step34a_vm_stage_r43.sh"

Expect: checksum OK, "no absolute or .. paths", CR check "none", the suite ending "OK (skipped=...)", both guards passing, and "app" still -> app-r42-staged-20261207. Paste the output to Claude before step 3.

## Step 3 - PC (runs on the VM): activate r43 (restarts only the dashboard)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r43-upload/_step34b_vm_activate_r43.sh"

Expect: app -> app-r43-staged-20261209, dashboard active, GET / -> 200, POST / -> 403/405, direct dashboard -> 4xx. CO-0883's country shows after the VM's NEXT refresh (needs the VM Salesforce session; else `surface-sf-login`).
Rollback (back to r42, any time):

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r43-upload/_step34b_vm_activate_r43.sh rollback"


# Test VLAN 35 -> Redash from the VM WITHOUT moving its working network (2026-12-09) - each step ONLY after the owner's go

Idea: keep Network adapter 1 on VLAN 226 (SSH, LAN page, PC push keep working). Add a temporary SECOND adapter on VLAN 35; the script puts only
that adapter in a private network namespace, gets a VLAN 35 address by DHCP, tests HTTPS to redash.pentera.io from there, then cleans up.
No Redash key, no credential, status codes only. IT ticket (docs/67) is still open: this is your call; consider noting the test in the ticket.
Pentera VPN on. NEW PC PowerShell tab for each step. `workato` password, then sudo password, typed by you.

## Step 1 - PC: upload the script and run the read-only check (changes nothing)

    ssh workato@172.26.37.20 'mkdir -p /tmp/vlan35'
    scp "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step33_vm_vlan35_probe.sh" workato@172.26.37.20:/tmp/vlan35/
    ssh -t workato@172.26.37.20 "sudo bash /tmp/vlan35/_step33_vm_vlan35_probe.sh check"

Expect: ens192 UP 172.26.37.20, default via ens192, netplan configures ens192 only, a DHCP client (dhclient or dhcpcd), both hosts 000.
Paste the output to Claude. If netplan matches all adapters (e.g. `en*` with dhcp4), STOP: a new adapter would change the main routes.

## Step 2 - vCenter: add a second adapter on VLAN 35 (adapter 1 stays VLAN 226)

CSEIL | Surface Workato > ACTIONS > Edit Settings > ADD NEW DEVICE > Network Adapter > New Network: Browse > VLAN 35 > OK;
Adapter type VMXNET 3; Connected ticked > OK. Check that Network adapter 1 still says VLAN 226.

## Step 3 - PC: run the probe (moves only the new adapter; cleans up by itself)

    ssh -t workato@172.26.37.20 "sudo bash /tmp/vlan35/_step33_vm_vlan35_probe.sh probe"

Expect: a "lease:" line (VLAN 35 address/gateway), then per address "VLAN35 -> xxx   VLAN226 -> 000", then "namespace removed" and the
default route still via ens192. VLAN35 302/200/401/403 = VLAN 35 reaches Redash; 000 = it does not. Paste the output to Claude.

## Step 4 - vCenter: remove the second adapter

Edit Settings > hover Network adapter 2 > click the X > OK. Network adapter 1 stays VLAN 226, Connected.


# Release r42 to the VM (current main 71a6e58) - 3 steps, each ONLY after the owner's go (PC tab, PowerShell; 2026-12-07)

Pentera VPN on. NEW PC PowerShell tab. `workato` password (and the sudo password where sudo appears), typed by you; never paste them to Claude.
Archive: surface-onboarding-r42-71a6e58.tar.gz, SHA-256 23AE22C3A465606B0D7204133EEC70A3B71FBE3D432065EC14E0F9141CC5C785, 1,887,725 bytes, unpacked 7,581,327 (cap 8 MiB), LF only, checker passed. docs/ and diagrams/ are left out (documentation only; nothing reads them).

## Step 1 - PC: upload the archive, its checksum and the two scripts (two password prompts)

    ssh workato@172.26.37.20 'mkdir -p /tmp/r42-upload'
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r42-71a6e58.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r42-71a6e58.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step32a_vm_stage_r42.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step32b_vm_activate_r42.sh" workato@172.26.37.20:/tmp/r42-upload/

Expect four "100%" lines.

## Step 2 - PC (runs on the VM): stage r42 and run its tests; NOTHING is activated

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r42-upload/_step32a_vm_stage_r42.sh"

Expect: checksum OK, "no absolute or .. paths", CR check "none", the suite ending "OK (skipped=...)", both guards passing, and "app" still -> app-r39-staged-20261027. Paste the output to Claude before step 3.

## Step 3 - PC (runs on the VM): activate r42 (restarts only the dashboard)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r42-upload/_step32b_vm_activate_r42.sh"

Expect: app -> app-r42-staged-20261207, dashboard active, GET / -> 200, POST / -> 403/405, direct dashboard -> 4xx. Then reload https://localhost:8443 in Chrome.
Rollback (back to r39, any time):

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r42-upload/_step32b_vm_activate_r42.sh rollback"


# Why does https://172.26.37.20:8443/ give 502 after sign-in? Read-only check (PC tab, PowerShell; 2026-12-07) - resolved itself (worked a few minutes later)

Pentera VPN on. NEW PC PowerShell tab. `workato` password, then sudo password, typed by you. Changes nothing.
Shows the last nginx errors, where each enabled site sends requests, whether the dashboard and nginx run, and what listens on 8000/8443.

    ssh -t workato@172.26.37.20 'sudo tail -n 15 /var/log/nginx/error.log; echo ---; sudo grep -REn proxy_pass\|listen /etc/nginx/sites-enabled/; echo ---; systemctl is-active surface-onboarding-dashboard nginx; sudo ss -ltnp | grep -E :8000\|:8443'

Paste the output lines to Claude.


# Sign in to Salesforce on the VM so its data refreshes again (PC tab, PowerShell) - interim until the integration user exists

Pentera VPN on. NEW PC PowerShell tab. `workato` password, then sudo password. The script prints a URL: open it in your own Chrome and do SSO + MFA there. The session lives in VM memory only (lost on a VM reboot or when Salesforce expires it).

    ssh -t -L 1717:127.0.0.1:1717 workato@172.26.37.20 "sudo /usr/local/sbin/surface-sf-login"

Expect status 0. Within 10 minutes the VM page banner should show today's data.


# Reset your password for https://172.26.37.20:8443/ (PC tab, PowerShell; 2026-12-07) - DONE 2026-12-07

Username = milton.stevenson@pentera.io. Pentera VPN on. NEW PC PowerShell tab. Changes only your line in the VM's nginx password file (/etc/nginx/surface-onboarding/htpasswd); Elad's entry and everything else stay. No reload needed.

Step 1 - upload the helper script to the VM /tmp (asks the `workato` password):

    scp "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step16a_vm_lan_users.sh" workato@172.26.37.20:/tmp/

Step 2 - set the new password (asks the `workato` password, then the sudo password, then the NEW dashboard password twice; 14+ characters; nothing is shown while typing):

    ssh -t workato@172.26.37.20 'sudo sh /tmp/_step16a_vm_lan_users.sh add milton.stevenson@pentera.io'

Expect: "stored a bcrypt hash for milton.stevenson@pentera.io" and "entries: 2". Never paste the password to Claude.
Then open https://172.26.37.20:8443/ (accept the certificate warning) and sign in with milton.stevenson@pentera.io + the new password.


# Fix the VM allow-list: drop the word "viewer" from Elad's line (PC tab, PowerShell; 2026-12-07) - DONE 2026-12-07 18:51 (backup users.txt.bak-20261207)

Cause: the VM runs r39. Its users-file reader accepts only `email` or `email operator`; the Nov 19 line `elad.mendel@pentera.io viewer` makes the whole file invalid, so the VM dashboard admits nobody (fail closed). In r39 a line with no role IS viewer, so Elad stays read-only.
Pentera VPN on. NEW PC PowerShell tab. Password prompts = the `workato` password, then the sudo password, typed by you. Makes a backup first, changes one line, prints the file. No restart needed (the dashboard re-reads the file on every request).

    ssh -t workato@172.26.37.20 'sudo cp -p /etc/surface-onboarding/users.txt /etc/surface-onboarding/users.txt.bak-20261207 && sudo sed -i s/^elad.mendel@pentera.io[[:space:]][[:space:]]*viewer[[:space:]]*$/elad.mendel@pentera.io/ /etc/surface-onboarding/users.txt && sudo cat /etc/surface-onboarding/users.txt && sudo ls -l /etc/surface-onboarding/users.txt*'

Expect two lines: `milton.stevenson@pentera.io` and `elad.mendel@pentera.io`, then the file and its .bak-20261207 copy (both root surface-onboarding, -rw-r-----). Then reload https://localhost:8443 in Chrome.
Undo: ssh -t workato@172.26.37.20 'sudo cp -p /etc/surface-onboarding/users.txt.bak-20261207 /etc/surface-onboarding/users.txt'


# Why does https://localhost:8443 say "not on the dashboard allow-list"? Read-only check (PC tab, PowerShell; 2026-12-07)

Pentera VPN on. NEW PC PowerShell tab (not the tunnel window). Password prompts = the `workato` password, then the sudo password, typed by you. Changes nothing.
Shows the VM allow-list (e-mails and roles only), which e-mail the tunnel site sends, which allow-list settings the dashboard service uses, and the files in /etc/surface-onboarding. No passwords or secrets are printed.

    ssh -t workato@172.26.37.20 'sudo cat /etc/surface-onboarding/users.txt; echo ---; sudo grep -rn X-Forwarded-Email /etc/nginx/sites-enabled/; echo ---; systemctl cat surface-onboarding-dashboard | grep -E ALLOWED_USERS\|OPERATORS\|USERS_FILE; echo ---; sudo ls -l /etc/surface-onboarding/'

Paste the output lines to Claude.


# Can the VM reach builds.pentera.io? Read-only check (PC tab, PowerShell; 2026-11-24)

Pentera VPN on. NEW PC PowerShell tab. One password prompt = the `workato` password, typed by you (no sudo). Changes nothing.
Shows how the VM resolves builds.pentera.io and redash.pentera.io and whether HTTPS (443) answers within 8 seconds. Any HTTP code (even 403) means the network path is open; `000` means blocked.

    ssh workato@172.26.37.20 'getent hosts builds.pentera.io redash.pentera.io; for h in builds.pentera.io redash.pentera.io; do echo -n $h:; curl -sS -o /dev/null --max-time 8 -w %{http_code}_%{remote_ip} https://$h/ 2>&1 | tail -1; echo; done'

Paste the output lines to Claude.


# VM access for Elad, step 1: read-only VM check (PC tab, PowerShell; 2026-11-19)

Pentera VPN on. Open a NEW PC PowerShell tab. Password prompts = the `workato` password, then the sudo password, typed in your own window (never paste them to Claude).
Changes nothing. Shows: active release, services, who may sign in (emails only, no hashes), which networks are allowed, which client addresses reached the site, and when the VM last refreshed its data.

    ssh -t workato@172.26.37.20 "readlink /opt/surface-onboarding/app; systemctl is-active surface-onboarding-dashboard nginx surface-onboarding-sf-refresh.timer; echo '--users.txt'; sudo grep -v '^#' /etc/surface-onboarding/users.txt; echo '--htpasswd'; sudo cut -d: -f1 /etc/nginx/surface-onboarding/htpasswd; echo '--lan-allow'; sudo cat /etc/nginx/surface-onboarding/lan-allow.conf; echo '--clients'; sudo awk '{print `$1}' /var/log/nginx/access.log | sort | uniq -c; echo '--data'; ls -l --time-style=+%F_%T /var/lib/surface-onboarding/snapshots/ | tail -3; systemctl list-timers --no-pager | grep surface"

Paste the output lines to Claude.


# VM access for Elad, step 2: add elad.mendel@pentera.io as a viewer (PC tab, PowerShell; 2026-11-19)

Pentera VPN on. Run each line in a NEW PC PowerShell tab (not an already open ssh window). Passwords: `workato`, then sudo, typed by you.

## 2a (PC): upload the password helper to the VM

    scp "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step16a_vm_lan_users.sh" workato@172.26.37.20:/tmp/

Expect a "100%" line.

## 2b (runs on the VM): list Elad as a viewer (read-only), then show the file

    ssh -t workato@172.26.37.20 "sudo sed -i '`$a elad.mendel@pentera.io viewer' /etc/surface-onboarding/users.txt; sudo grep -v '^#' /etc/surface-onboarding/users.txt; sudo ls -l /etc/surface-onboarding/users.txt"

Expect two lines: `milton.stevenson@pentera.io operator` (or your existing line) and `elad.mendel@pentera.io viewer`, file still root-owned. Run it ONCE.

## 2c (runs on the VM): set Elad's VM password (hidden prompt, twice, 14+ characters)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/_step16a_vm_lan_users.sh add elad.mendel@pentera.io; sudo sh /tmp/_step16a_vm_lan_users.sh list"

Expect: "stored a bcrypt hash for elad.mendel@pentera.io" and both emails listed. Give Elad the password directly (call or in person), not by e-mail or chat.

Undo (if ever needed): `sudo sh /tmp/_step16a_vm_lan_users.sh remove elad.mendel@pentera.io` and delete his line from users.txt.

## Step 3 (runs on the VM, read-only): which VPN addresses the site refused

Done 2a-2c on 2026-11-19. A test from this PC (VPN address 10.213.213.17) got 403 before any login: the network allow-list
(10.213.213.1 and .2 only) refuses it. This shows the addresses nginx refused, with counts. Ideally Elad tries the page once first.

    ssh -t workato@172.26.37.20 "sudo grep 'access forbidden' /var/log/nginx/error.log | tail -50 | sed 's/.*client: \([0-9.]*\).*/\1/' | sort | uniq -c"

Paste the output to Claude. Changes nothing.

Result 2026-11-19: `3 10.213.213.17` (this PC, from Claude's test). The VPN no longer hides people behind .1/.2.

## Step 4 (runs on the VM, ONLY with the owner's go): allow the Pentera VPN range 10.213.213.0/24

Keeps a dated backup, checks nginx before reloading, restores the backup if the check fails. Does not restart the dashboard.
Login (email + password) and users.txt still apply on top.

    ssh -t workato@172.26.37.20 "sudo cp -p /etc/nginx/surface-onboarding/lan-allow.conf /etc/nginx/surface-onboarding/lan-allow.conf.bak-20261119 && sudo sed -i 's|^deny all;|allow 10.213.213.0/24;\ndeny all;|' /etc/nginx/surface-onboarding/lan-allow.conf && sudo cat /etc/nginx/surface-onboarding/lan-allow.conf && { sudo nginx -t && sudo systemctl reload nginx && echo RELOADED || { sudo cp -p /etc/nginx/surface-onboarding/lan-allow.conf.bak-20261119 /etc/nginx/surface-onboarding/lan-allow.conf; echo RESTORED; }; }"

Expect the file with `allow 10.213.213.0/24;` before `deny all;`, "syntax is ok", RELOADED. Undo: copy the .bak-20261119 file back and `sudo systemctl reload nginx`.


# Production onboarding from the dashboard: PC tab, PowerShell, repo root (2026-10-23)

CE-only and Surface & Credential Exposure (Case 3) New Product Onboarding. One button, no dry run, no typed CO.
Pentera VPN on. Salesforce SSO sign-in if asked.

## 1. Restart the dashboard (once, loads the new page code)

    cd "C:/Users/Milton Stevenson/Documents/Surface/Workato"
    powershell -File tools/start_attended_dashboard.ps1 -Restart -ProductionSessions -PythonPath .venv-renewal-playwright/Scripts/python.exe

## 2. Open http://127.0.0.1:8012/co/CO-xxxx?env=prod (or /onboard/CO-xxxx)

1. CO must be Approved in Salesforce. Case 3 also needs the confirmed tenant name.
2. Click **Onboard in production** ONCE. Sign in with SSO + MFA in the app.pentera.io window.
3. The progress bar runs: create, readback, UUID write, stage to Account Scanning (CE-only). Case 3 stops after the verified create for your review.
4. Anything other than created and verified: do not click again, paste the result to Claude.


# VM to Redash connectivity test, read-only (PC tab, PowerShell; updated 2026-11-05, IT ticket 16160)

Pentera VPN on. Password prompt = the `workato` VM password, typed in your own window (never paste it to Claude).
Runs on the VM through ssh; sends no key and changes nothing. Do not type into an already open ssh tab: open a new PC tab.
The load balancer's IPs change over time (10.10.24.16 in October, 10.10.26.136 / 10.10.23.228 on 2026-11-04), so this tests every IP the name resolves to right now, plus a route trace.

    ssh workato@172.26.37.20 "for i in `$(getent ahostsv4 redash.pentera.io | awk '{print `$1}' | sort -u); do timeout 6 bash -c '</dev/tcp/'`$i'/443' 2>/dev/null && echo `$i TCP_OK || echo `$i TCP_FAIL; done; curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code} connect=%{time_connect}\n' https://redash.pentera.io/ping; ip route get 10.10.26.136 | head -1; tracepath -n -m 8 10.10.26.136 2>&1 | tail -4"

Expect: every IP TCP_OK, HTTP 200.
Any TCP_FAIL or a curl timeout = the path is still closed. Paste only the output lines to Claude (they go into the ticket 16160 reply).


# Deploy release r38 to the VM (adds "Open this CO on my PC", the Days to start column and the stale-banner fix), 2026-10-27

Pentera VPN on. The `workato` VM password prompts are typed in your own window; never paste them to Claude.
Archive: surface-onboarding-r38-9b2a30e.tar.gz, SHA-256 ABE4009257DF5AB6B96D902CAD3AED23A9F171965698904CB9D5B1A769A278D9 (460 files, LF, checker passed).
The VM runs r36 now (r37 was built but never sent; it is superseded by r38). Stage first (changes nothing live), activate only with the owner's separate go.

## PC tab, step B: upload four files to the VM /tmp/r38-upload (asks the password per command)

    ssh workato@172.26.37.20 "mkdir -p /tmp/r38-upload"
    scp "$env:USERPROFILE/.surface-onboarding/releases/surface-onboarding-r38-9b2a30e.tar.gz" "$env:USERPROFILE/.surface-onboarding/releases/surface-onboarding-r38-9b2a30e.tar.gz.sha256" workato@172.26.37.20:/tmp/r38-upload/
    scp "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step27a_vm_stage_r38.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step27b_vm_activate_r38.sh" workato@172.26.37.20:/tmp/r38-upload/

Expect "100%" lines.

## PC tab (runs on the VM), step C: stage r38 (checksum, unpack, CR check, full suite and guards; activates nothing)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r38-upload/_step27a_vm_stage_r38.sh"

Expect: checksum OK, "no absolute or .. paths", "none" for CR bytes, suite OK, both guards pass, "staged only; nothing activated".
Any "stop here" or suite failure: stop and paste the output to Claude.

## PC tab (runs on the VM), step D: activate r38 (ONLY after the owner's go)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r38-upload/_step27b_vm_activate_r38.sh"

Expect: GET / 200, POST / 403 or 405, direct dashboard without secret 4xx. Rollback to r36:

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r38-upload/_step27b_vm_activate_r38.sh rollback"

## PC, step E: check the button

1. PC dashboard running and signed in (restart command at the top of this file), VPN on, tunnel task running.
2. Open https://localhost:8443/ (the VM), open a production CO page, find the card "Production readiness".
3. Click "Open this CO on my PC": the PC dashboard CO page opens (http://127.0.0.1:8012/onboard/CO-xxxx).
4. A real create is a separate owner go per CO.


# VM refreshes its own Salesforce data from YOUR attended sign-in (owner decision 2026-10-27), PC tab

Pentera VPN on. Passwords (workato, then sudo) are typed in your own window, never pasted to Claude. No new release is needed: the
refresher, the unit templates and the Salesforce CLI are already on the VM (r38 active). Port 1717 on the PC must be free while you sign in.

## Step 1 (PC): upload the installer (asks the password per command)

    scp "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step28a_vm_install_sf_login_and_refresh.sh" workato@172.26.37.20:/tmp/

## Step 2 (runs on the VM): install the login program, the logout program, the refresh timer and the approval marker

    ssh -t workato@172.26.37.20 "sudo sh /tmp/_step28a_vm_install_sf_login_and_refresh.sh install https://pentera.my.salesforce.com"

Expect: "ok", the five listed files, "enabled" and "active" for the timer. Undo everything: same script with `revert`.

## Step 3: sign in (do this after every VM reboot; the session lives only in the VM's memory)

    ssh -t -L 1717:127.0.0.1:1717 workato@172.26.37.20 "sudo /usr/local/sbin/surface-sf-login"

1. Keep this window open. It prints a long https://... URL.
2. Open that URL in the Chrome where you are signed in to SSO; complete SSO and MFA there.
3. The window then prints a status 0 line and starts one refresh. Browser message "localhost refused to connect" afterwards is normal.

## Step 4: check

    ssh -t workato@172.26.37.20 "sudo sh /tmp/_step28a_vm_install_sf_login_and_refresh.sh status"

Then open https://localhost:8443/ : the banner "Data as of ..." should show today's time and the queue the current COs.
End the session on purpose: `ssh -t workato@172.26.37.20 "sudo /usr/local/sbin/surface-sf-logout"`.


# VM Salesforce refresh cadence: every 30 minutes instead of 10 (owner decision 2026-10-27), PC tab

Each refresh costs about 3 minutes of CPU, so 10 minutes keeps the VM busy a third of the time. Only the timer interval changes (a systemd drop-in).

    scp "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step28b_vm_sf_refresh_cadence.sh" workato@172.26.37.20:/tmp/
    ssh -t workato@172.26.37.20 "sudo sh /tmp/_step28b_vm_sf_refresh_cadence.sh 30"

Expect: "drop-in: OnUnitActiveSec=30min", timer enabled and active, next run listed. Undo: same script with `reset`. Look: `show`.


# Deploy release r39 to the VM (VM page parity: identity check, create records, no dead Sign out), 2026-10-27

Pentera VPN on. The `workato` and `sudo` passwords are typed in your own window, never pasted to Claude.
Archive: surface-onboarding-r39-a910fb4.tar.gz, SHA-256 1DF9D05CA727F61DAA664876E0EA6BBF09B63D01A1D0D2E3F7D783F37F6495DF (466 files, LF, checker passed).
The VM runs r38 now. Stage first (activates nothing), activate only with the owner's separate go. Rollback goes back to r38.

## Step B (PC tab): upload four files

    ssh workato@172.26.37.20 "mkdir -p /tmp/r39-upload"
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r39-a910fb4.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r39-a910fb4.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step29a_vm_stage_r39.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step29b_vm_activate_r39.sh" workato@172.26.37.20:/tmp/r39-upload/

## Step C (runs on the VM): stage (checksum, unpack, CR check, full suite, guards; activates nothing)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r39-upload/_step29a_vm_stage_r39.sh"

## Step D (ONLY after the owner's go): activate

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r39-upload/_step29b_vm_activate_r39.sh"

Expect GET / 200, POST / 403 or 405, direct dashboard 4xx. Rollback:

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r39-upload/_step29b_vm_activate_r39.sh rollback"

## Step E (PC tab): push the create records now instead of waiting for the hourly task, then compare

    powershell -Command "Start-ScheduledTask -TaskName SurfaceOnboarding-CloneToVm"

Check %LOCALAPPDATA%/SurfaceOnboarding/clone-push/clone-push.log: expect `records_push ssh_exit=0 result=ingested-records snapshot-...`.
The next VM Salesforce refresh (every 10 minutes until the 30-minute cadence is applied) publishes the identity inputs.
Then compare https://localhost:8443/ with http://127.0.0.1:8012/: CO-0813, CO-0806, CO-0757 get the same Clear / blocked chips, Created counts match, the Create column shows Verified. The Approval column stays "Unavailable on this server" on the VM by design.


# Deploy release r40 to the VM (VM queue parity part 2: Approval column, UUID and stage logs), 2026-10-27

Pentera VPN on. The `workato` and `sudo` passwords are typed in your own window, never pasted to Claude.
Archive: surface-onboarding-r40-b73f302.tar.gz, SHA-256 43825C27BF6EF9D3C522C4116923D8906AEB6C32ECF63BDE8DC05104D196A812 (468 files, LF, checker passed).
The VM runs r39 now. Stage first (activates nothing), activate only with the owner's separate go. Rollback goes back to r39.

## Step B (PC tab): upload four files

    ssh workato@172.26.37.20 "mkdir -p /tmp/r40-upload"
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r40-b73f302.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r40-b73f302.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step30a_vm_stage_r40.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step30b_vm_activate_r40.sh" workato@172.26.37.20:/tmp/r40-upload/

## Step C (runs on the VM): stage

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r40-upload/_step30a_vm_stage_r40.sh"

## Step D (ONLY after the owner's go): activate

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r40-upload/_step30b_vm_activate_r40.sh"

Rollback: same script with `rollback`.

## Step E (PC tab): push records, approvals copy and logs now, then reload both pages (Ctrl+F5 on each)

    powershell -Command "Start-ScheduledTask -TaskName SurfaceOnboarding-CloneToVm"

Log: %LOCALAPPDATA%/SurfaceOnboarding/clone-push/clone-push.log, expect `records_push ssh_exit=0 result=ingested-records snapshot-...`.
The VM Approval column should now say Used / None / Valid to MM-DD instead of "Unavailable on this server", and the onboarded line should read "Account UUID written and read back". CO-0813 and the other "Not checked" COs need one VM Salesforce refresh after r39 (every 10 minutes).


# Deploy release r41 to the VM (supersedes r40: parity part 2, review fixes, VM-started run) and switch things on, 2026-10-28

Pentera VPN on. The `workato` and `sudo` passwords are typed in your own window (or in the Terminal-panel tabs Claude starts), never pasted to Claude.
Archive: surface-onboarding-r41-5e6984c.tar.gz, SHA-256 0CE99BC9888355B89A415E4201FD12D9DDAAFFB8DF0CEB959C96D9A8519B5018 (477 files, LF, checker passed).
The VM runs r39 now (r40 was never sent). Stage first (activates nothing); activate only with the owner's separate go. Rollback goes back to r39.

## Step B (PC tab): upload four files

    ssh workato@172.26.37.20 "mkdir -p /tmp/r41-upload"
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r41-5e6984c.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r41-5e6984c.tar.gz.sha256" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step31a_vm_stage_r41.sh" "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step31b_vm_activate_r41.sh" workato@172.26.37.20:/tmp/r41-upload/

## Step C (runs on the VM): stage

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r41-upload/_step31a_vm_stage_r41.sh"

## Step D (ONLY after the owner's go): activate

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r41-upload/_step31b_vm_activate_r41.sh"

Rollback: same script with `rollback`.

## Step E (PC tab): push records, approvals copy and write logs now, then reload both pages (Ctrl+F5)

    powershell -Command "Start-ScheduledTask -TaskName SurfaceOnboarding-CloneToVm"

Expect in %LOCALAPPDATA%/SurfaceOnboarding/clone-push/clone-push.log: `records_push ssh_exit=0 result=ingested-records snapshot-...`.
The VM page then shows Approval Used/None and "Account UUID written and read back" like the PC page.

## Optional, each with its own go (upload each script to /tmp first with scp, as in step B)

    ssh -t workato@172.26.37.20 "sudo sh /tmp/_step28b_vm_sf_refresh_cadence.sh 30"          # refresh every 30 minutes instead of 10
    ssh -t workato@172.26.37.20 "sudo sh /tmp/_step28c_vm_hide_sf_session_from_dashboard.sh install"   # hide the Salesforce session from the dashboard unit

## VM-started onboarding run (docs/62), only after step D and with your go for each line

1. VM switch ON (the ONE owner e-mail): `ssh -t workato@172.26.37.20 "sudo sh /tmp/_step28d_vm_remote_start_switch.sh on milton.stevenson@pentera.io"`
2. PC dashboard restart with the switch (SSO sign-in again afterwards): `powershell -File tools/start_attended_dashboard.ps1 -Restart -ProductionSessions -RemoteStart -PythonPath .venv-renewal-playwright/Scripts/python.exe`
3. On the VM page, open an Approved CE-only or Case 3 CO and click "Start onboarding on my PC". Within about 20 seconds your PC opens a NEW Chrome window: sign in with SSO and MFA there (a fresh profile every time). The PC dashboard CO page shows the progress.
4. Switch OFF any time: `... _step28d_vm_remote_start_switch.sh off` and restart the PC dashboard without `-RemoteStart`.
