# SecOps request: run Surface onboardings completely on surface-oi-01 (2026-12-30)

**Status: DRAFT for the owner to send. Not sent, not approved, nothing built or installed.** It replaces the D3-D5 part of docs/55 for this
VM: docs/55 asked for a separate, temporary server; the owner now wants the run on the dashboard VM itself.

## Text to send

Subject: Approval request: BackOffice browser session on surface-oi-01 (192.168.35.200)

Hi team,

I'd like your approval to run our Surface customer onboardings completely on our internal VM surface-oi-01, instead of on my laptop.

Today: the dashboard runs on the VM, but the onboarding itself runs on my laptop. A browser opens there, I sign in to BackOffice with SSO and MFA, and the tool creates the tenant and updates Salesforce. If my laptop is off, nobody can onboard.

What would change:
1. Google Chrome and a virtual screen are installed on the VM. Chrome runs only during an onboarding, under its own system user, with its profile in memory. It is deleted after each run.
2. The person who starts the onboarding sees that browser inside the dashboard page and signs in with their own SSO and MFA. No password, MFA code or cookie is stored.
3. The VM writes the new Surface account ID and the stage to that one onboarding in Salesforce, with the signed-in person's own session. Today the VM only reads Salesforce.

What stays the same: internal VM only, reached over the VPN, no new inbound port, and one approved onboarding per run.

Please note: the dashboard sign-in is a local username and password without MFA, and its certificate is self-signed. That matters more once a BackOffice window is shown in the page.

My questions:
1. Do you approve a signed-in BackOffice browser on this VM? If not, do you want a separate server?
2. Do you require OneLogin with MFA on the dashboard first, and a company certificate?
3. Is outbound HTTPS to app.pentera.io, our OneLogin sign-in host, Salesforce and dl.google.com (Chrome updates) approved from this VM? The VM can already reach all of these except OneLogin, which I have not tested.
4. Do you need patching, monitoring or logging on the VM beyond what it has today?

I'm happy to show you a run on my laptop first.

Thanks,
Milton

## Facts behind it (read-only check on the VM, 2026-12-30)

- Ubuntu 26.04.1, 2 CPU, 15 GB memory (14 GB available), 101 GB free disk.
- Reachable: app.pentera.io 200, Salesforce 302, dl.google.com 302, cdn.playwright.dev 400 (answers). The OneLogin host is not known yet:
  BackOffice redirects inside the page, so the check could not read it. Read it from the address bar at the next sign-in (host name only).
- Not installed: Chrome, Xvfb, x11vnc, websockify, Xtigervnc. Ubuntu offers all but Chrome as packages.
- Proven on the PC: CO-0895 (Case 3) and CO-0906 (CE only) ended `readback_verified`. Surface-only New has not had a real run yet (CO-0920).

## Build order (code only, locked until the answer above and the owner's go)

1. A runtime of its own for the VM run. The runner refuses anything but the Windows desktop in three places today, and that stays the default.
2. Chrome on Linux: find it, start and stop it with its own process group, profile in memory.
3. The start ticket's folder protection on Linux (today it is Windows only and fails closed).
4. The window inside the page: only for the person who started the run, closed after the sign-in or after 15 minutes.
5. Approvals and create records move to the VM once; the PC can then no longer start a create.
6. A read-only rehearsal on the VM, then one real onboarding, each with its own go.
