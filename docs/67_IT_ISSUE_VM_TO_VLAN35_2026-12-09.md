# IT issue draft: move the onboarding VM to VLAN 35 (2026-12-09)

**Submitted by the owner on 2026-12-09 as IT ticket 16729** (pentera-internal-helpdesk Zendesk; follow-up to 16160 and 16350). The assistant sent nothing.
No password, key, token or customer data is in it. Our idea; Erez Yehezkel (DevOps) agreed on 2026-11-24 to try it: "try to open issue for IT ... before open a new link".

---

**Where:** https://pentera-internal-helpdesk.zendesk.com/hc/en-us/requests/new (simplified version, 2026-12-09)

**Subject:** Move VM workato-opa-01 to VLAN 35 so it can reach redash.pentera.io (follow-up to 16160 / 16350)

**Description:**

Hi IT,

My VM needs to reach redash.pentera.io on HTTPS (port 443). Today it can't.

VM details:
- Name: workato-opa-01 (in vCenter vcenterrdp.pentera.rnd: "CSEIL | Surface Workato")
- Network today: VLAN 226, IP 172.26.37.20
- Ubuntu server for the Surface onboarding automation. It reads one Redash query once an hour (read-only).

What we know:
- The firewall rule VLANs35&226_to_AWS was added in tickets 16160 and 16350, but the VM still times out to redash.pentera.io.
- DevOps (Erez Yehezkel) prefers not to open a new path on the AWS side and agreed we should try VLAN 35 first, through IT.
- I tested a temporary second network adapter on VLAN 35: it got no DHCP address. I removed it; the VM is back on VLAN 226 only.

What I need from you:
1. Does VLAN 35 reach redash.pentera.io on port 443? Can this VM be on VLAN 35?
2. If yes: a static IP for the VM on VLAN 35 (IP, subnet mask, gateway, DNS).
3. A time for the change. I can switch the network adapter in vCenter myself, or you can do it.

After the change the VM still needs: SSH (22) and HTTPS on port 8443 from the VPN, and outbound HTTPS to Salesforce.

If VLAN 35 is not the right option, please tell me what is.

Thanks,
Milton Stevenson

---

## Notes for the owner (not part of the issue)

- **Before you submit:** check that the VM name `workato-opa-01` is the name IT knows (it is the name used in docs/58). If IT moves the VM without
  telling you the new IP first, the LAN page and your SSH tunnel stop working until the files below are updated.
- **If the IP changes, files to update (one release + one PC change, each with your go):**
  - VM: `nginx-surface-onboarding-lan.conf.template` and `nginx-surface-onboarding.conf.template` (`listen` and `server_name`),
    `surface-onboarding-dashboard.service.template` (`SURFACE_ONBOARDING_PUBLIC_ORIGIN`), `oauth2-proxy.cfg.template` (not in use), and the
    self-signed certificate (issued for 172.26.37.20).
  - PC: `tools/keep_vm_tunnel.ps1`, `open_vm_tunnel.ps1`, `register_vm_tunnel_task.ps1`, `register_clone_push_task.ps1`, `run_clone_push.ps1`,
    `start_attended_dashboard.ps1`; your SSH known_hosts entry; the commands in `COMMAND_TO_PASTE.md`; Elad's bookmark.
- **After the move, before the VM collects by itself:** run a read-only reach test from the VM (resolve, TCP 443, `curl -I`); then the read-only
  Redash API key for query 253 from Omer Gafni through a secure channel (never chat or email); then the VM collector unit on query 253 (steps
  18a/18b). Each needs your go.
- **Whose idea VLAN 35 is:** ours, not DevOps'. The owner's Slack message of 2026-11-24 (drafted with the assistant) asked Erez whether the VM
  could move to VLAN 35; Erez replied "I believe so - can you try to open issue for IT? let's try it before open a new link". The belief that
  VLAN 35 reaches the AWS side is NOT verified: the on-prem policy `VLANs35&226_to_AWS (143)` treats VLAN 35 and 226 the same, so the move only
  helps if the AWS side (ALB security group / return route) already allows VLAN 35's subnet. That is why request item 1 asks IT to confirm first.
- **vCenter (owner screenshot 2026-12-09):** VM "CSEIL | Surface Workato", folder RDP-RND > customer ops-Machines > Milton > LINUX > Surface,
  DNS name workato-opa-01, IP 172.26.37.20, network "VLAN 226", host 10.0.1.7. The owner can change the adapter, but should not do it before IT
  confirms: the VM's IP would not work on VLAN 35, so SSH, the tunnel, the LAN page and the PC push stop until the VM is re-addressed from the
  vCenter web console.
- **VLAN 35 test 2026-12-09 (`_step33_vm_vlan35_probe.sh`, owner ran steps 1-4):** second adapter ens224 on VLAN 35 in a private namespace;
  no DHCP offer in ~40 s; cleanup OK; adapter removed in vCenter; main network unchanged (default via 172.26.0.1 dev ens192, page 200).
  A static-IP mode for the probe is needed only if IT gives a test IP. Do not guess an IP on VLAN 35 (address conflict risk).
- **Facts behind the draft:** 16160 (Eyal Dolev, 2026-10-22) opened the FortiGate policy; 16350 (2026-11-08) "We do not manage AWS, please
  contact DevOps team". VM tests 2026-11-05 and 2026-12-07: redash.pentera.io resolves to the internal ALB, 443 times out. VLAN 35 has approved
  AWS access (owner's Slack message to Erez and Ishay, 2026-11-24, not contradicted).
