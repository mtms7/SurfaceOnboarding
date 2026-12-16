# Proposal: personal Salesforce users with a "done in the dashboard" audit trail, and VM viewer access (2026-12-16)

Written after the call with Omri Haring (Salesforce team) on 2026-12-16. Proposal only: nothing was sent and nothing was changed in
Salesforce or on a VM. Each step below needs the owner's go. It contains no key, token, password or customer data.

---

## 1. What came out of the call

1. **Audit history already exists.** The CO page has a **Related** tab with **Customer Onboarding History**. This is Salesforce field
   history tracking: who changed which field, when, and the old and new value. We want that history to also say **where** the change was
   made: in the onboarding dashboard, or by hand in Salesforce.
2. **Omri wants view-only access to the VM dashboard.** omri.haring@pentera.io, located in Israel. He should see the dashboard to
   understand it, and must not be able to change anything.
3. **Omri's counter-proposal:** instead of one dedicated integration user, each of us (Milton, John, Elad) uses our **own Salesforce
   user** from the dashboard. Each of us can run onboardings as an administrator, and an extra field shows that the change came from the
   dashboard and not from Salesforce directly.

## Owner decisions (2026-12-16, after this proposal)

1. **Hybrid model accepted.**
   - Personal Salesforce users (SSO + MFA) for writes, with the audit fields.
   - A **read-only** integration user for the unattended VM refresh.
2. **Viewers get the dashboard only, never the VM.** This applies to Omri and every future view-only user: no SSH account, no shell, no
   server login. They reach the web page and nothing else.
3. **Omri on the existing VM (172.26.37.20) first**, before the new VM is ready.
4. **Sign-in: a dashboard account with a temporary password (later decision the same day; replaces "OneLogin").**
   - The super admin creates the account with a temporary password and shares it through an approved secret channel.
   - The person must choose their own password at the first sign-in.
   - Operators then sign in to Salesforce with SSO on the PC's Sessions page.
   - The same flow applies to every new user. On the VM this needs the switch built on 2026-12-16 (section 5.2).
5. **Operators:**
   - Milton (admin).
   - **John Ostrander**, Escalation Engineer (NA), USA, john.ostrander@pentera.io.
   - Elad is added later.

## 2. Recommendation (short)

- **Accept Omri's model for writes.** The person who clicks writes with their own Salesforce user, signed in with SSO + MFA. That user is
  "Last Modified By" and appears in Customer Onboarding History. Add three audit fields, plus a small Flow that labels every change
  **Dashboard** or **Salesforce**. The labelling is decided inside Salesforce, so the dashboard cannot simply claim it.
- **Keep the integration user, but read-only.** It is only for the unattended Salesforce refresh on the new VM (192.168.35.200). It has no
  Edit on anything, so the ask to the Salesforce team gets smaller and safer.
- **Omri as viewer now, on the existing VM**, with the same mechanism Elad got on 2026-11-19. Diagnose his network path first (section 5).
  Move to OneLogin sign-in on the new VM so no dashboard passwords are handed out.

## 3. Personal Salesforce users from the dashboard (Omri's model, made secure)

### 3.1 How a write works

1. The person signs in to the dashboard. On the PC today this is Salesforce/OneLogin SSO. Their dashboard role comes from the users file:
   viewer, operator or admin. These roles already exist in `integration/onboarding/users_file.py`.
2. For any Salesforce write, the dashboard uses **that person's own Salesforce session**, signed in with SSO + MFA:
   - The session is held in memory only and never written to disk or a log.
   - It is never shared with another person.
   - A viewer's session is never used for a write.
3. The dashboard refuses the write (fails closed) if:
   - the Salesforce user of the session is not the signed-in dashboard person; or
   - the person is not an operator or admin; or
   - the person does not hold the Salesforce permission set below.
4. Each write is **one** update that sends:
   - the business field: Onboarding_Stage__c, Account_UUID__c or Surface_Account_ID__c, exactly as today;
   - a new unique run ID;
   - a short action text.
5. Read-after-write checks the value, the run ID, and that Salesforce labelled the change **Dashboard**. Any mismatch stops the
   onboarding, as today.

BackOffice does not change: it has no API, so it is already each person's own SSO + MFA in the automation window. With this model,
Salesforce and BackOffice both show the real person.

### 3.2 Fields to ask the Salesforce team for (Customer_Onboarding__c)

