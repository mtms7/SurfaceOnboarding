# Agenda: Salesforce integration user for the Surface onboarding automation (call 2026-12-16)

Prepared for the owner. The assistant sends nothing. No key, token, password or customer data is in it.
Based on the request sent 2026-11-12 (email + attachment `docs/66_SALESFORCE_INTEGRATION_USER_ACCESS_LIST.pdf`) and the full request in
`docs/65_REQUEST_SALESFORCE_INTEGRATION_USER_2026-11-06.md`. Reply to that email: not seen by the assistant (Gmail connector needs reconnect).

---

## Outcome of the call (2026-12-16, with Omri Haring) - read this first

- **Audit trail exists:** the CO's **Related** tab shows **Customer Onboarding History**, the field history: who, when, old and new
  value. We want it to also show whether a change came from the dashboard or was made directly in Salesforce.
- **Omri's counter-proposal:** no single integration user for writes. Each operator (Milton, John, Elad) writes with their **own
  Salesforce user** from the dashboard, plus an extra field that marks the change as made in the dashboard.
- **Omri asked for view-only access to the VM dashboard** (omri.haring@pentera.io, Israel).
- **Our answer and next steps:** `docs/69_PROPOSAL_PERSONAL_SF_USERS_AUDIT_FIELD_AND_VM_VIEWERS_2026-12-16.md`.
  - Personal users for writes, with 3 audit fields and a before-save Flow that sets Change Source = Dashboard or Salesforce.
  - A **read-only** integration user only for the unattended VM refresh.
  - Omri as a viewer on the existing VM first. Diagnose his VPN path before that.
- The agenda below is kept as prepared. Its integration-user part now applies only to the read-only refresh user.

---

## Goal of the call (say this first)

Agree to create one API-only integration user, `surface-oi@pentera.io`, with a small permission set and JWT sign-in, so the Surface
onboarding automation stops running on my personal Salesforce login and keeps working while I'm away. Leave with owners and dates.

## Where the onboarding automation is today (context, 2 min; summary sent to Slack 2026-12-15)

**What it does**
- A CO is approved by hand in Salesforce. The business approves it, never the automation.
- The onboarding dashboard picks it up, checks the data and looks for duplicates.
- It then creates or updates the tenant in BackOffice and writes the stage and IDs back to Salesforce.
- It reads every write back to confirm it. If anything does not match or is unknown, it stops and nothing is written.
- One button per CO. A person starts every production run.

**Routes live in production**
- **CE-only new:** creates the tenant, sets max scan 24 h, and sets the operator from the Technical Advisor.
- **Surface new.**
- **Case 3 (Surface + CE new):** creates the tenant, sets max scan 90 h and the operator, and creates the primary user after the scan.
- **Surface renewals (live since 2026-11-03, first was CO-0829):** extends the interval and expiry, then writes the Surface Account ID and sets the stage to User Created.
- **Early activation** for deals whose term is still pending.
- About a dozen COs have gone through it since October, for example CO-0798, CO-0802, CO-0811, CO-0895 and the renewal CO-0829.

**Where the data comes from**
- Live reads of the Salesforce COs and DealHub subscriptions.
- A copy of production tenants (EU and US) loaded from Redash twice a day, used for the duplicate and renewal checks.

**Where it runs**
- **Production runs:** the dashboard on my PC. BackOffice has no API, so the person running it signs in with their own SSO + MFA in the automation window.
- **VM 172.26.37.20:** a read-only dashboard plus a Salesforce refresh.
- **Moving to a new VM:** IT ticket 16729, because VLAN 35 reaches Redash and VLAN 226 does not. The new VM is 192.168.35.200; Ubuntu install in progress.

**Safety rules built in**
- The approval stays manual.
- No creating or deleting records in Salesforce.
- MFA is kept.
- No passwords or tokens are stored.
- Every write is verified.

**The gap:** every Salesforce read and write still runs on my personal login. That is what the integration user fixes.

## Agenda (30 minutes)

**1. Why (3 min)**
- Today every Salesforce read and write of the onboarding automation runs on my personal user (SSO + MFA).
- **One-person dependency:** nobody else can onboard while I'm out.
- **Too much access:** my profile can change the approval status, create COs and delete DealHub rows. The automation needs edit on three fields only.
- **Unattended VM:** the VM's Salesforce refresh stops every time my sign-in expires or the VM reboots.
- **Clear audit:** changes would show as the automation user, not as me.
- The approval of each CO stays a manual step by the business. This user never approves anything.

**2. The user (5 min)** - attachment, section "The user"
- License "Salesforce Integration" (the org had 4 free in November), profile "Minimum Access - API Only Integrations", permission set
  license "Salesforce API Integration".
- Username `surface-oi@pentera.io` (or a suffix if taken). Email: a team mailbox (decide which on the call).

