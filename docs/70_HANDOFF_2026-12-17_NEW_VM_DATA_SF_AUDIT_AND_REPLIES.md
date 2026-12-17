# 70 - Handoff 2026-12-17: new VM data, Salesforce history audit, replies to IT and Omri

Status on 2026-12-17. Nothing in this document was sent, and nothing external was changed while writing it.

## 1. Where things stand (verified)

- **Git:** `main` = `origin/main` = `d3e996b` (the owner pushed; checked with `git fetch` + `git status -sb`, no "ahead").
- **Old VM** `workato-opa-01`, 172.26.37.20, admin login `workato`:
  - Live and unchanged, r47 (`app-r47-staged-20261216b`).
  - Shows data: the PC's scheduled task `SurfaceOnboarding-CloneToVm` pushes the clone and the Salesforce snapshot there, and its own sf-refresh timer runs every 10 min.
- **New VM** `surface-oi-01`, 192.168.35.200 on VLAN 35, admin login `surface-oi`:
  - N3-N7 done (base, Python 3.12.14 from source, sf CLI 2.162.7, r47 `app-r47-120c313`, suite 4397 OK, nginx, accounts). Details are in `integration/IMPLEMENTATION_PLAN.md` §18, entry "N3-N7 done".
  - Dashboard accounts: `mmachados` superadmin; `omri.haring` and `milton.viewer` viewers with temporary passwords.
  - The owner signed in on 2026-12-17 at `https://192.168.35.200:8443/`. The page opens, but it shows **"No data published yet. The desktop has not published a snapshot to this VM."**

## 2. Why the new VM shows "No data published yet" (diagnosis from the code; nothing changed)

The VM dashboard shows only what is in `/var/lib/surface-onboarding` (signed snapshots). The new VM gets **nothing** yet, through either of its two feeds:

| Feed | How it works | Old VM | New VM |
|---|---|---|---|
| PC push | `tools/run_clone_push.ps1` (scheduled task `SurfaceOnboarding-CloneToVm`, hourly) does three things: it collects the Redash clone, builds the signed bundle and sends it over ssh with the restricted key `clone_push_ed25519` to the forced command `surface-clone-push-gate`. With `-PushSnapshot` it also sends the Salesforce snapshot (`publish_vm_snapshot.py`). The defaults are `-VmHost 172.26.37.20 -User workato`. | yes | **no**: there is no key, gate, ingest program, sudoers rule or approval marker, and the task points at the old host |
| VM refresh | `surface-onboarding-sf-refresh.timer` (every 10 min) runs `vm_refresh_snapshot.py` with the Salesforce sign-in made on the VM (`surface-sf-login`) | yes | **no**: not installed (N9) |

So this is not a bug in the new install. The data feed is the part of the build still to do (N8, then N9). **Fix it before answering IT (Rotem) and before giving Omri his account.**

### 2.1 Fix: the fastest safe route (N8 plus one push, no cutover)

1. **Claude writes `integration/deployment/vm_pilot/_step40c_newvm_keys_and_push_gate.sh`.** It is a port of steps 22A, 22B and the tunnel key, with no "workato" in it:
   - Install `/usr/local/sbin/surface-clone-push-gate` and `surface-clone-push-ingest`, plus `/etc/sudoers.d/surface-clone-push`. The sudoers rule names the new login instead of `workato`.
   - Decide which login holds the keys. Recommended: a dedicated **non-sudo** login `surface-push`, with keys only and a locked password. It needs a real shell: sshd runs the forced command through the login's shell, so `nologin` would block the push. The alternative is `surface-oi`, as `workato` does today, but that login has sudo.
   - Add `clone_push_ed25519.pub` with `command="/usr/local/sbin/surface-clone-push-gate",from="10.213.213.0/24",restrict`.
   - Add `vm_tunnel_ed25519.pub` with `command="/bin/false",restrict,port-forwarding,permitopen="127.0.0.1:8443"`, the same as `_step15c` on the old VM.
   - Create the marker `/etc/surface-onboarding/approved-clone-push`. Creating it is the owner's approval.
   - Copy the step scripts from `/tmp/newvm-upload` to `/opt/surface-onboarding/ops`, because /tmp does not survive a reboot.
   - Modes: `check`, `run`, `revert`.
