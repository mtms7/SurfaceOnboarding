# r53 for the new VM 2026-12-29: viewers see the same tenant details as the super admin (tenant ID, quota, scan time and duration, ...)

Release surface-onboarding-r53-9e47c32.tar.gz, SHA-256 80D992795C1B40E01AA5CA408DAB0AC44B5C360842F603B35669E4FAD1BBAC95. Starts from r52.
Every command asks for the passphrase of your SSH key; the sudo ones then ask for the VM password. Type them in the terminal only, promptly.

0. DONE 2026-12-29 (checksums match); repeat only if the VM was rebooted. Upload and compare (PC tab). Expected: script 3c57f7127ad0..., archive 80d992795c1b..., .sha256 bbfc05ae0c16..., app r52:
```powershell
scp -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -r "C:/Users/Milton Stevenson/.surface-onboarding/releases/r53-upload" surface-oi@192.168.35.200:/tmp/ ; ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 surface-oi@192.168.35.200 "sha256sum /tmp/r53-upload/*; readlink /opt/surface-onboarding/app"
```
1. DONE 2026-12-30 02:19 UTC (STAGED). Stage (PC tab; about 6 min, runs in the background on the VM, nothing activated):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r53-upload/_step47_newvm_r53.sh stage"
```
2. DONE 2026-12-30 02:27 UTC (r53 LIVE). Activate (PC tab; only after "STAGED"; restarts only the VM dashboard, everyone signs in again; no new Salesforce query):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r53-upload/_step47_newvm_r53.sh activate"
```
3. DONE 2026-12-29 (they match). Private window, as `milton.viewer`: Tenants -> search a customer -> Details; compare with your own Tenants page.
4. DONE 2026-12-29 (ON, owner mmachados). Is the onboarding switch still on? (PC tab; read-only, no VM password; replaces the r49 script, whose copy in /tmp is gone.) Expected: REMOTE_START=1,
   REMOTE_START_OWNER=mmachados, ActiveState=active, NeedDaemonReload=no, and remote-start.conf in DropInPaths:
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 surface-oi@192.168.35.200 "grep REMOTE_START /etc/systemd/system/surface-onboarding-dashboard.service.d/remote-start.conf; systemctl show surface-onboarding-dashboard -p ActiveState -p NeedDaemonReload -p DropInPaths"
```

Undo (PC tab; back to r52):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r53-upload/_step47_newvm_r53.sh rollback"
```

---

# r52 for the new VM 2026-12-29: viewers also get Tenants (search) and Approvals; Users page for the super admin (replaces r51: skip r51's step 2)

Release surface-onboarding-r52-ba7da10.tar.gz, SHA-256 FC5CB2F687104580CF889D9FD5FBB426D2B47F6A16372948F10DFB0325C575D6.
Every command asks for the passphrase of your SSH key; the sudo ones then ask for the VM password. Type them in the terminal only, promptly.

0. DONE 2026-12-29 (checksums match); repeat only if the VM was rebooted. Upload and compare (PC tab). Expected: script 9fd51b56cc27..., archive fc5cb2f68710..., .sha256 efead335dc37...:
```powershell
scp -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -r "C:/Users/Milton Stevenson/.surface-onboarding/releases/r52-upload" surface-oi@192.168.35.200:/tmp/ ; ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 surface-oi@192.168.35.200 "sha256sum /tmp/r52-upload/*; readlink /opt/surface-onboarding/app"
```
1. DONE 2026-12-30 01:52 UTC (STAGED). Stage (PC tab; about 6 min, runs in the background on the VM, nothing activated):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r52-upload/_step46_newvm_r52.sh stage"
```
2. DONE 2026-12-30 02:00 UTC (r52 LIVE). Activate (PC tab; only after "STAGED"; restarts only the VM dashboard, everyone signs in again). **The next Salesforce refresh, within
   about 10 minutes, is the first live run of the two new read-only queries:**
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r52-upload/_step46_newvm_r52.sh activate"
```
3. (REPLACED: use step 4 of the r53 section; this file is gone from /tmp.) Check the remote-start switch is still on (PC tab):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r49-upload/_step43b_newvm_remote_start_switch.sh status"
```
4. Browser, https://192.168.35.200:8443 as `mmachados`: Users (under Administration) -> Add a user -> `hariessh`, role viewer, a temporary password
   that you choose. Send that password only through an approved secret channel.
5. Private window, as `milton.viewer`: the menu shows Onboarding, Tenants, Approvals; no button starts anything.

Undo (PC tab; goes back to the release that was active before):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r52-upload/_step46_newvm_r52.sh rollback"
```

---

# (REPLACED BY r52, staged only) r51 for the new VM 2026-12-29: the view-only pages for viewers (Omri), and plain words when the PC is offline

Release surface-onboarding-r51-45619ef.tar.gz, SHA-256 E00B3D93DD1093032EAA25064E738BCA73DDE870E97224279A10346F68C4D367.
Every command asks for the passphrase of your SSH key; the sudo ones then ask for the VM password. Type them in the terminal only.

0. DONE 2026-12-29 (checksums match); repeat only if the VM was rebooted. Upload and compare (PC tab). The first line must be the script, the second must start with e00b3d93dd10:
```powershell
scp -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -r "C:/Users/Milton Stevenson/.surface-onboarding/releases/r51-upload" surface-oi@192.168.35.200:/tmp/
```
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 surface-oi@192.168.35.200 "sha256sum /tmp/r51-upload/*; readlink /opt/surface-onboarding/app"
```
1. DONE 2026-12-30 01:04 UTC (STAGED). Stage (PC tab; about 5 min, runs in the background on the VM, nothing activated):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r51-upload/_step45_newvm_r51.sh stage"
```
2. Activate (PC tab; only after "STAGED"; restarts only the VM dashboard, everyone signs in again). **The next Salesforce refresh, within about
   10 minutes, is the first live run of the two new read-only queries:**
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r51-upload/_step45_newvm_r51.sh activate"
```
3. (REPLACED: use step 4 of the r53 section; this file is gone from /tmp.) Check the remote-start switch is still on (PC tab):
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r49-upload/_step43b_newvm_remote_start_switch.sh status"
```
4. In a private window: https://192.168.35.200:8443 as `milton.viewer`. Expected: "Onboarding overview", one menu item, three lists.
   Before the first refresh: Done shows a dash and nothing reads "Ready".

