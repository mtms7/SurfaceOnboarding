# IT issue draft: move the onboarding VM to VLAN 35 (2026-12-09)

Prepared for the owner to submit in the IT help desk (PenteraHelpDesk, same place as tickets 16160 and 16350). The assistant sends nothing.
No password, key, token or customer data is in it. Our idea; Erez Yehezkel (DevOps) agreed on 2026-11-24 to try it: "try to open issue for IT ... before open a new link".

---

**Subject:** Move VM workato-opa-01 (172.26.37.20) from VLAN 226 to VLAN 35 for Redash access (follow-up to 16160 / 16350)

Hi team,

Follow-up to tickets 16160 and 16350.

**Background**
The Surface onboarding automation runs on the VM `workato-opa-01` (172.26.37.20, VLAN 226). Once an hour it reads the Surface production tenant
clone from Redash (`redash.pentera.io`, read-only). The VM still can't reach Redash: HTTPS to `redash.pentera.io` times out from the VM, even
though the FortiGate rule `VLANs35&226_to_AWS (143)` is in place (16350). The remaining block seems to be on the AWS side, and DevOps (Erez
Yehezkel) would rather not open a new path into that account. I asked Erez whether moving the VM to VLAN 35, which I understand already
reaches the AWS side, would avoid that; he agreed to try it and asked me to open this issue with you first.

Today the hourly read runs from my laptop, so it stops whenever I'm off the VPN or away. Moving the VM fixes that.

**Test I already did (2026-12-09)**
I added a temporary second network adapter on VLAN 35 to the VM (the working adapter stayed on VLAN 226) and requested an address by DHCP.
VLAN 35 gave no DHCP address within about 40 seconds, so I could not test Redash from VLAN 35. I removed the adapter afterwards; the VM is
back to one adapter on VLAN 226. From VLAN 226, `redash.pentera.io` (now 10.10.16.23 / 10.10.25.20) still times out on 443.

**Request**
1. Confirm that a host on VLAN 35 can reach `redash.pentera.io` on 443 today, and that this VM is allowed on VLAN 35. If it helps, give me a
   temporary static IP, mask and gateway on VLAN 35 and I'll repeat the test myself (second adapter only, removed afterwards).
2. If the test works, move VM `workato-opa-01` (vCenter `vcenterrdp.pentera.rnd`, VM "CSEIL | Surface Workato", today on port group "VLAN 226") to VLAN 35.
   I have access to this VM in vCenter and can switch the network adapter myself in an agreed window, if you prefer.
3. Give me the new IP address, mask, gateway and DNS before the change, and agree a time with me, so I can update
   the VM's own settings (web page and SSH access are tied to the IP).
4. After the move, confirm the VM can open HTTPS (443) to `redash.pentera.io`.

**What must keep working after the move**
- SSH (22) to the VM from the VPN (my laptop).
- HTTPS on port 8443 to the VM from the VPN (internal page used by me and one colleague).
- Outbound HTTPS (443) to Salesforce (`*.my.salesforce.com`, `login.salesforce.com`), which works today.

**Not needed:** no inbound access from the internet, no new firewall rule into the AWS management account, no change to Redash.

**What the VM does with Redash:** read-only. It reads one saved query once an hour with its own read-only key. It never creates, edits or
deletes anything in Redash.

If VLAN 35 is not possible for this VM, please tell me why, and I'll go back to DevOps for another option.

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
