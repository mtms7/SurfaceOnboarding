# 71 - Proposal: show in Customer Onboarding History which changes came from the Surface onboarding dashboard (2026-12-17)

Status: proposal only. Nothing was built in Salesforce and nothing was written. Builds on docs/70 §3, with the Salesforce team's
answer of 2026-12-17: no application (integration) user for writes; use the Customer Onboarding History instead.

## 1. The problem

Every dashboard write to Salesforce runs as the operator's **own** Salesforce user (SSO + MFA), so the History related list on a CO
shows the same name ("Milton Machado") whether Milton changed a field in the Salesforce UI or the dashboard changed it on his
behalf. History records **who** and **what**, never **through which tool**. The Salesforce team does not want a separate application
user (which would have made the tool visible as a different name), so the tool has to leave its own mark in the history.

## 2. Recommended solution: a "dashboard stamp" written in the same update

The dashboard already sends each change as one `sf data update record ... --values "Field='value'"` command. We add two stamp fields
to **that same command**. Salesforce then saves the business change and the stamp in one save, by the same user, at the same second,
and History shows them together.

### 2.1 Fields on Customer_Onboarding__c (the Salesforce team creates them)

| Field | Type | Set by | Value example |
|---|---|---|---|
| `Dashboard_Write_Id__c` | Text(40) | the dashboard, **new value on every update** | `D20261217T193000Z-1a2b3c4d` |
| `Dashboard_Action__c` | Text(80) | the dashboard | `stage_move by mmachados` / `ids_write by milton.stevenson` |

- Field history tracking **on both**, plus the business fields already tracked (Onboarding Stage, Account UUID, Surface Account ID,
  Onboarding Approval Status). History allows 20 tracked fields per object: please tell us how many are in use.
- Not on any page layout; Text, not Long Text (History stores no old/new value for Long Text).
- Edit access only through a permission set "Surface Onboarding Dashboard Writer" (Milton, John, Elad). Read for everyone who
  sees the CO, and for the read-only refresh user.

Why a **new** ID on every update: Salesforce writes no history row when a value does not change. One dashboard run makes several
separate updates (IDs, then each stage move); with one ID per run, the second update would show no stamp row and look like a
direct Salesforce edit.

### 2.2 What the History related list then shows (CO-0895 example)

| Date | Field | User | Original value | New value |
|---|---|---|---|---|
| 17/12/2026 11:30 | Onboarding Stage | Milton Machado | Approved | Onboarded |
| 17/12/2026 11:30 | Dashboard Write Id | Milton Machado | D20261217T192812Z-9f... | D20261217T193000Z-1a2b3c4d |
| 17/12/2026 11:30 | Dashboard Action | Milton Machado | ids_write by mmachados | stage_move by mmachados |
| 16/12/2026 09:05 | Onboarding Approval Status | Milton Machado | Pending | Approved |