Undo (PC tab). After it, records from the PC are refused until one Salesforce refresh has run on r50:
```powershell
ssh -i "C:/Users/Milton Stevenson/.ssh/surface_oi_admin_ed25519" -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r51-upload/_step45_newvm_r51.sh rollback"
```

---

# CO-0913 `request_pending` 2026-12-28: switch remote start back on, on this PC (and keep it on after automatic restarts)

DONE 2026-12-28 21:55 UTC (both steps; the PC polls the VM again). To repeat: run both in a PC tab, in this order, while no onboarding is running.

1. Register the watchdog with remote start (replaces the old watchdog; the dashboard is not touched):
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/register_attended_dashboard_task.ps1" -Mode Production -PythonPath ".venv-renewal-playwright/Scripts/python.exe" -RemoteStart -RemoteStartOperator mmachados
```
2. Restart the PC dashboard with remote start:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/start_attended_dashboard.ps1" -Restart -ProductionSessions -PythonPath "C:/Users/Milton Stevenson/Documents/Surface/Workato/.venv-renewal-playwright/Scripts/python.exe" -RemoteStart -RemoteStartOperator mmachados
```
Undo step 1 (watchdog without remote start, as before):
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/register_attended_dashboard_task.ps1" -Mode Production -PythonPath ".venv-renewal-playwright/Scripts/python.exe"
```

---

# r50 for the new VM 2026-12-18: the VM button reads "Onboard in production" (no "on my PC" wording); uploaded to /tmp/r50-upload

Release surface-onboarding-r50-b7c46fa.tar.gz, SHA-256 906BD3EB66BAD904DC09B5BF311ACA6430D02656DA88E02DF99660607920CB0E (checked on the VM).

1. Stage (PC tab; key in the agent, then sudo; about 5 min, runs in the background, nothing activated):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r50-upload/_step44_newvm_r50.sh stage"
```
2. Activate (PC tab; only after "STAGED"; restarts only the VM dashboard, you sign in to the VM page again):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r50-upload/_step44_newvm_r50.sh activate"
```
3. Check the button is still switched on (PC tab):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r49-upload/_step43b_newvm_remote_start_switch.sh status"
```
Undo (PC tab):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r50-upload/_step44_newvm_r50.sh rollback"
```

---

# r49 LIVE on the new VM 2026-12-17 22:49 UTC: "Start onboarding on my PC" is ON for mmachados; PC dashboard restarted with remote start

Use (since 23:07 UTC, no PC dashboard sign-in needed): VM page CO-x -> "Start onboarding on my PC" -> SSO + MFA in the BackOffice window that opens on the PC. The PC dashboard must be running with -RemoteStart (command below).

Status (PC tab; key in the agent, then sudo):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r49-upload/_step43b_newvm_remote_start_switch.sh status"
```
Turn the VM button off (PC tab):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r49-upload/_step43b_newvm_remote_start_switch.sh off"
```
Restart the PC dashboard with remote start (PC tab; also after a reboot):
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/start_attended_dashboard.ps1" -Restart -ProductionSessions -PythonPath "C:/Users/Milton Stevenson/Documents/Surface/Workato/.venv-renewal-playwright/Scripts/python.exe" -RemoteStart -RemoteStartOperator mmachados
```

---

# r48 LIVE on the new VM 2026-12-17 22:23 UTC (CO page links "Open this CO on my PC"); US clone collected by the VM (40G, 22:24 UTC)

Status (PC tab; key in the agent, then sudo):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/r48-upload/_step42_newvm_r48.sh check"
```
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/newvm-upload/_step40g_newvm_redash_us_collector.sh check"
```
Undo r48: the first with `rollback`. Undo the US collector: the second with `revert`. (/tmp is cleared at reboot: upload the scripts again first.)

---

# N9 DONE 2026-12-17 21:49 UTC: the old VM runs nothing of ours (workato-agent stopped too). Left: power it off in vCenter / IT, tell Rotem

Undo the agent stop (PC tab; workato password, then sudo):
```powershell
ssh -o ServerAliveInterval=30 -t workato@172.26.37.20 "sudo systemctl enable --now workato-agent.service"
```

---

# N9 part 2c DONE 2026-12-17 21:45 UTC: the old VM's dashboard, nginx and health timer are off (nothing deleted); workato-agent still on

After your Workato check shows nothing uses the agent (PC tab; workato password, then sudo; /tmp is empty after a reboot, so upload first):
```powershell
scp -o ServerAliveInterval=30 "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step41b_oldvm_retire.sh" workato@172.26.37.20:/tmp/
```
```powershell
ssh -o ServerAliveInterval=30 -t workato@172.26.37.20 "sudo sh /tmp/_step41b_oldvm_retire.sh stop-agent"
```
Then power off workato-opa-01 in vCenter (or ask IT). Undo the stop: the same ssh with `revert`.

---

# N9 part 2b DONE 2026-12-17 19:54 UTC: the old VM's Salesforce refresh is off and its session signed out (dashboard kept 1 day)