**3. The permission set "Surface Onboarding Automation" (7 min)** - attachment, "Object access" and "Field access"
- Read: Customer_Onboarding__c, Account, Contact (Primary User only), DealHub_Subscription__c, User (Name).
- Edit: Customer_Onboarding__c, **three fields only**: Onboarding_Stage__c, Account_UUID__c, Surface_Account_ID__c.
- Stage values it writes: Account Scanning, Scan Completed Successfully, User Created, Onboarding Completed.
- "Open Onboardings" list view shared with the user.
- Not granted: Create, Delete, approval status, comments, View/Modify All Data, Setup, Apex, Tooling, Bulk, reports.

**4. Sign-in (5 min)** - attachment, "Sign-in"
- External Client App (or Connected App) with the JWT bearer flow: certificate, no password, no MFA prompt.
- Scope `api` (plus `refresh_token` / `offline_access` only if the Salesforce CLI needs them); admin-approved users only.
- We send the **public certificate** only; the private key is generated on our onboarding host and never leaves it. Yearly rotation.
- IP restriction: our egress address (see the notes below for how to find it).
- They send back: the client ID (consumer key) and the final username. Neither is secret.

**5. Open questions for them (5 min)**
1. Is there any Flow, trigger or validation rule on Customer_Onboarding__c that limits who can change the stage or the two ID fields, or
   that runs as the changing user (for example on Onboarding Completed)?
2. Can a "Salesforce Integration" license user read list-view results and be in a public group?
3. Is an API-only user signing in with JWT exempt from the MFA requirement?
4. Contact access for the Primary User: View All Records on Contact, or through the parent account?
5. Changes will show this user as "Last Modified By". Do you want a field `Onboarding_Automation_Operator__c` (who clicked) plus field
   history on the stage and ID fields, or is Last Modified By plus our own log enough?
6. IP restriction for the integration user: which egress address will you accept? The onboarding host moves from VLAN 226 to VLAN 35
   (new VM 192.168.35.200), and the laptop changes networks, so this is probably the VPN egress. If unsure, add the restriction after the
   read-only test.

**6. Next steps and owners (5 min)** - write the answers down on the call
| Step | Owner | Date |
|---|---|---|
| Create the user and the permission set | Salesforce team | ? |
| Create the JWT app, send client ID + username | Salesforce team | ? |
| Generate the key pair, send the public certificate | Milton | after the app exists |
| Read-only test: sign in as the user, read one CO | Milton (Salesforce team informed) | ? |
| One write on a single CO, then switch over | Milton, with the Salesforce team informed | ? |

## Leave the call with

- [ ] Yes / no on the user and the permission set as listed (and any change they ask for).
- [ ] Who creates it, and by when.
- [ ] The team mailbox for the user's email.
- [ ] Answers to the 6 questions (or who will answer).
- [ ] How they want the certificate sent (it is public, so email or ticket is fine).

---

## Notes for the owner (not for the call)

- **Update 2026-12-16 (after the call), where the key lives:**
  - **If writes stay on the integration user:** key on the **PC first**. Since 2026-12-15 the PC runs unattended (dashboard watchdog
    `SurfaceOnboarding-Dashboard` and the hidden VM tunnel task), the production runs happen there, and the new VM is not built yet.
  - **If Omri's model is accepted (docs/69):** writes use personal sign-ins and need no key. The read-only integration user's key then
    goes on the **new VM** (192.168.35.200), the host that must refresh without a person.
  - One key per host; moving means a new key pair and a certificate swap.
- **IP restriction:** now question 6 in the agenda. The laptop changes networks and the host moves to VLAN 35, so expect the VPN egress,
  or add the restriction after the read-only test.

- **Update 2026-12-15:** the onboarding host is moving to the new VM 192.168.35.200 (VLAN 35, IT ticket 16729). Put the key there first,
  because that host must run without me; the PC keeps my personal login for now. The egress IP may change after the move to VLAN 35, so ask
  them to add the IP restriction after the read-only test.
- **Where the key lives - decide before the call:** docs/65 (2026-11-12) said the Windows onboarding host first, the VM later. For the
  unattended goal, putting the key **on the VM first** makes more sense (the VM needs it to refresh without you). The PC dashboard could
  keep your personal login until a second step. One key per host; moving means a new key pair and a certificate swap.
- **Egress IP for the IP restriction:** in Salesforce, Setup > Login History shows today's sign-in from the VM (2026-12-09, Salesforce
  CLI) with its source IP; that is the address to give them. If IT moves the VM to VLAN 35 (ticket 16729), check again afterwards: it may
  or may not change the public address. If unsure, ask them to add the restriction after the read-only test.
- **Do not agree to:** Edit on approval status or comments, Create/Delete, or "Modify All Data to make it simpler". The production
  approval stays manual in Salesforce.
- **After the user exists (each step with your go):** key pair on the VM (the assistant never reads the private key), JWT login on the VM
  replacing the memory-only SSO session (`surface-sf-login`), read-only proof, then the switch. Code changes are listed in docs/65,
  section "After the user exists".
- **Bring:** docs/66 (PDF) to share on screen.