- The 11:30 stage change has a stamp at the same second: **done in the dashboard**, by dashboard account `mmachados`, write
  `...1a2b3c4d` (that ID is also in the dashboard's own write log, with the full action).
- The 09:05 approval change has **no** stamp at that second: **done directly in Salesforce** (UI or another automation).

### 2.3 Optional, stronger: a Flow that labels every save (phase 2)

A before-save record-triggered Flow on update sets a third field, `Onboarding_Change_Source__c` Text(80), tracked, read-only for all:
- if `Dashboard_Write_Id__c` changed in this save: `Dashboard <write id>`;
- otherwise, if Onboarding Stage, Account UUID, Surface Account ID or Onboarding Approval Status changed: `Salesforce <UTC time>`.

Then direct edits are labelled explicitly ("Salesforce ...") instead of being recognized by a missing stamp. It costs one more
tracked field and a Flow; to check with the Salesforce team: Flow behaviour on a second save in the same transaction, and whether
the approval is an Approval Process whose field updates also run the Flow.

## 3. What our side does (local code, behind a feature flag, default off)

- Flag `SURFACE_SF_AUDIT_FIELDS=off|require`. Off: every command and query stays byte-identical to today (a query that names a field
  that does not exist yet would fail every read).
- `require`: before a run, one describe check (fields exist, write ID editable, Change Source not editable when 2.3 exists); missing
  means the write is refused with `audit_fields_unavailable`, never sent without a stamp.
- The 4 update builders add `Dashboard_Write_Id__c='D...' Dashboard_Action__c='<code> by <dashboard user>'` to the same `--values`;
  the 3 read-after-write checks also verify the stamp. A mismatch is `write_uncertain`, never retried.
- The dashboard write logs record the write ID, the action code and the dashboard operator.
- `/prod/approvals?co=CO-xxxx` gets a read-only "Salesforce history" panel: each history row labelled **Dashboard (who, write ID)**,
  **Not via dashboard**, or a red flag **"Dashboard?" - stamp not in our write log** (someone typed a stamp by hand).
- Until the fields exist, the panel can show a "probable" label by matching our write log against history rows by field, value and
  time. Always marked "probable".

## 4. Limits (what the stamp can and cannot prove)

- Anyone with edit access to the stamp fields could type a stamp by hand in Salesforce. Mitigations: fields not on layouts, the
  permission set, and the red flag in §3 (a stamp that our write log does not know). Full enforcement needs a **session-based
  permission set** tied to the dashboard's External Client App (sign-in with `--client-id <ECA>`); that is a later step.
- History is kept 18 months in the UI and 24 months through the API (longer only with Field Audit Trail).
- The User column stays the operator's own Salesforce user. That is intended: it is the "who"; the stamp is the "how".

## 5. Fallback if no new fields are possible: one Activity per dashboard write

If the Salesforce team cannot add fields, the dashboard can create one **Task** (or a Chatter post) on the CO after each verified
write: subject `Surface dashboard: stage Approved -> Onboarded`, description `write D20261217T193000Z-1a2b3c4d, by mmachados`.
- Needs: Activities (or Feed Tracking) enabled on Customer_Onboarding__c, and Task create rights for the operators.
- Weaker: it is a second, separate write (it can fail after the business change succeeded), it appears under Activity rather than in
  History, it can be deleted, and it adds clutter. Matching to the History row is by time, not by the same save.

## 6. Questions for the Salesforce team (Omri)

1. OK to add `Dashboard_Write_Id__c` and `Dashboard_Action__c` (Text, tracked, not on layouts)? How many tracked fields are in use?
2. Who gets the "Surface Onboarding Dashboard Writer" permission set (Milton, John, Elad)?
3. Phase 2 (§2.3): is the approval an Approval Process with field updates? Does a before-save Flow run on those and on second saves?
4. Which other automations update Customer_Onboarding__c?
5. Can a permission set be session-based and tied to an External Client App for the dashboard? If yes, the ECA client ID.
6. Sandbox first: which sandbox, and when?
7. If fields are refused: may we use one Task per dashboard write instead (§5)?

## 7. Order of work

| # | Who | What | Gate |
|---|---|---|---|
| 1 | Claude (local) | stamp and history-classifier modules + tests, flag off | none (no behaviour change) |
| 2 | Claude (local) | remove the old CO-0741 pilot write route | none |
| 3 | Claude (local) | read-only history panel ("probable" mode) | first live read: owner go |
| 4 | Salesforce team | fields, permission set, tracking (and Flow, if phase 2) in a sandbox | Omri |
| 5 | Claude (local) | flag-on paths + describe check, tested against the sandbox | owner go per sandbox write |
| 6 | Salesforce team | deploy to production | Omri + owner go |
| 7 | Owner | one production write on one CO with the flag on; check History by hand | owner go |
| 8 | Claude (local) | panel matches by write ID (no more "probable") | none |