| Field (suggested API name) | Type | Who sets it | Field history |
|---|---|---|---|
| `Onboarding_Change_Source__c` | Picklist: `Dashboard`, `Salesforce` | **The Flow only**, never a person or the dashboard | Tracked |
| `Dashboard_Run_Id__c` | Text(40) | The dashboard, a new value on every write | Tracked |
| `Dashboard_Action__c` | Text(255) | The dashboard, for example `CE-only create: stage -> User Created (readback OK)` | Tracked |

Also ask for field history to be turned on, if it is not already, for Onboarding_Stage__c, Account_UUID__c and Surface_Account_ID__c.

**Watch the limit:** an object can track at most 20 fields without Field Audit Trail. Ask how many are already tracked. History is kept
for 18 months, or longer with Field Audit Trail.

### 3.3 The Flow that decides "Dashboard" or "Salesforce"

A **before-save record-triggered Flow** on Customer_Onboarding__c, on update. The Salesforce team builds and owns it:

- If `Dashboard_Run_Id__c` changed in this save, set `Onboarding_Change_Source__c = Dashboard`.
- Otherwise, if Onboarding_Stage__c, Account_UUID__c or Surface_Account_ID__c changed, set `Onboarding_Change_Source__c = Salesforce`
  and clear `Dashboard_Action__c`.

**Result in Customer Onboarding History:**
- A dashboard click shows the person, the stage change, Change Source -> Dashboard, the run ID and the action text.
- A manual edit in Salesforce by the same person shows the stage change and Change Source -> Salesforce.

### 3.4 Keeping the label honest (security)

Someone could type a run ID by hand to make a manual edit look like a dashboard one. Layers, from weakest to strongest:

1. **Page layout:** `Dashboard_Run_Id__c` and `Dashboard_Action__c` are not on any page layout, and `Onboarding_Change_Source__c` is
   read-only on the layout.
2. **Field-level security:** Edit on the two dashboard fields comes only from a permission set, **"Surface Onboarding Dashboard Writer"**,
   assigned only to the dashboard operators and admins (Milton, John, Elad).
3. **Strongest, ask whether they can do it:** make that permission set **session-based**, activated only for sessions of the dashboard's
   External Client App. A person editing in the normal Salesforce UI then has no Edit on the dashboard fields at all.
4. **Cross-check on our side:** the dashboard keeps its own local log line per write with the same run ID. A Salesforce history row marked
   Dashboard whose run ID is not in our log is a red flag.

### 3.5 Sign-in for personal users

- **External Client App** "Surface Onboarding Dashboard", using the **authorization code flow with PKCE**:
  - No client secret on the PC or VM.
  - The person signs in through OneLogin SSO + MFA in their own browser window.
  - Callback on the dashboard host only: `http://localhost:8012/...` on the PC, and the new VM's https address later.
- Scope `api` only. No `refresh_token`, so the session ends when it expires or the person signs out.
- **Admin-approved users only:** the same people as the Writer permission set.

### 3.6 What changes in our code (later, each with the owner's go, tests first)

- Replace the single owner pin `SURFACE_SF_EXPECTED_DATA_USER` (set in `tools/start_attended_dashboard.ps1`) with "the Salesforce user of
  the write session must be the signed-in dashboard person". Fail closed on any mismatch.
- Add the run ID and action text to the three existing write paths. Add the Change Source and run ID check to the read-after-write.
- Refuse writes while the three audit fields are missing from the object's describe, for example before Salesforce deploys them.
- No change to what is written: still only the three business fields, and still no Create, Delete, approval or comment writes.

### 3.7 Pros and cons against the single integration user

| | Personal users (Omri) | One integration user (docs/66) |
|---|---|---|
| Who appears in history | The real person | Always the integration user (needs an extra "who clicked" field) |
| Shared secret | None: SSO + MFA per person | A private key on one host |
| Least privilege | Personal profiles are broad; the dashboard only sends the allowed fields | Edit on 3 fields only |
| Works while Milton is away | Yes, if John or Elad run it | Yes |
| Unattended VM refresh | No: needs a person's session | Yes |

**That is why the recommendation is a hybrid:** personal users for writes, and a **read-only** integration user for the unattended VM
refresh.

## 4. Roles on the dashboard

| Role | Can do | Who (proposal) |
|---|---|---|
| viewer | See pages only; no buttons that act; dashboard only, no VM login | Omri (VM); Elad on the VM today |
| operator | Run onboardings with their own Salesforce + BackOffice sign-in | John Ostrander (john.ostrander@pentera.io); Elad later |
| admin | Operator plus manage dashboard users | Milton |

- **On the VM today (phase 1)**, every POST is refused for every role (`VM_OPERATOR_POSTS` is empty). A viewer on the VM therefore cannot
  change anything, even by mistake.