2. **Owner, PC tab:** upload the script, then run it on the VM (the owner types the passwords).
3. **Owner, PC tab: one manual push to the new VM.** The scheduled task stays on the old VM. The command looks like this (final form in COMMAND_TO_PASTE.md once step 1 exists):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/Milton Stevenson/Documents/Surface/Workato/tools/run_clone_push.ps1" -VmHost 192.168.35.200 -User surface-push -PushSnapshot
   ```
   Expected log lines (`%LOCALAPPDATA%/SurfaceOnboarding/clone-push/clone-push.log`): `push ... result=ingested captured_at=...`, then `snapshot_push ... result=ingested-snapshot snapshot-...`.
   - The first ssh needs the new VM's host key in `known_hosts`, because the script uses `StrictHostKeyChecking=yes`. That key is ED25519 `SHA256:ROY2YCEI5KcVtxDCpipjtrYoOKc7Fe/F+de9Ez2jz1c`. The owner's earlier password logins already added it under `192.168.35.200`. Check this first.
4. **Check:** reload `https://192.168.35.200:8443/`. It should show the same COs as 172.26.37.20, with a "captured at" time from the push.
5. **Until N9:** either run step 3 by hand when needed, or register a second scheduled task for the new host (`tools/register_clone_push_task.ps1 -VmHost 192.168.35.200 -User surface-push`, with a different task name). That needs a small parameter added: today the task name is fixed. Recommendation: register the second task, so both VMs stay current until the cutover.

### 2.2 Then N9, the cutover (separate owner go)

- Install `surface-sf-login`/`-logout` and the sf-refresh service and timer (port `_step28a`/`_step28b`).
- The owner signs in to Salesforce on the new VM. The 10-minute refresh then keeps the snapshot current without the PC.
- Repoint the PC tasks: tunnel, push and remote start. Parameterise the 45 repo files that hard-code 172.26.37.20.
- Turn off the old VM's timers. Keep the old VM for one full day, then retire it.

## 3. Salesforce Customer Onboarding History: label dashboard vs direct-Salesforce changes (/prod/approvals)

**Goal.** The owner wants each row in the Customer Onboarding History of a CO (Related tab, e.g. CO-0895) to show whether the change came from the **onboarding dashboard** (and which dashboard user) or was made **directly in Salesforce**. Today the User column shows only the person (e.g. "Milton Machado"), so the two cannot be told apart.

The design was reviewed on 2026-12-17 by an expert planning agent against the code; it starts from docs/69 §3. The code facts below were spot-checked by Claude. Nothing was changed.

### 3.1 Facts from the code

- Every production write is one `sf data update record ... --values ...` command, run without a shell as the pinned alias `surface-onboarding`, which is the owner's own login. The runners are `_run_sf_argv` (`tools/serve_attended_open_onboardings_dashboard.py:10961`) and `_psr_run_sf` (`tools/attended_ce_only_playwright.py`).
- There are four command builders:
  - `salesforce_uuid_writeback.update_argv`
  - `salesforce_stage_writeback.update_argv`
  - `salesforce_case3_ids_writeback.update_argv`
  - `case3_followup._move_argv`, line 394, a copy of the stage builder.
- They are called from:
  - `production_create_ui._write_uuid` and `_stage_move`
  - `case3_followup._write_ids`, `_write_stage` and `_guarded_move`
  - `surface_renewal_followup._write_ids` and `_write_stage`
- One run makes several separate updates (IDs, then each stage move), and each update has its own `verify_after_write`.
- **`Onboarding_Approval_Status__c`:** no production path writes it. `issue_production_approval.py:153` and `production_surface_renewal.py:115` only read it. So the "Pending -> Approved" row on CO-0895 was made in Salesforce, which is expected.
  - **Exception:** the old CO-0741 pilot `update_co0741_comment_after_confirmation` (line 2337) still exists. It only works for CO-0741 in stage New/Pending. Remove it.
- **Local write logs:**
  - The stage log stores `to_stage` in plain text but has no operator field.
  - The UUID log stores only a SHA-256 of the UUID.
  - The case3 and renewal logs store only the last 4 characters of each ID.
  - `recorded_at` is often the run's start time.
- `/prod/approvals` (`render_prod_approvals`, line 9346) lists only the local create and summary approvals. Nothing reads `Customer_Onboarding__History` today.

### 3.2 Corrections to docs/69 §3