Status (PC tab; workato password, then sudo):
```powershell
ssh -o ServerAliveInterval=30 -t workato@172.26.37.20 "sudo sh /tmp/_step41a_oldvm_stop_sf_refresh.sh check"
```
Undo: the same with `revert`, then sign in on the old VM with `surface-sf-login`.

---

# N9 part 2a DONE 2026-12-17 19:50 UTC: the PC tasks point at the new VM (hourly push = records only; tunnel = new VM)

Re-register (PC tab; no password; both default to 192.168.35.200 / surface-push now):
```powershell
powershell -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/register_clone_push_task.ps1" -RecordsOnly
```
```powershell
powershell -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/register_vm_tunnel_task.ps1"
```
Back to the old VM (undo): add `-VmHost 172.26.37.20 -User workato` to both, and leave out `-RecordsOnly`.

---

# Step 40F DONE 2026-12-17 19:31 UTC: the new VM refreshes Salesforce itself (every 10 min; first run `refreshed`)

After a VM reboot or when the page says "Salesforce session needed", sign in again (PC tab; sudo once, then SSO + MFA in your browser):
```powershell
ssh -o ServerAliveInterval=30 -t -L 1717:127.0.0.1:1717 surface-oi@192.168.35.200 "sudo /usr/local/sbin/surface-sf-login"
```
Status: the same with `sudo sh /tmp/newvm-upload/_step40f_newvm_sf_login_and_refresh.sh check`. End the session: `sudo /usr/local/sbin/surface-sf-logout`.

---

# Step 40E DONE 2026-12-17 19:20 UTC: the new VM collects the Redash clone itself (query 253, hourly; next 20:21 UTC)

Read-only status at any time (PC tab; asks only for sudo):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/newvm-upload/_step40e_newvm_redash_collector.sh check"
```
Undo: the same command with `revert` instead of `check`. It removes the timer, units, marker and key; the clone stays.
Still from the PC until N9: the Salesforce snapshot. Still from the PC for good: the records of the onboardings you run there.

---

# N8 on the NEW VM (2026-12-17): push login, gate and keys (_step40c), then one manual push - each step ONLY after your go

**Steps 1a-1d DONE 2026-12-17 18:47 UTC.**
- The first `run` stopped at the self-test with `refused:not_approved`: /etc/surface-onboarding is 0750, so `surface-push` cannot see the marker.
- Fixed: the gate no longer checks the marker; the ingest checks it as surface-onboarding.
- The re-run printed "self-test OK", and the state is as designed.

**Step 2 DONE 2026-12-17 19:02 UTC:**
- clone `ingested` (5,509 rows);
- snapshot `ingested-snapshot snapshot-20261217T190205Z`;
- second push: records `ingested-records`.

Next: you check https://192.168.35.200:8443/ (same COs as the old VM), then the `milton.viewer` first sign-in.

**Admin key (option B) DONE:**
- ssh/scp to surface-oi@192.168.35.200 no longer asks for the surface-oi password; sudo still asks.
- End of day: run `ssh-add -D` (PC tab).
- Undo on the VM: `ssh surface-oi@192.168.35.200 "sh /tmp/newvm-upload/_step40d_newvm_admin_key.sh revert"`.

Why: the new VM shows "No data published yet" because no data feed reaches it (docs/70 section 2).
Step 40C adds a separate non-sudo login, `surface-push` (keys only, locked, shell /bin/sh). It also adds:
- the clone-push gate, the ingest program and a sudoers rule that allows one program with no arguments;
- the PC's two PUBLIC keys, with the old VM's restrictions;
- the approval marker;
- copies of the step scripts in /opt/surface-onboarding/ops.
It does not touch sshd, nginx, services, timers, snapshots, `surface-oi` or the old VM.
You type every password (surface-oi, then sudo). [PC] = PowerShell tab in the repo folder; it runs on the VM through ssh.

## Step 1a - [PC] make sure the upload folder exists and list it (one password)
```powershell
ssh -o ServerAliveInterval=30 surface-oi@192.168.35.200 "mkdir -p /tmp/newvm-upload && ls /tmp/newvm-upload"
```
Expect the earlier step scripts and archive. If the list is empty, the VM rebooted since N7: tell Claude, and only 40C gets copied to ops.

## Step 1b - [PC] upload the script and the two PUBLIC keys (one password)
```powershell
scp -o ServerAliveInterval=30 "C:/Users/Milton Stevenson/Documents/Surface/Workato/integration/deployment/vm_pilot/_step40c_newvm_keys_and_push_gate.sh" "C:/Users/Milton Stevenson/.surface-onboarding/clone_push_ed25519.pub" "C:/Users/Milton Stevenson/.surface-onboarding/vm_tunnel_ed25519.pub" surface-oi@192.168.35.200:/tmp/newvm-upload/
```
Expect three "100%" lines. Upload only the `.pub` files, never the files without `.pub`.

## Step 1c - [PC] read-only state before (passwords: surface-oi, then sudo)
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/newvm-upload/_step40c_newvm_keys_and_push_gate.sh check"
```
Expect:
- "push login: missing" and "missing:" for the gate, the ingest program, the sudoers rule and the marker;
- sshd shows `pubkeyauthentication yes`, `usepam yes`, an authorizedkeysfile line with `.ssh/authorized_keys`, and NO allowusers or allowgroups lines.

