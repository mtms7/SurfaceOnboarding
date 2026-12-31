# 73. The PC and the VM run the same release (owner rule 2026-12-30)

> "any modification we release and push on the 192.168.35.200 must be done in 127.0.0.1, this should be a replication, and keep the same
> data and modifications, and able to rollback in case an issue happen"

## Rule

1. One release is one commit. The VM archive is built from that commit; the PC checkout moves to the same commit.
   The archive leaves out notes no code reads: `docs/`, `diagrams/`, `COMMAND_TO_PASTE.md` and `integration/IMPLEMENTATION_PLAN.md`
   (from r54; the release checker allows 8 MB unpacked).
2. The PC goes first on an update and first on a rollback. The PC runs every create, so the VM button must never offer a route the PC does
   not know, and an older release cannot read an approval of a newer route.
3. A release is finished only when both menus show the same line, for example `Release r54 - code 1a2b3c4d5e6f`.

`integration/onboarding/release_identity.py` holds the release name (raise it with every release) and the code fingerprint: one hash over
`integration/onboarding/*.py` and `tools/*.py`, the same on Windows and Linux. The dashboards show the code they loaded at start. The PC
menu says "Restart needed" when the files on disk are newer than the running dashboard.

## Tools

| Side | Check | Update | Rollback |
|---|---|---|---|
| PC | `tools/pc_release.ps1 -Mode Status` | `-Mode Activate -Commit <commit> -Code <fingerprint>` | `-Mode Rollback` |
| VM | `_stepNN_newvm_rNN.sh check` | `stage`, then `activate` | `rollback` |

The PC script copies the data files first (`%USERPROFILE%\.surface-onboarding\pc-releases\`), only moves the checkout forward or back to the
saved commit, keeps local notes, refuses during a production run, and lets the watchdog restart the dashboard. A step that fails puts the
checkout back where it was, so the command can be run again. Rollback never deletes data.

An older release refuses the whole approvals file when one approval names a route it does not know. `integration/onboarding/release_data.py`
(run by the PC script) therefore moves such approvals to `integration/attended_reset_backups/production_create_approvals.set-aside.json` on a rollback and brings
them back with the next release that knows the route. After a PC rollback, send the records to the VM once (task
`SurfaceOnboarding-CloneToVm`) before the VM is rolled back, so the VM does not keep the newer approvals either.

Both sides always move together. An older VM refuses the whole records copy when it holds an approval of a route it does not know, so do not
start a CO of a new route before the VM is on the new release, and do not roll back only the VM.

From r56 on, one more thing for a rollback to r55: when the column of docs/75 was added in Redash, remove it first, or the r55 collectors stop.

## Data: what is the same and from where

| Data | PC | VM |
|---|---|---|
| Customer Onboardings | live Salesforce read | its own Salesforce refresh into a snapshot |
| Tenant inventory (EU, US) | Redash queries 253 and 257 | the same two queries, its own collector |
| Create records and approvals | written here, the only source | copy sent by the PC task `SurfaceOnboarding-CloneToVm`, hourly |
| Sign-in accounts | PC account store | VM account store (separate on purpose: viewers exist only there) |

So an onboarding started from the VM shows its result on the VM after the next hourly copy, up to one hour later.

## Next release: the onboarding runs completely on the VM (owner request 2026-12-30)

> "this should run completely in 192.168.35.200 the VM so if im log from off my laptop this should whitout issues"

This replaces the "own PC" plan below, which was chosen before: with the run on the VM, nobody needs a PC set up. BackOffice has no API or
token, so the run still needs a browser and a person who signs in with SSO and MFA. The browser moves to the VM and the person sees it
inside the dashboard page; after the sign-in the laptop can be switched off.

Already on this VM: Salesforce (the owner's session, in memory, `surface-sf-login`) and the hourly production copy. The old rule "no browser
on the VM" (docs/34, 36, 40) was about `workato-opa-01`, which shared the server with the Workato agent; this VM does not.

1. **Check the server** (`_check_vm_can_run_onboardings.sh`, read-only): can it reach BackOffice, and what is not installed.
2. **Browser on the VM:** Chrome in a virtual screen, its own system user, profile in memory only, removed after each run.
3. **The window in the page:** shown only to the signed-in person who started the run, through the same nginx and sign-in, no new port, no
   clipboard or file transfer, no recording, closed after the sign-in or 15 minutes.
4. **Runner on Linux:** the Windows-only parts (docs/54 C2, C3), the full suite on the VM, then a read-only rehearsal.
5. **Records and approvals on the VM:** they move from the PC once, so that only one machine can approve and create.
6. **Who:** first the owner; then every enabled super admin and operator, each with their own sign-in.

Needs before it goes live: the owner's go, and an answer from SecOps on a signed-in BackOffice browser on this server (docs/55 part 1). Until
then the PC runs the create and the VM shows it live.

## Earlier plan, replaced: each admin on their own PC (owner decision 2026-12-30)

> "the point is me, and any other admin and super admin user can run an onboarding from the 192.168.35.200"

Asked where the BackOffice sign-in (SSO and MFA) of another admin should happen, the owner chose **their own PC**: each person signs in as
themselves, so BackOffice and Salesforce show who did it (docs/69 model). Not built in r54: until then only the one account in
`SURFACE_ONBOARDING_REMOTE_START_OWNER` can start a run (docs/62 G2), on the owner's PC. What it needs:

1. **VM, who may click:** every enabled super admin and operator account of the VM's account store (`_is_remote_start_owner` allows one
   account today). Viewers never. The VM has no role called "admin"; "admin" is taken as `operator` (to be confirmed by the owner).
2. **VM, one queue per person:** today there is one request file, and the reply to a poll does not depend on which PC asks, so the first PC
   that asks would take another person's request (and refuse it as `wrong_requester`). The request file, the "PC connected" stamp, the
   15-minute pause and the 3-per-hour limit become per person. A CO that one person has in progress is refused for everyone else.
3. **Transport, one key pair per PC:** the VM reads the person from the key, never from the message. A PC can then collect only its own
   person's requests, and one PC can be switched off alone. The SSH line also names the PC's address today (`from=`).
4. **PC, who may approve:** the approval issuer and the Salesforce user are that person, on that person's PC only (docs/69).
5. **Records from several PCs:** the VM keeps one set of create records and refuses a push with fewer records than it has
   (`records_shrunk`), so a second PC could not send at all. They must be kept per PC and shown together. Every PC must also read the
   others' attempts before a create; the live BackOffice duplicate check stays the last guard against two creates of one CO.
6. **Per admin PC, once:** Windows PC on the VPN, Chrome, the dashboard at the same release, Salesforce CLI sign-in, the key pair, the
   scheduled tasks. One setup script; the person types their own passwords and codes.

Order of work: 3 and 2 first (they decide the message format), then 1, 5, 4, 6. Test with a second Windows account or PC before the first
real use by another person. The owner's own flow must keep working at every step.

## Before a package is built: run the tests the way the VM does (2026-12-30)

The VM runs every test file in ONE process (`python -m unittest discover -s integration/tests -t .`). A run that starts one process per
file is faster, but it cannot see a test that leaves something switched on for the tests after it. The first r56 package failed its stage
on the VM for that reason (2 of 4,614 tests; the product code was right, nothing was activated). So the unpacked package also gets one
run in one process on the PC before the VM commands are given to the owner.