1. **A new ID for every update, not every run.** Salesforce adds no history row when a value does not change, so the second update in a run would be labelled "Salesforce". Rename the field to `Dashboard_Write_Id__c` (Text 40, e.g. `D20261217T103102Z-<8 hex>`).
2. **Change Source must change on every save, or it shows nothing.** "Dashboard" followed by "Dashboard" creates no row. Make it Text(80), set only by the Flow: `Dashboard <writeId>` or `Salesforce <UTC time>`. Every save then has a visible row.
3. **Add Approval Status to the fields the Flow watches.** The "Pending -> Approved" change then shows as "not via dashboard (Salesforce UI or other automation)". History cannot tell a person from an automation.
4. **No Long Text.** History tracks Long Text fields but shows no old or new value. Use Text 255 or shorter.
5. **Limits:** 20 tracked fields per object (60 with Field Audit Trail). History is kept 18 months in the UI and 24 months through the API. Track the write ID and the source; track the action field only if a slot is free.
6. **To confirm with the Salesforce team:** how a before-save Flow behaves on a second save in the same transaction, and whether approval is an Approval Process whose field updates trigger the Flow.
7. **Session-based permission set:** the dashboard signs in with `sf org login web`, the default CLI app. Tying the permission set to the dashboard's External Client App works only if the sign-in uses `--client-id <ECA>`. Until then, an operator could fake the label from another tool, so the dashboard's local write log, matched by write ID, is the real control.

### 3.3 Code plan (feature flag `SURFACE_SF_AUDIT_FIELDS=off|require`, default off)

- **New pure module `integration/onboarding/salesforce_audit_stamp.py`:**
  - `new_stamp(action)` makes the write ID and an action code from a fixed list (no free text).
  - `values_fragment()`, `soql_fields(enabled)` and `verify(row, stamp)`.
  - `describe_verdict()` checks three things: the fields exist, the write ID is updateable (this proves the permission set), and Change Source is **not** updateable.
- **Flag off:** commands and queries stay byte-identical to today. A query must never name a field that does not exist yet, or every read fails with INVALID_FIELD.
- **Flag on, fail closed:**
  - A describe check runs before each run, or the write is refused with `audit_fields_unavailable`.
  - The 4 builders and 3 `verify_after_write` functions take an optional `audit=`.
  - The readers add the audit fields.
  - A mismatch becomes `write_uncertain` / `readback_audit_mismatch`, never retried.
- The write ID, the action code and the dashboard operator go into the `write_started` line and the result line of all 4 write logs.
- **/prod/approvals:**
  - New pure module `integration/onboarding/co_history_audit.py`. `classify(history_rows, local_writes, mode)` labels each row "Dashboard (operator, write ID)", "Not via dashboard" or "Dashboard?, unverified". It also raises a red flag when a row says Dashboard but its write ID is not in the local log.
  - Read-only, on demand: `/prod/approvals?co=CO-xxxx` shows a "Salesforce history" panel. It runs one bounded SOQL per CO:
    `SELECT Field, OldValue, NewValue, CreatedDate, CreatedBy.Name FROM Customer_Onboarding__History WHERE ParentId=... ORDER BY CreatedDate DESC LIMIT 200`
  - The page also shows the Salesforce approval time next to the local create approval, with a warning if the local approval came first.
  - On the VM, history appears only once the snapshot refresh includes it, and the read-only integration user needs read access to the fields.
  - **Interim mode, before the Salesforce fields exist:** match rows on field, new value and a wide time window. These matches are always marked "probable". The limits:
    - A manual edit to the same value in the window is attributed to the dashboard.
    - The logs exist only on the PC.
    - The "who" is always the owner's login.
- **Tests to add:**
  - `integration/tests/test_sf_audit_stamp_2026_12_17.py`
  - `test_co_history_audit_2026_12_17.py`
  - Extensions to `test_production_create_ui.py`, `test_case3_followup.py`, `test_surface_renewal_2026_11_03.py`, the `test_salesforce_*_writeback.py` files, `test_production_first_dashboard.py` and `test_vm_snapshot_dashboard.py`.

### 3.4 Order of work

1. **Local:** the stamp and classifier modules with tests (flag off, no behaviour change).
2. **Local:** remove the CO-0741 pilot routes.
3. **Local:** the interim history panel. Its first live read in production needs an owner go.
4. **Salesforce team:** fields, Flow and tracking, in a sandbox first.
5. **Local:** the flag-on paths and the describe check, tested against sandbox fixtures.
6. **Salesforce team:** deploy to production. **Owner go.**
7. **Owner go:** one production write on one CO with the flag on, then check the history rows by hand.
8. **Local:** switch the panel to matching by write ID.
9. **Salesforce team and local:** the session-based permission set and the ECA sign-in.

## 4. Draft reply to Rotem Almog (IT, ticket 16729): send only after section 2.1 works

Rotem's update of 2026-12-17 08:04 asked "Any update?". **Draft, to send from the ticket once the new VM shows data:**

