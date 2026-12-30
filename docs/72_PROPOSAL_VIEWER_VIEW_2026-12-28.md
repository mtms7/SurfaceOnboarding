# 72 - Proposal: a dedicated read-only view for viewers (Omri and others) (2026-12-28)

Status: **step 1 built on this PC** (owner go 2026-12-28), in release r51 (built 2026-12-29),
staged but not active on the VM, not committed. **Section 10 (release r52, live on the VM since 2026-12-30 02:00 UTC; r53 with the tenant details since 02:27 UTC) replaces r51.** The new Salesforce queries have
never run against the real Salesforce. The proposal was reviewed by three agents (security, data, usability); the code was not.

## 1. What was asked

- **Omri Haring (Salesforce team, Israel):** asked for view-only access on the 2026-12-16 call, "to understand it" (docs/68, docs/69).
  No list of pages or fields exists in the call notes or on Slack. Omri's 2026-12-20 message offers new Salesforce validations to stop
  unapproved users from editing; it is not answered yet.
- **Owner (2026-12-28):** viewers never onboard. They check **what has been done** and **what is next**, and see only that.
- **Owner (2026-12-16):** viewers get the dashboard only, never the VM.

## 2. What a viewer gets today (r50; code reading plus pages rendered with synthetic data)

- **Cannot onboard:** every viewer POST is refused except sign-out and changing their own password.
- **Can read almost everything an operator reads:**
  - CO pages: domains, email domains, primary user, Onboarding Comments, Account UUID, Surface Account ID;
  - `/onboard/CO-x`: also the names and domains of matching tenants, and both approvals;
  - `/prod/tenants` (all production tenants), `/prod/approvals` (approval IDs, issuers), `/search`;
  - by typing the address: `/dev`, `/dev/onboarded`, `/inventory`, `/prod`, `/prod/matches`, run status.
- **Operator wording** everywhere: "Open this CO on my PC", collector commands, "Create locked".
- **History does not work on the VM:** it needs the Salesforce CLI, which is off there.
- **No complete "done" list:** the queue is the Salesforce list view "Open Onboardings". A CO that leaves it keeps a CO page only if this VM
  carried it before.

## 3. The view (every account with the viewer role)

One page, three lists, no other menu item, plus a small CO page. The exact Salesforce stage is always shown next to our words.

| List | What is in it | Columns | Order |
|---|---|---|---|
| Next to onboard | no tenant yet | CO, account, product / type, start date, Salesforce approval, status and reason, who acts next | start date; no date last |
| In progress | Account Scanning to User Created, or a create not confirmed yet | CO, account, product / type, Salesforce stage, status | needs attention first |
| Done, last 30 days | Salesforce stage Onboarding Completed only | CO, account, product / type, completed date, dashboard record, tenant check | newest first |

**Status words:** Waiting for Salesforce approval / Approved; onboarding opens <date> / Approved; start date not available / Ready to
onboard / Ready to renew / Approved; needs manual onboarding / Needs attention: possible existing tenant / Needs attention: creation not
confirmed / Not verified: tenant check unavailable.

**CO page:** stage timeline and dated checks, plus a link to the CO in Salesforce.

**Honesty rules (from the data review):**
- "Dashboard record found" or "No dashboard record". Never "by hand": a missing record is not proof.
- "Tenant created and read back", "Account UUID written and re-read", "Moved to <stage> and re-read". Never a plain "verified".
- Done date only from `Completed_Time_Stamp__c`; `LastModifiedDate` moves with any edit.
- Completion is Salesforce's own stage. All 9 completion moves in our log ended `write_uncertain`, none verified.
- A list that cannot be loaded says so and its count is a dash, never 0. Data older than 6 hours: amber banner, and "Ready" becomes "Was
  ready at <time>".

**Never shown:** domains, primary user, comments, full IDs, approval IDs and issuers, tenant list, other tenants, Dev pages, logs, commands.

**Changed on 2026-12-29:** the owner opened Tenants (search) and Approvals to viewers. Section 10 replaces "one page, no other menu
item" and, for those two pages, the "Never shown" line above.

## 4. Extras