- **Production runs stay on the PC** until the new VM's phase 2 (docs/54) is designed.
- "Each of us can run as an administrator" therefore needs either a dashboard on their own PC, or the phase 2 VM. That is a separate
  decision.

## 5. Omri as a viewer, and the VPN access problem

**Today's mechanism**, on the existing VM 172.26.37.20, VLAN 226, `https://172.26.37.20:8443`. It was set up for Elad on 2026-11-19 and
has three checks:

1. The client address must be in `/etc/nginx/surface-onboarding/lan-allow.conf`. Today that is `allow 10.213.213.0/24;`, the FortiClient
   VPN pool this PC gets.
2. HTTP basic auth (`/etc/nginx/surface-onboarding/htpasswd`, bcrypt), added with `integration/deployment/vm_pilot/_step16a_vm_lan_users.sh`.
3. The email must be in `/etc/surface-onboarding/users.txt`. The role defaults to viewer.

**Likely VPN problem.** This is an assumption to verify: someone in Israel may connect from an office network or a different VPN pool.
That means either no route to 172.26.0.0/16 (timeout), or an address outside 10.213.213.0/24 (nginx answers 403).

**Steps, each only after the owner's go:**

- **V1 (Omri, read-only):** on the VPN, run `Test-NetConnection 172.26.37.20 -Port 8443` and open `https://172.26.37.20:8443/`. Note the
  result:
  - Timeout: routing. Ask IT whether his VPN or office network routes to VLAN 226 (and later to VLAN 35, 192.168.35.0/24).
  - 403: nginx refused his address. Go to V2.
  - 401 (password prompt): the network is fine.
- **V2 (owner, VM, read-only):** find his source address in the nginx error log ("access forbidden by rule, client: ...") and show
  `lan-allow.conf`.
- **V3 (owner, VM):**
  - Back up `users.txt`, then add the line `omri.haring@pentera.io` (no role word means viewer).
  - Copy `_step16a_vm_lan_users.sh` to the VM. `/tmp` may have been cleared by the 2026-12-13 reboot.
  - Run `sudo sh /tmp/_step16a_vm_lan_users.sh add omri.haring@pentera.io`.
  - The password (14+ characters) is typed only at the hidden prompt.
  - Share it with Omri only through an approved secret channel: not Slack, email or this chat. Ask him to keep it for this VM only.
- **V4 (owner, VM, only if V2 shows an address outside the allowed range):**
  - Add **only a VPN pool range** that IT confirms; adding a non-VPN range needs SecOps (rule in the nginx template).
  - Back up first, then `nginx -t`, then reload.
- **V5 (Omri):** sign in. Expected: the pages load, there are no action buttons, and his role shows as viewer.

**On the new VM 192.168.35.200:**
- Same three checks during the build (N5-N8), copying `users.txt` with Omri and Elad as viewers.
- **Better:** OneLogin through oauth2-proxy. The code already trusts `X-Forwarded-Email` only from the local proxy plus the shared secret.
  Users then sign in with SSO + MFA and nobody hands out a dashboard password. This needs IT to create a OneLogin app for the VM.

### 5.1 OneLogin sign-in (proposed, then NOT chosen: see 5.2; kept for reference)

This replaces V3. V1, V2 and V4 still apply for the network part. The pieces already exist in the repo and were never installed:
- `integration/deployment/vm_pilot/oauth2-proxy.cfg.template`: OIDC with PKCE, the `authenticated_emails_file` allow-list, secure cookie
  for 12 h, no token passed to the dashboard.
- `surface-onboarding-oauth2-proxy.service.template`.
- `nginx-surface-onboarding.conf.template`.
- The dashboard trusts `X-Forwarded-Email` only from the local proxy plus the root-owned shared secret. The viewer role then comes from
  `users.txt`.
- **Why this satisfies "dashboard only":**
  - The viewer authenticates to OneLogin. The VM sees only an email address.
  - Nobody gets a Linux account, an SSH key or a password on the VM.
  - On the VM every POST is refused for every role.