> Hi Rotem, thanks for following up, and sorry for the delay.
>
> VLAN 35 works for us. The new VM is installed and running at 192.168.35.200 (VLAN 35, gateway .254). From there it reaches redash.pentera.io and Salesforce, which was the original problem on VLAN 226.
>
> Three small requests to finish:
> 1. Please reserve 192.168.35.200 for this VM permanently (and a DNS name, if you add one for servers on that VLAN).
> 2. Please rename the VM in vCenter from "CSEIL | surface-v35-test" to "surface-oi-01" (or tell me if I should do it myself).
> 3. The old VM workato-opa-01 (172.26.37.20, VLAN 226) is still running while we move the last pieces over. I will update this ticket when it can be shut down, within about a week.
>
> After that, the ticket can be closed. Thanks for the help.

If the owner wants to answer **before** the data fix, a one-line holding reply: "VM is up on 192.168.35.200 and reaches Redash; we're finishing the move this week and I'll confirm here by <date>."

## 5. Draft update to Omri Haring (Salesforce team), following the 2026-12-16 call

Send it once section 2.1 works. Omri's dashboard password does **not** go in this message: it goes through an approved secret channel.

> Hi Omri, thanks again for yesterday's call. Here is where we are, and what we need from your side.
>
> **What we decided after the call**
> - We're going with your model. Dashboard writes use each operator's own Salesforce user (SSO + MFA): Milton now, John Ostrander next, Elad later. There is no shared integration user for writes.
> - We still want a **read-only** integration user, only for the unattended refresh of the dashboard's data.
> - You'll get **view-only access to the dashboard** (no server access). The dashboard is moving to a new server; your account is already created there. I'll send the sign-in details through a secure channel once the move is done (this week). We may also need to confirm your VPN path from Israel with IT.
>
> **Audit trail in Salesforce: what we'd like your team to build**
> We want each row in a CO's Customer Onboarding History to show whether the change came from the onboarding dashboard (and which dashboard write) or was made directly in Salesforce. Today both show only the person's name. Proposed:
> 1. Fields on Customer_Onboarding__c, none of them on a page layout:
>    - `Dashboard_Write_Id__c` Text(40). The dashboard sets a new value on every update.
>    - `Onboarding_Change_Source__c` Text(80), set **only by a Flow**: "Dashboard <write id>" or "Salesforce <UTC time>". It must change on every save so that history always shows a row.
>    - Optional: `Dashboard_Action__c` Text(80).
> 2. A before-save record-triggered Flow on update:
>    - If the write ID changed, the source is Dashboard.
>    - Otherwise, if Onboarding Stage, Account UUID, Surface Account ID or Onboarding Approval Status changed, the source is Salesforce.
> 3. Field history tracking on the write ID, the source and those four fields. How many fields are tracked today? (The limit is 20.)
> 4. Field-level security:
>    - Edit on the write ID and action fields only through a "Surface Onboarding Dashboard Writer" permission set (Milton, John, Elad).
>    - Change Source read-only for everyone.
>    - Read access for the read-only integration user.
> 5. Sandbox first, please. We'll test the dashboard against it before production.
>
> **Questions**
> - Is the approval (Pending -> Approved) an Approval Process with field updates? Does a before-save Flow run on those updates, and on second saves within the same transaction?
> - Which other automations update Customer_Onboarding__c?
> - Can the permission set be session-based and tied to an External Client App, so the dashboard fields are editable only from the dashboard's sessions? If so, please send the ECA client ID.
> - The read-only integration user: what name, and when?
>
> Until these fields exist, the dashboard will show a best-effort "probable dashboard / Salesforce" view of the history on our side. It reads only and changes nothing in Salesforce.
>
> Thanks!

## 6. Next steps in order (each needs the owner's go, per step)

1. **N8 `_step40c` plus one manual push** (section 2.1). This clears "No data published yet".
2. **Owner checks the new VM in the browser:**
   - Data visible as `mmachados`.
   - `milton.viewer` must ask for a new password, and the change must work.
3. **Send the reply to Rotem** (section 4).
4. **Omri:**
   - His VPN path to 192.168.35.200:8443 from Israel. Only IT-confirmed VPN ranges go into `lan-allow`, which today is `10.213.213.0/24`.
   - Then his temporary password through an approved secret channel (not Slack, email or chat).
   - Then send him the update (section 5).
5. **Salesforce audit:** local code behind a feature flag (section 3). Any production Salesforce write needs a separate owner go.
6. **N9 cutover** (section 2.2).
7. **Open items:**
   - The old VM's cleanup (`app-r47-staged-20261216`, `incoming-r47`).
   - The US clone push (proposed task).
   - Close the leftover terminal tabs.