| Extra | When |
|---|---|
| Reason and who acts next on every waiting CO | first release |
| Link to the CO in Salesforce (needs the CO record ID published) | first release |
| Search by CO or account (only over what is displayed) | first release |
| Data times: Salesforce, tenant check, dashboard records | first release |
| One contact line; short hints on stage names | first release |
| Log of pages a viewer opened (sign-ins are already logged) | first release |
| "Changed by dashboard / Salesforce" per CO (docs/71 fields, Omri's team) | next; most useful for Omri |
| Filters by product and month; monthly History | later |
| CSV download | not recommended: customer data leaves the dashboard; Salesforce has reports |

**Different from the proposal, as built:**
- Renewals show "Not tracked for renewals" as dashboard record: the renewal log is not pushed to the VM.
- The tenant check of a Done CO often reads "Not verified": the VM has check inputs only for COs it still carries.
- The page-view log keeps the user, "/" or the CO number, and the result; never the search text or an unknown address.
- Applies to VM viewers only. The PC dashboard (localhost) is unchanged.

## 5. How it is enforced

- In `do_GET`, right after the identity and password-change checks and before the cache refresh: a viewer goes to a separate handler that
  answers only `/`, `/co/CO-x`, password and sign-out. Everything else is 404.
- Separate page shell and error page (the operator shell always adds the full menu and search).
- New module `integration/onboarding/viewer_view.py` builds the lists from an explicit list of fields; reasons are fixed phrases.
- Tests: every route, alias and error page as a viewer; planted values in each excluded field; operator pages unchanged; hand-onboarded,
  stale and missing data.

## 6. Data

- **Already on the VM:** Next, In progress, the checks.
- **Two new read-only Salesforce queries (the first live run needs the owner's go):** (1) COs in stage Onboarding Completed in the last
  90 days: record ID, CO, account, product, type, completed time, at most 500; (2) the record IDs of the queued COs, for the Salesforce
  link. Published as `viewer_data.json` with the time of the queue read. They run in the owner's own Salesforce session on the VM, with the
  existing refresh. If one fails, the queue refresh continues and the last good data keeps its own time.
- **Until the first refresh after the release:** Done shows a dash and nothing reads "Ready".
- **Rollback:** after going back to an older release, run the VM refresh once before the next records push (the older release refuses the
  new file name).

## 7. Order of work

| # | Who | What | Gate |
|---|---|---|---|
| 1 | Claude | build the view, the queries and the tests (local) | **done 2026-12-28** |
| 2 | Claude | release r51 (this view + the `pc_offline` message of 2026-12-28), upload | **built, uploaded and staged 2026-12-29** (VM suite 4,474 OK); **replaced by r52**, built 2026-12-29 |
| 3 | Owner | stage, activate; first run of the new queries | owner go |
| 4 | Owner | check as `milton.viewer` in a private window | **done 2026-12-29 on r52** ("Looks right") |
| 5 | IT | confirm Omri's VPN range; add it to `lan-allow` (today only `10.213.213.0/24`) | IT answer |
| 6 | Owner | reset Omri's temporary password, restart the dashboard, send it through an approved secret channel | - |

Should fix, not blocking: `dashboard_accounts.py` and the dashboard can write the audit log and accounts at the same time (restart after an
account change); a password change does not end other sessions; no MFA on dashboard accounts; repeated wrong passwords can lock an account.

## 8. Questions for Omri

1. What do you need most: the status of a CO, or who changed a record?
2. Is stage "Onboarding Completed" your "done", and is `Completed_Time_Stamp__c` also set when someone completes a CO manually?
3. Until the stamp fields exist (docs/71), is "No dashboard record" useful or confusing?
4. Your 2026-12-20 offer: which validation would you add to stop edits by unapproved users, and on which fields?

## 9. Not verified

The live VM's contents and settings, the new pages of section 10 with real data, the filter of the "Open Onboardings" list view, field access for the new queries, the Salesforce link
host (`pentera.my.salesforce.com`, taken from our login command), Omri's VPN range.

## 10. Wider viewer access and the Users page (owner request 2026-12-29)

**Request:** a user for Hariessh (Technical Support, Americas) with the same access as Omri; the super admin can create users; viewers see
the Onboarding tab without being able to onboard, search tenants, and see approvals.

**Every viewer (Omri, Hariessh, later ones) gets:**

| Menu item | Shows | Leaves out |
|---|---|---|
| Onboarding | the three lists and the CO page of section 3, plus links from a CO to its approvals and to the tenant search | domains, primary user, comments, IDs, every button |
| Tenants | a search (2 characters or more, at most 50 rows): name, region, main domain, licence type and dates, last scan with its time, primary user present or missing, account state. **From r53**, a Details section per tenant with the operator's facts: tenant ID (and "no UUID"), quota, alternate domains, scan interval, SpyCloud, account, licence start, last scan and its duration, the dashboard's newer BackOffice check if there is one. The search also takes a whole tenant ID or an alternate domain | the UUID itself, who the primary user is, source details; the full list is never shown at once |
| Approvals | the dashboard's create approvals: CO, customer, route, who approved, approved, expires, status | approval ID |

- Summary approvals (4 hours) stay out: they are not published to the VM.
- A region that could not be loaded says so, so "no tenant" is never read from missing data.
- Checked against the Omri review (sections 2 to 4). Still closed: History (does not work on the VM), Sessions, Users, Dev pages, matches,
  the operator CO page, run status, commands. Every viewer POST is still refused except own password and sign-out.
- Page views are logged with the page, never the search text.
- The tenant details were first left out (r52); the owner asked for them on 2026-12-29 so that viewers can validate a tenant.

**Users page on the VM** (`/admin/users`): only for the enabled super admin of the VM's own account store. Add a viewer or operator with
a temporary password, change role, reset password, disable, enable, remove; the activity log is on the same page. The super admin role
cannot be given there: `approval_identity` maps the super admin to the owner's e-mail for production approvals, so a second one would
approve as the owner. A reset or disable now signs the person out at once.

**Next, not built:** "Changed by dashboard / Salesforce" per CO (needs the docs/71 fields from Omri's team); a list of COs completed more
than 90 days ago; dashboard sign-in with MFA.