## Step 1d - [PC] install (this is your approval of the push to the new VM)
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/newvm-upload/_step40c_newvm_keys_and_push_gate.sh run"
```
Expect, in order:
- "checks passed";
- the `surface-push` line with lock status `L` and only the group `surface-push`;
- the two key lines, shortened (`...surface-clone-push` and `...surface-vm-tunnel`);
- the marker line;
- **"self-test OK: the gate reaches the ingest program as surface-onboarding"** (it sent EMPTY input; nothing ingested);
- "copied N files";
- the state.
If it stops anywhere, paste the output to Claude.
Undo (any time): same command with `revert` instead of `run` (or `sudo sh /opt/surface-onboarding/ops/_step40c_newvm_keys_and_push_gate.sh revert`).

## Step 2 - [PC] one manual push to the new VM (ONLY after step 1 is OK and your go; takes about 7-8 minutes)
Start it just after the hourly push to the old VM (that task runs at about :51; start at about :53). The two runs share work files.
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/run_clone_push.ps1" -VmHost 192.168.35.200 -User surface-push -PushSnapshot
```
Then check the log:
```powershell
Get-Content "$env:LOCALAPPDATA/SurfaceOnboarding/clone-push/clone-push.log" -Tail 8
```
Expect:
- `push ssh_exit=0 result=ingested captured_at=...`;
- `records_push ... result=refused:no_current_snapshot`. This is expected on this FIRST run only: the VM has no snapshot yet, and the records are merged into one;
- `snapshot_push ssh_exit=0 result=ingested-snapshot snapshot-...`.
Then run the same command once more WITHOUT `-PushSnapshot` (about 1 minute). Its records push should now say `ingested-records ...`, which adds the onboarded ("Verified") lines.
Then reload https://192.168.35.200:8443/ and compare it with the old VM.

---

# NEW VM surface-oi-01 (192.168.35.200) - N3-N7 DONE 2026-12-16; next N8 access keys, then N9 cutover (separate go)

The new VM serves the dashboard sign-in at https://192.168.35.200:8443/ (VPN 10.213.213.0/24). Certificate SHA-256 starts 42:C2:B7:CE.
- It runs r47, with full suite 4397 OK on the new VM.
- Accounts are new: mmachados (super admin), plus omri.haring and milton.viewer (temporary passwords).
- It has NO data yet: no Salesforce sign-in and no PC push until N9. The old VM 172.26.37.20 is unchanged and still the live one.

Read-only state of the new VM at any time (PC tab):
```powershell
ssh -o ServerAliveInterval=30 -t surface-oi@192.168.35.200 "sudo sh /tmp/newvm-upload/_step40b_newvm_release_and_config.sh check"
```
Turn the new VM's dashboard off again (undo of start): same command with `stop` instead of `check`.

---

# Release r46 + VM sign-in with dashboard accounts, for Omri as viewer (2026-12-16) - each step ONLY after your go