**Steps (each with the owner's go):**

- **O1 (owner sends, Claude drafts): request to the OneLogin / Identity admin (IT).**
  - An OIDC web app "Surface Onboarding Dashboard" using the authorization code flow with PKCE.
  - Redirect URIs, registered now so the VM move needs no second request:
    - `https://172.26.37.20:8443/oauth2/callback` (existing VM);
    - `https://192.168.35.200:8443/oauth2/callback` (new VM).
  - Scopes: openid, email, profile.
  - Assigned users: milton.stevenson, omri.haring, john.ostrander, elad.mendel (@pentera.io).
  - The client secret goes into the VM file `/etc/oauth2-proxy/client-secret.value` (mode 0400). The owner or IT types it; it is never
    sent by chat or email and never seen by Claude.
  - Also ask SecOps whether the self-signed certificate is acceptable, or whether IT issues an internal one.
- **O2 (VM, read-only):**
  - Check whether the `oauth2-proxy` binary or package is available for Ubuntu 22.04 on the existing VM, and its version.
  - Read the current nginx sites and `lan-allow.conf`.
- **O3 (VM, after O1 returns the client ID):**
  - Install oauth2-proxy (binary checksum verified).
  - Fill the config from the template: client ID, issuer, redirect URL.
  - Create `cookie-key.value` from random bytes on the VM.
  - Create `allowed-emails.txt` with the four emails.
  - Add `omri.haring@pentera.io` (viewer) to `users.txt`.
  - Switch the 8443 LAN site from basic auth to `auth_request` through oauth2-proxy. Keep the VPN allow-list.
  - Back up every file first; `nginx -t`; reload. Rollback = restore the backups and reload.
- **O4:** Omri, Elad and the owner each sign in with OneLogin. Expected: the pages load, the role shows as viewer, and there are no action
  buttons. Then remove the htpasswd entries.
- **Network (V1/V2/V4 above):** still needed for Omri in Israel. OneLogin does not fix routing or the VPN allow-list.
- **New VM:** repeat O3 with the second redirect URI during N5-N8.

### 5.2 Chosen route: local dashboard accounts on the VM (owner decision 2026-12-16, step A built)

**What was built (local code, tests; not deployed):**
- **The switch.** `SURFACE_ONBOARDING_VM_LOCAL_ACCOUNTS=1`, together with `SURFACE_DASHBOARD_ACCOUNTS_DIR`, turns on the local-accounts
  sign-in on the VM.
  - The `X-Forwarded-Email` proxy header is then ignored. Identity is the local session cookie (Secure, HttpOnly, 12 h).
  - Only sign-in, change own password and sign-out are accepted. Every other POST stays refused for every role, including the Users page.
  - A new user is sent to "Change password" until they choose their own password.
  - A disabled or removed account is signed out at the next request.
  - Every sign-in, failed sign-in, sign-out and password change goes to the encrypted, chained audit log.
- **Account commands.** `tools/dashboard_accounts.py` gains `add-user --username <name> --role viewer|operator`, `reset-password`,
  `disable`, `enable` and `remove`.
  - The temporary password is typed twice at a hidden prompt.
  - Refusals happen before any prompt: no super admin, an existing name, the super admin itself.
  - Every change is audited without the password.
- **Tests:** `integration/tests/test_vm_local_accounts_2026_12_16.py`.

**Steps still to do (each with the owner's go):**
- **B. Deploy to the VM:**
  - Release r46, with the usual stage/activate scripts and a rollback.
  - Install the `cryptography` package for the VM's Python, if it is missing.
  - Create the store folder `/var/lib/surface-onboarding/accounts` with its key under `/etc/surface-onboarding/`, readable only by the
    service user.
  - Add the two variables to the dashboard service.
  - nginx LAN site: remove basic auth. Keep the VPN allow-list, HTTPS and the rate limit. Back up first, then `nginx -t`, then reload.
- **C. Accounts on the VM (owner, VM shell, as the service user):**
  1. `init-superadmin --username mmachados`.
  2. `add-user --username omri.haring --role viewer`. The owner shares the temporary password through an approved secret channel.
  3. Omri runs the network test (V1). If he sees a 403, add only an IT-confirmed VPN range (V4).
  4. Omri signs in, sets his own password, and sees the read-only dashboard.
  5. Later users, such as `john.ostrander` (operator, PC) and Elad, use the same `add-user` command.

## 6. Questions to send to Omri / the Salesforce team

1. Can you create the three audit fields and the before-save Flow (section 3.3)? Who owns the Flow?
2. How many fields on Customer_Onboarding__c are already history-tracked (limit 20)? Is Field Audit Trail available?
3. Can "Surface Onboarding Dashboard Writer" be a **session-based** permission set, activated only for sessions of the dashboard's
   External Client App?
4. Can you create the External Client App (authorization code + PKCE, scope `api`, admin-approved users)?
5. Does John Ostrander (john.ostrander@pentera.io) have Edit on Customer_Onboarding__c today, and can he get the Writer permission set?
   (Elad is added later.)
6. Is a **read-only** integration user for the unattended VM refresh acceptable (docs/66 without the Edit part)?
7. Which egress IP (VPN) should the integration user be restricted to, now that the host moves to VLAN 35?