What it does:
- New users sign in on the VM dashboard (https://172.26.37.20:8443) with a dashboard account. The super admin gives a temporary
  password, and the user must choose their own at the first sign-in.
- Viewers get the web page only: no SSH, no Linux account.
- The VM stays read-only: every action is refused for every role.
- The VPN allow-list, HTTPS and the tunnel stay as they are.

What changes for you after step 7:
- The tunnel (https://localhost:8443) also shows the sign-in form; you sign in as mmachados.
- Elad's old basic-auth password stops working, so he needs his own account (later, step 6c).

The old VM 172.26.37.20 is used here. The new VM (192.168.35.200) gets the same steps during its build.
Passwords (workato, sudo, dashboard) are typed by you at the prompts. Never paste them to Claude.
Labels: [PC] = PowerShell tab in the repo folder; [PC->VM] = typed in the PC tab, runs on the VM.

## Step 0 - [PC] Claude, with your go: commit the step A/B files (you push), then build the r46 archive from that commit - DONE 2026-12-16 (commit 4507a0b, not pushed)
Claude:
- builds `surface-onboarding-r46-<commit>.tar.gz` (git archive without docs/diagrams, LF only, SHA-256, check_release_archive);
- fills the archive name and SHA-256 into `_step37b_vm_stage_r46.sh`;
- runs the full suite on the unpacked archive.

## Step 1 - [PC] you: download the cryptography wheels for the VM's Python 3.12 (Linux) from PyPI, about 7 MB, 3 files
    py -3.12 -m pip download --only-binary=:all: --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 --python-version 3.12 --implementation cp --abi cp312 --abi abi3 --abi none cryptography==46.0.7 -d "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-wheels"
Expect "Saved ..." for cryptography, cffi and pycparser. Then tell Claude "wheels done". Claude writes `wheels-requirements.txt`
(name==version --hash=sha256:...) next to them, so pip on the VM refuses any other file.

## Step 2 - [PC] upload everything to the VM (password prompts for workato; VPN on)
Everything comes from your releases folder:
- `r46-wheels/`: 3 wheels and `wheels-requirements.txt` with their SHA-256.
- the archive and its `.sha256`.
- `r46-upload/`: the 4 step scripts and the 2 nginx templates. These are LF copies, identical to commit 4507a0b except that
  `_step37b` has the archive name and SHA filled in.

    ssh workato@172.26.37.20 "mkdir -p /tmp/r46-upload/wheels"
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-wheels/cffi-2.1.1-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-wheels/cryptography-46.0.7-cp311-abi3-manylinux_2_28_x86_64.whl" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-wheels/pycparser-3.12-py3-none-any.whl" workato@172.26.37.20:/tmp/r46-upload/wheels/
    scp "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-wheels/wheels-requirements.txt" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r46-4507a0b.tar.gz" "C:/Users/Milton Stevenson/.surface-onboarding/releases/surface-onboarding-r46-4507a0b.tar.gz.sha256" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-upload/_step37a_vm_python_cryptography.sh" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-upload/_step37b_vm_stage_r46.sh" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-upload/_step37c_vm_activate_r46.sh" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-upload/_step37d_vm_local_accounts.sh" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-upload/nginx-surface-onboarding-lan.conf.template" "C:/Users/Milton Stevenson/.surface-onboarding/releases/r46-upload/nginx-surface-onboarding-lan-accounts.conf.template" workato@172.26.37.20:/tmp/r46-upload/

Expect three "100%" lines (wheels), then nine "100%" lines.
Archive built in step 0: surface-onboarding-r46-4507a0b.tar.gz, SHA-256 D73F5FA3B073DB2A9C5DEBC7DB5E00067852D684CEC7BA1E929BC18D44FB4682,
1,981,026 bytes, 499 members, unpacked 7,926,032 (cap 8 MiB), LF only, checker passed.
Step 1 DONE 2026-12-16 10:17: cryptography 46.0.7, cffi 2.1.1, pycparser 3.12 (Linux x86_64 / Python 3.12; zip and metadata
checked by Claude). Hashes are in wheels-requirements.txt.

## Step 3 - [PC->VM] install cryptography into the dashboard's Python (offline, hash-checked)
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37a_vm_python_cryptography.sh"
Expect:
- "AES-GCM OK" and "newly installed: cffi cryptography pycparser". Or "already works": nothing is installed.
- Undo: same command with `rollback`.

## Step 4 - [PC->VM] stage r46 and run its tests (nothing activated)
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37b_vm_stage_r46.sh"
Expect:
- checksum OK, "no absolute or .. paths", CR check "none";
- "cryptography present";
- suite "OK (skipped=...)", and the VM-accounts tests OK;
- both guards passed;
- `app` unchanged.
Paste the output to Claude.

## Step 5 - [PC->VM] activate r46 (restarts only the dashboard; sign-in still the old way)
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37c_vm_activate_r46.sh"
Expect:
- tunnel GET / 200, POST 403/405, direct 4xx.
- It records the previous release. Undo: same command with `rollback`.

## Step 6 - [PC->VM] accounts: store and key, your super admin, Omri as viewer (hidden prompts; nothing visible changes yet)
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh prepare"
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh account init-superadmin --username mmachados"
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh account add-user --username omri.haring --role viewer"
- 6b: Omri's temporary password is 12+ characters and must not contain his username. You choose it.
- 6c, later: Elad and John are the same `add-user` command. `--role viewer` on the VM; the VM refuses actions for operators too.
- Check: `... account status` lists mmachados superadmin and omri.haring viewer [must_change].

## Step 7 - [PC->VM] THE SWITCH: the VM dashboard uses these accounts
    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh on"
Expect:
- "identical" (the live LAN site matches the reviewed template);
- the drop-in printed;
- nginx -t ok;
- tunnel /login 200, tunnel / 303, direct 403, LAN-from-VM 403.
Then [PC browser on the VPN]: open https://172.26.37.20:8443/ and sign in as mmachados. You see the dashboard, read-only.
Undo, exact (restores the basic-auth site, removes the drop-in):

    ssh -t workato@172.26.37.20 "sudo sh /tmp/r46-upload/_step37d_vm_local_accounts.sh off"

DONE 2026-12-16 ~10:25-10:50 local (owner typed every password; Claude ran the commands in the app's terminal tabs):
- Step 2: 12 files uploaded.
- Step 3: cryptography 46.0.7, cffi 2.1.1 and pycparser 3.12 installed; AES-GCM OK under the unit's hardening.
- Step 4: r46 staged, checksum OK; VM suite 4393 OK (skipped=6); VM-accounts tests 20 OK; both guards passed.
- Step 5: app -> r46 (was r45); tunnel GET 200, POST 403, direct 403.
- Step 6: store and key created; mmachados superadmin; omri.haring viewer [must_change].
- Step 7: ON. Live LAN site identical to the template; nginx -t ok; tunnel /login 200, / 303, direct 403, LAN-from-VM 403.
- From the PC on the VPN: LAN /login 200, / 303 -> /login, empty sign-in form 303 reason=invalid (the Origin translation works),
  foreign-Origin form 403.

r47 DONE 2026-12-16 19:35 UTC: VM Change password page keeps its form (r46's read-only filter removed it); account panel
shows role, Change password, Sign out. Script `_step38_vm_r47_account_form.sh` (stage|activate|rollback), app ->
app-r47-staged-20261216b. Undo: ssh -t workato@172.26.37.20 "sudo sh /tmp/r47-upload/_step38_vm_r47_account_form.sh rollback"

## Step 8 - Omri (Israel), after you send him his temporary password through an approved secret channel (not Slack, email or this chat)
1. On the Pentera VPN, PowerShell: `Test-NetConnection 172.26.37.20 -Port 8443`.
   - TcpTestSucceeded True: go on.
   - False: routing problem; ask IT whether his VPN reaches 172.26.0.0/16.
2. Open https://172.26.37.20:8443/ and accept the certificate warning.
   - Sign-in form: OK.
   - "403 Forbidden" from nginx: his VPN address is outside 10.213.213.0/24. You read it on the VM:
     `ssh -t workato@172.26.37.20 "sudo grep 'forbidden by rule' /var/log/nginx/error.log | tail -3"`. Only an IT-confirmed VPN
     range is added (step 16B allow list).
3. He signs in as omri.haring with the temporary password, chooses his own (12+ characters), and then sees the dashboard,
   read-only.


# New onboarding VM "surface-oi" at 192.168.35.200 on VLAN 35 (2026-12-15) - each step ONLY after your go

Goal: rebuild what workato-opa-01 (172.26.37.20) does, on the VLAN 35 VM "CSEIL | surface-v35-test" (vm-571020), with first user surface-oi.
Code comes from the PC release tarball (same r45 flow as today), NOT copied from the old VM: the old VM's keys, secrets and Salesforce
session stay there. The old VM keeps running until cutover; on the new VM the Salesforce refresh timer, clone push, remote start,
Redash collector and workato-agent stay OFF until you say cutover (two VMs must never both be live).
Facts: old VM = Ubuntu 22.04, 2 vCPU / 16 GB / 120 GB, Python 3.12.14 built from source in /opt/surface-onboarding/runtime,
nginx, sf CLI in /opt/surface-onboarding/sf-cli, user workato + service user surface-onboarding. Production onboarding (BackOffice
SSO+MFA) runs on the PC dashboard (127.0.0.1:8012), not on the VM; the VM is the read-only dashboard + Salesforce read refresh.
Note: 192.168.35.200 is our own pick, not assigned by IT yet (tell Rotem / ask IT to reserve it).

## N1 - vCenter (Claude with your go, or your clicks): size the test VM like the old one
- Power Off "CSEIL | surface-v35-test" (only the installer runs in RAM; nothing to lose; the temporary IP goes away).
- Edit Settings: Memory 16 GB, Hard disk 1 -> 120 GB (thin), CPU stays 2. OK. Power On (boots the Ubuntu 26.04.1 installer ISO again).

DONE 2026-12-15 13:05 local (Claude, owner's go): guest shutdown hung in the live installer, so hard Power Off 13:04; Reconfigure 13:05:20
(Memory 4 -> 16 GB, Hard disk 1 16 -> 120 GB, CPU 2); Power On 13:05:31. Summary read back: 2 CPU, 16 GB, 120 GB, VLAN 35 connected,
CD = ubuntu-26.04.1 ISO connected (Connect At Power On). The installer booted again from the ISO; the temporary IP is gone (set it in N2).

## N2 - Install Ubuntu to disk (VM console in vCenter, or MobaXterm SSH to the installer - keyboard works properly there)
Installer SSH: in the console press F1 > "Help on SSH access": it shows user "installer" and a one-time password. You type it; never paste it in chat.
(For SSH the installer first needs the network: set it in the network screen below, then SSH to 192.168.35.200.)
Walk-through (2026-12-15). A = vCenter web console (no passwords there: it drops Shift characters); B = MobaXterm.
A1 Language: English > Enter.  A2 Keyboard: English (US) / English (US) > Done.  (If "Installer update available": Continue without updating.)
A3 Type of install: Ubuntu Server (not minimized) > Done.
A4 Network: arrow to ens192 > Enter > Edit IPv4 > IPv4 Method: Manual >
   Subnet 192.168.35.0/24 | Address 192.168.35.200 | Gateway 192.168.35.254 | Name servers 8.8.8.8,1.1.1.1 | Search domains empty > Save.
   ens192 must show "static 192.168.35.200/24". Do NOT press Done yet.
A5 Press F1 (or the [ Help ] top right) > "Help on SSH access": it shows the address, user "installer" and a one-time password. Read it there.
   ACTUAL 2026-12-15: the 26.04.1 Help menu has NO "Help on SSH access" item. Instead: F1 > Enter shell > `passwd installer`
   (Claude typed the command only); YOU type a temporary password twice (lowercase letters + digits: the console drops Shift),
   then `exit` to return to the installer. It only lives until the install reboots.
B1 MobaXterm: new SSH session, host 192.168.35.200, user installer (port 22). Type the one-time password. Accept the host key
   (it changes after the install: accept again for the installed system, only for 192.168.35.200). You get the same installer screen.
   From here on use MobaXterm only (the console shows the same session; leave it alone).
Choices:
- Network ens192: Edit IPv4 > Manual: subnet 192.168.35.0/24, address 192.168.35.200, gateway 192.168.35.254, name servers 8.8.8.8,1.1.1.1
- Proxy: empty. Mirror: default.
- Storage: use entire disk, LVM. On the summary EDIT ubuntu-lv and set its size to the maximum (the installer uses only ~half by default).
- Profile: your name, server name surface-oi-01, username surface-oi, password: you type it (twice).
- Ubuntu Pro: skip. SSH: tick "Install OpenSSH server" (no key import). Snaps: none.
- When done: "Reboot Now"; if asked, remove the ISO (vCenter Edit Settings > CD/DVD: Client device / disconnect).

## N3 - PC tab (MobaXterm or PowerShell): first login and root
    ssh surface-oi@192.168.35.200
    sudo passwd root          # only if you want a root password; you type it. Default Ubuntu keeps root locked (sudo is enough).
    passwd                    # change surface-oi's password later the same way
    ip -br addr; ip route; curl -sS -o /dev/null -w '%{http_code}\n' https://redash.pentera.io    # expect 302

## N4 - VM tab on the OLD VM (Worato - 172.26.37.20), read-only inventory (names/modes only, no secret values). Paste the output.
    sudo sh -c 'lsb_release -ds; nproc; free -h | head -2; df -h / | tail -1
    echo == units; systemctl list-unit-files "surface*" "workato*" nginx.service --no-pager
    echo == timers; systemctl list-timers --all --no-pager | grep -i surface
    echo == layout; ls -la /opt/surface-onboarding /opt/surface-onboarding/ops; readlink /opt/surface-onboarding/app
    echo == config names; ls -la /etc/surface-onboarding /etc/nginx/sites-enabled /etc/nginx/surface-onboarding /etc/sudoers.d /usr/local/sbin
    echo == state; ls -la /var/lib/surface-onboarding
    echo == listen; ss -ltnp
    echo == python; /opt/surface-onboarding/runtime/python-3.12.14/bin/python3.12 -V
    echo == apt manual; apt-mark showmanual | tr "\n" " "; echo'

## N2/N3 DONE 2026-12-16 ~12:30 local: Ubuntu 26.04.1 LTS, surface-oi-01, 192.168.35.200, 116G root; owner set a strong surface-oi
password; Redash 302, Salesforce 200. SSH host key ED25519 SHA256:ROY2YCEI5KcVtxDCpipjtrYoOKc7Fe/F+de9Ez2jz1c (checked on the console).
## N4 DONE 2026-12-16 ~13:30 local: `_step39a_old_vm_inventory.sh` (read-only). Findings drive the mapping below.

## Old VM -> new VM (no "workato" anywhere on the new VM)
| Old (workato-opa-01, 172.26.37.20) | New (surface-oi-01, 192.168.35.200) |
|---|---|
| admin login `workato` (sudo) | `surface-oi` (sudo) |
| workato-agent service, /etc/workato-agent, apt workato.list | NOT installed (Workato is no longer used) |
| service user `surface-onboarding` (nologin) | same |
| groups surface-sf-reader (sf-reader.pem, unused REST key), surface-redash-reader (deferred) | not created (clean; add when the integration user exists) |
| Python 3.12.14 built from source in /opt/surface-onboarding/runtime + cryptography 46.0.7 wheels | same layout (decision: source build vs Ubuntu's Python) |
| sf CLI 2.154.4 in /opt/surface-onboarding/sf-cli | same, hash-checked |
| app releases r22..r47 + incoming-* | only r47 (from the PC tarball) |
| nginx: tunnel 127.0.0.1:8443 + LAN 172.26.37.20:8443 (accounts template), self-signed TLS, proxy secret include, lan-allow 10.213.213.0/24 | same, LAN on 192.168.35.200:8443, new cert SAN, fresh proxy secret |
| dashboard unit + self-heal + local-accounts drop-ins; health timer (2 min); sf-refresh timer (10 min) | same; sf-refresh timer OFF until cutover |
| /usr/local/sbin surface-sf-login/logout, surface-clone-push-gate/ingest, sudoers surface-clone-push (user workato) | same, sudoers for surface-oi; clone push OFF until cutover |
| authorized_keys (workato): tunnel key (port-forward 127.0.0.1:8443 only), clone-push key (from=10.213.213.0/24, forced command) | same two PC public keys for surface-oi |
| /etc/surface-onboarding: proxy-secret, snapshot.key, accounts.key, users.txt, approved-* markers, sf-login-url | proxy-secret and accounts.key fresh; snapshot.key copied from the PC (must match); markers re-created |
| accounts: mmachados, omri.haring, milton.viewer | fresh store; re-created with temporary passwords |
| htpasswd (basic auth, unused since 37D) | not created |
| firewall inactive | same for now (ufw is a separate decision) |

## N5.. - build steps (Claude writes one script per step; one go each)
N5 base: apt packages (nginx stopped, build deps), service user, folders, Python 3.12.14 + cryptography, sf CLI.
N6 secrets and site: proxy secret, TLS cert (SAN 192.168.35.200), snapshot.key from the PC, nginx tunnel + LAN accounts sites, lan-allow.
N7 release r47: stage (full suite) + activate; dashboard, health timer; accounts store, mmachados + viewers.
N8 access: PC public keys for the tunnel and clone push on surface-oi; check https://192.168.35.200:8443 from the PC.
N9 cutover (separate go): old VM timers off; PC tasks repointed to 192.168.35.200 / surface-oi; Salesforce sign-in on the new VM.

---

# VLAN 35 test VM for IT ticket 16729 (2026-12-15) - vCenter web UI + the test VM's console; each step ONLY after your go

Rotem (IT) asked: bring up a NEW VM on VLAN 35 and test redash.pentera.io before moving workato-opa-01. The test VM is throw-away:
no install, no repo, no key, no password stored. It boots the Ubuntu Server ISO and we test from the installer's shell, then delete it.
Do NOT clone workato-opa-01 (the clone would carry its keys and state). Do NOT guess an IP on VLAN 35 (address conflict): DHCP first,
else the static IP IT gives us.

## Step 1 - vCenter (vcenterrdp.pentera.rnd), read-only: look before creating
- Folder RDP-RND > customer ops-Machines > Milton > LINUX > Surface: is "CSEIL | Surface Workato" (workato-opa-01) Powered On? Its host (10.0.1.7) connected? (explains "VM down since Dec 13").
- Datastores > Files: is an Ubuntu Server ISO there (e.g. ubuntu-22.04*-live-server-amd64.iso)? Note its datastore and path. Or a Linux VM template you may use.
- Tell Claude what you see. Nothing is changed in this step.

DONE 2026-12-15 (Claude, read-only in the owner's Chrome): VM Powered On, host 10.0.1.7. Datastore is ME5-PROD01 (VMFS). ISO found: [ME5-PROD01] ISO/ubuntu-26.04.1-live-server-amd64.iso. Port group "VLAN 35" exists (distributed switch, next to VLAN 226).

## Step 2 - vCenter: create the test VM (your clicks)
Right-click the Surface folder > New Virtual Machine > Create a new virtual machine:
- Name: surface-v35-test   Folder: the same Surface folder
- Compute: a connected host or cluster (10.0.1.7 if it is up)
- Storage: ME5-PROD01 (the datastore workato-opa-01 uses); thin provision
- Guest OS: Linux, Ubuntu Linux (64-bit)
- Hardware: 1 vCPU, 2 GB RAM, 16 GB disk (thin)
- Network adapter 1: "VLAN 35" (the only adapter), Connect At Power On ticked
- CD/DVD drive 1: Datastore ISO File = [ME5-PROD01] ISO/ubuntu-26.04.1-live-server-amd64.iso, Connect At Power On ticked
Finish, Power On, then Launch Web Console.

DONE 2026-12-15 12:23 local (owner's go; Claude clicked in the owner's Chrome): surface-v35-test (vm-571020) created in Milton > LINUX > Surface,
host 10.0.1.7, ME5-PROD01, 2 vCPU, 4 GB RAM (2 GB is tight for the 26.04 live installer), 16 GB thin disk, one VMXNET3 adapter on VLAN 35 (DSwitch),
CD = ISO/ubuntu-26.04.1-live-server-amd64.iso. Powered on 12:23:51; adapter and CD show Connected. Next: Step 3 in its web console.

## Step 3 - test VM console (Ubuntu installer, nothing is installed)
- Choose the language. On the "Network configuration" screen, read what the adapter shows: an address (DHCP worked) or "disabled / no address". Tell Claude.
- Open a shell: Help (top right) > Enter shell. Type:

    ip -br addr
    ip route
    getent hosts redash.pentera.io
    curl -sS -o /dev/null -w 'redash %{http_code}\n' --max-time 10 https://redash.pentera.io/
    curl -sS -o /dev/null -w 'google %{http_code}\n' --max-time 10 https://www.google.com/

Expected: redash 302 or 200 = VLAN 35 reaches Redash; 000 = blocked (same as VLAN 226). google tells us the VM has internet at all.
If there is NO address (no DHCP): stop here; we ask IT for a temporary static IP/mask/gateway/DNS in the ticket reply.

RESULT 2026-12-15 ~12:30 local (Step 3, Claude in the owner's Chrome, read-only): installer Network screen: ens192 "disabled - autoconfiguration failed" (no DHCP).
Shell: ens192 UP with carrier (LOWER_UP), only IPv6 link-local fe80::250:56ff:fe97:cb29/64, NO IPv4, `ip route` empty (no gateway, no IPv6 router either).
getent hosts redash.pentera.io: no answer; curl redash.pentera.io and www.google.com: "Could not resolve host". Same as the 2026-12-09 probe: VLAN 35 gives no DHCP,
so Redash reachability from VLAN 35 is NOT tested yet. Next: ask IT (ticket 16729) for a temporary static IP/prefix/gateway/DNS on VLAN 35, then Step 3b.
Note: the web console drops Shift characters (: $ % { |), even with "Enforce US Keyboard Layout"; Step 3b needs ':'-free commands or the owner typing.

RESULT 2 2026-12-15 ~12:35 local (owner asked for a 172.26.37.x test IP; VM renamed by owner to "CSEIL | surface-v35-test"): temporary 172.26.37.29/16,
default via 172.26.0.1, DNS 8.8.8.8 (.29 did not answer ping from the PC first). On VLAN 35: ping 172.26.0.1 100% loss, ARP for 172.26.0.1 INCOMPLETE,
DNS and curl (redash, google) "Resolving timed out". So VLAN 35 is not the 172.26.0.0/16 segment: VLAN 226's addressing does not work there.
Removed again (ip addr del / ip route del; only lo left). The real VLAN 35 subnet/gateway must come from IT.

RESULT 3 2026-12-15 ~12:42 local (UTC-8) (owner: "check the IP ranges available ... set a static one"): VLAN 35 = 192.168.35.0/24, gateway 192.168.35.254.
How found: vCenter shows only one other VM on VLAN 35 (PRODUCT | Smolnik - Surface Tools, powered off, no IP); 90 s tcpdump on ens192 saw no IPv4/ARP at all;
the PC's VPN routes 192.168.35.0/24; from the PC a ping sweep of the /24 answered ONLY .254 (TTL 255 = the firewall itself).
Test (Step 3b done with 192.168.35.200/24, default via 192.168.35.254, DNS 8.8.8.8):
  - gateway: ping 0.1 ms, ARP REACHABLE (so 192.168.35.0/24 is really the VLAN 35 segment)
  - DNS: redash.pentera.io -> 10.10.22.94 / 10.10.28.80 (internal-redash-alb, eu-west-1); www.google.com resolves
  - redash.pentera.io:443: CONNECTED from 192.168.35.200 to 10.10.28.80, TLS verified, HTTP/2 302 -> /login  <== works on VLAN 35 (never worked from VLAN 226)
  - www.google.com: HTTP/2 200; login.salesforce.com: answers (full headers)
  - from the PC over VPN: ping 192.168.35.200 OK (TTL 63), TCP 22 connects (installer sshd)
Removed again (ip route del / ip addr del / resolvectl revert; only link-local left). .200 was a test pick; the real IP for workato-opa-01 must be assigned by IT.

SET BACK 2026-12-15 ~12:55 local (owner's request, before replying to Rotem): 192.168.35.200/24 via 192.168.35.254, DNS 8.8.8.8 on the test VM again
(live installer, in RAM only: lost on reboot). Claude checked from the PC: ping OK, TCP 22 open.

## Step 3c - PC tab (PowerShell): you check you can reach the test VM at 192.168.35.200
    Test-Connection 192.168.35.200 -Count 3
    Test-NetConnection 192.168.35.200 -Port 22
    ssh installer@192.168.35.200
The installer's SSH user is "installer"; its one-time password is in the VM console: Help (F1) > "Help on SSH access". You type it; do not paste it in chat.
Answer "yes" to the host key prompt only if this is the test VM; type "exit" to leave.

## Step 3b - only with a static IP from IT (replace the <...> values IT gives)

    ip link set ens192 up
    ip addr add <IP>/<PREFIX> dev ens192
    ip route add default via <GATEWAY>
    echo "nameserver <DNS>" > /etc/resolv.conf

Then the five commands of step 3 again. (The adapter may be ens160/ens33: use the name `ip -br addr` shows.)

## Step 4 - clean up (your clicks, after the result is in the ticket)
Power Off surface-v35-test > Delete from Disk. This is permanent; it held nothing.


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
