"""Desktop: build the signed snapshot zip for the read-only VM dashboard (docs/41, owner decisions 2026-10-08).

Reads local state files, the Dev inventory snapshot, and the two fixed dashboard reads that already exist
(``queue_source_rows`` and ``detail_row``: the same code paths, no new query, fields exactly QUEUE_FIELDS and
DETAIL_FIELDS). Writes ONE zip into a local folder; nothing is sent anywhere. The owner copies the zip to the VM.

    python tools/publish_vm_snapshot.py --key-file C:\\path\\outside\\repo\\snapshot.key --out-dir C:\\path\\out
    python tools/publish_vm_snapshot.py --dry-run          # lists what would be included; reads no Salesforce

Optional automatic publish after each run (default OFF; best effort, never changes a run result):
SURFACE_VM_SNAPSHOT_AUTOPUBLISH=1 with SURFACE_VM_SNAPSHOT_KEY_FILE and SURFACE_VM_SNAPSHOT_OUT_DIR.

Output is counts and the output path only: no file content, no key material. Exit 0 = published (or dry run),
2 = refused (short code printed), 3 = a required read was unavailable, 64 = usage.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from integration.onboarding import viewer_view, vm_snapshot  # noqa: E402
from integration.onboarding.state_paths import state_file  # noqa: E402

KEY_FILE_ENV = "SURFACE_VM_SNAPSHOT_KEY_FILE"
OUT_DIR_ENV = "SURFACE_VM_SNAPSHOT_OUT_DIR"
AUTOPUBLISH_ENV = "SURFACE_VM_SNAPSHOT_AUTOPUBLISH"
AUTOPUBLISH_NAME = "surface-vm-snapshot-latest.zip"
PRODUCER_DEFAULT = "desktop"
_INVENTORY_FILE = re.compile(r"(?:(?:leonardo-dev|backoffice-prod|redash-prod-clone)-)?inventory-\d{8}T\d{6}Z\.json")


class PublishRefused(Exception):
    def __init__(self, code: str, exit_code: int = 2) -> None:
        super().__init__(code)
        self.code = code
        self.exit_code = exit_code


def collect_state_files(only: list[str] | None = None) -> dict[str, bytes]:
    """The allow-listed local state files that exist. A name that is not on the allow-list is refused, never skipped."""
    names = sorted(vm_snapshot.STATE_FILE_NAMES if not only else only)
    found: dict[str, bytes] = {}
    for name in names:
        if name not in vm_snapshot.STATE_FILE_NAMES:
            raise PublishRefused("name_not_allowed")
        path = state_file(ROOT / "integration" / name)
        if path.is_symlink():
            raise PublishRefused("state_file_is_a_link")
        if not path.is_file():
            continue
        data = path.read_bytes()
        if len(data) > vm_snapshot.MAX_FILE_BYTES:
            raise PublishRefused("file_too_large")
        found[name] = data
    return found


def _inventory_pair(root: Path, env_name: str, prefix: str, latest_key: str, snapshot_key: str) -> dict[str, bytes]:
    """One inventory snapshot as a pair (latest pointer + the snapshot it names), or nothing (never raises)."""
    from integration.onboarding import leonardo_inventory as inventory

    directory = inventory.env_dir(root, env_name)
    try:
        latest_bytes = (directory / inventory.LATEST_FILE).read_bytes()
        name = json.loads(latest_bytes.decode("utf-8"))["file"]
        if type(name) is not str or not _INVENTORY_FILE.fullmatch(name) or not name.startswith(prefix):
            return {}
        snapshot_bytes = (directory / name).read_bytes()
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if len(snapshot_bytes) > vm_snapshot.MAX_FILE_BYTES or len(latest_bytes) > vm_snapshot.MAX_FILE_BYTES:
        return {}
    return {latest_key: latest_bytes, snapshot_key: snapshot_bytes}


def collect_inventory_files() -> dict[str, bytes]:
    """The latest Dev inventory and (owner decision 2026-10-14) the latest production clone, each as a pair.

    A missing or unusable inventory is simply not published. The clone is the collector's own sanitized snapshot
    (no emails, phones or operator ids).
    """
    from integration.onboarding import leonardo_inventory as inventory

    files = _inventory_pair(inventory.default_root(), "dev", "", vm_snapshot.INVENTORY_DEV_LATEST,
                            vm_snapshot.INVENTORY_DEV_SNAPSHOT)
    files.update(_inventory_pair(inventory.clone_root(), "prod-clone", "redash-prod-clone-",
                                 vm_snapshot.INVENTORY_CLONE_LATEST, vm_snapshot.INVENTORY_CLONE_SNAPSHOT))
    return files


def collect_dashboard_reads(extra_references: Iterable[str] = (), failed_countries: set[str] | None = None
                            ) -> tuple[dict[str, bytes], dict[str, int]]:
    """queue.json and co_details.json through the dashboard's existing fixed reads (Salesforce, read-only).

    ``extra_references`` are COs that must keep their page although they are no longer queued (the VM refresher passes
    the ones the previous snapshot carried). ``failed_countries``, when given, receives the COs whose country READ failed
    (an empty or rejected value from a successful read is not a failure: it simply leaves the key out)."""
    import tools.serve_attended_open_onboardings_dashboard as dash

    try:
        rows = dash.queue_source_rows()
    except dash.ReadUnavailable:
        raise PublishRefused("queue_unavailable", 3) from None
    queue = [{field: row.get(field) for field in dash.QUEUE_FIELDS} for row in rows]
    references = {row["Name"] for row in queue if row.get("Name")} | set(extra_references)
    try:
        references |= set(dash.dev_onboarded_refs())  # onboarded COs leave the queue but keep their page
    except Exception:  # noqa: BLE001 - local evidence only; the queued COs are still published
        pass
    details: dict[str, dict[str, Any]] = {}
    missing = 0
    for reference in sorted(references):
        try:
            row = dash.detail_row(reference)
        except dash.ReadUnavailable:
            missing += 1
            continue
        details[reference] = {field: row.get(field) for field in dash.DETAIL_FIELDS}
    inputs: dict[str, dict[str, Any]] = {}
    inputs_missing = 0
    for row in queue:  # what the production check expects per queued CO, so the VM needs no live read for it
        reference = row.get("Name")
        if not reference:
            continue
        try:
            found = dash.production_review_inputs(reference, row.get("Onboarding_Product__c"), row.get("Onboarding_Type__c"))
            inputs[reference] = dash._plain({"engine": found["engine"], "co_source": found["co_source"], "plan": found["plan"],
                                             "product": row.get("Onboarding_Product__c"),
                                             "type": row.get("Onboarding_Type__c")})
            engine = found["engine"]
        except Exception:  # noqa: BLE001 - a CO the check cannot read simply has no plan entry
            inputs_missing += 1
            # The page still shows the CE-only sheet by the queue row's route, so its country is read all the same (2026-12-09,
            # CO-0883: a ce_subscription_ambiguous plan read left the VM page on "Country unavailable" although Salesforce had it).
            engine = dash.route_for(row)
            # The desktop still checks such a CO by identity (names and domains against the clone); publish exactly that so the
            # VM shows the same Clear / Other tenants only instead of "Not checked" (owner request 2026-10-27).
            read_identity = getattr(dash, "co_identity_for", None)
            try:
                identity = read_identity(reference) if read_identity is not None else None
            except Exception:  # noqa: BLE001 - no identity: the CO stays "not checked" on the VM
                identity = None
            if isinstance(identity, dict) and (identity.get("names") or identity.get("domains")):
                inputs[reference] = dash._plain({"product": row.get("Onboarding_Product__c"), "type": row.get("Onboarding_Type__c"),
                                                 "identity": {"names": list(identity.get("names") or ()),
                                                              "domains": list(identity.get("domains") or ())}})
        if engine == dash.CE_ENGINE:  # the sheet's country: one fixed read, independent of the plan; a bad or missing value is left out
            read_ok, raw_country = dash._try_sheet_country(reference)
            country = vm_snapshot.country_of(raw_country) if read_ok else None
            if country is not None:  # a CO without plan or identity gets an entry with its country only (the VM check refuses it)
                inputs.setdefault(reference, dash._plain({"product": row.get("Onboarding_Product__c"),
                                                          "type": row.get("Onboarding_Type__c")}))["country"] = country
            elif not read_ok and failed_countries is not None:
                failed_countries.add(reference)
    # Surface Tenant Region per published CO (owner go 2026-11-05): the VM applies the desktop's region rule. One batched
    # read; on failure no region is published and the VM treats the region as unknown (never Clear).
    regions_read = 0
    regions_unavailable = 0
    if inputs:
        try:
            regions = dash.co_regions(tuple(sorted(inputs)))
        except Exception:  # noqa: BLE001 - fail closed on the VM
            regions = {}
            regions_unavailable = len(inputs)
        for reference, region in regions.items():
            if reference in inputs and isinstance(region, str) and len(region) <= 16:
                inputs[reference]["region"] = region
                regions_read += 1
    files = {
        vm_snapshot.QUEUE_FILE: json.dumps({"rows": queue}, sort_keys=True).encode("utf-8"),
        vm_snapshot.CO_DETAILS_FILE: json.dumps({"details": details}, sort_keys=True).encode("utf-8"),
        vm_snapshot.PRODUCTION_INPUTS_FILE: json.dumps({"inputs": inputs}, sort_keys=True).encode("utf-8"),
    }
    return files, {"queue_rows": len(queue), "co_details": len(details), "co_details_unavailable": missing,
                   "production_inputs": len(inputs), "production_inputs_unavailable": inputs_missing,
                   "co_regions": regions_read, "co_regions_unavailable": regions_unavailable}


def collect_viewer_reads(references: Iterable[str], queue_read_at: datetime) -> tuple[dict[str, Any], dict[str, int]]:
    """What the viewer pages need beside the queue (docs/72): the COs completed in the last 90 days and the record IDs of the
    queued COs, two fixed read-only Salesforce queries. Each fails on its own: None means "keep the last good value"
    (``viewer_view.merge_data``). Called by the VM refresher only, never by the desktop publisher."""
    import tools.serve_attended_open_onboardings_dashboard as dash

    fresh: dict[str, Any] = {"queue_read_at": viewer_view.stamp(queue_read_at), "read_at": None, "rows": None, "record_ids": None}
    try:
        fresh["rows"] = dash.completed_onboardings()
        fresh["read_at"] = viewer_view.stamp(queue_read_at)
    except Exception:  # noqa: BLE001 - the queue refresh never depends on this list
        pass
    try:
        fresh["record_ids"] = dash.salesforce_record_ids(tuple(sorted(references)))
    except Exception:  # noqa: BLE001 - no ID: the page has no Salesforce link for that CO
        pass
    return fresh, {"completed_onboardings": len(fresh["rows"] or ()), "completed_unavailable": int(fresh["rows"] is None),
                   "record_ids": len(fresh["record_ids"] or ()), "record_ids_unavailable": int(fresh["record_ids"] is None)}


def output_path(out_dir: Path, autopublish: bool, now: datetime) -> Path:
    name = AUTOPUBLISH_NAME if autopublish else "surface-vm-snapshot-" + now.strftime("%Y%m%dT%H%M%SZ") + ".zip"
    return out_dir / name


def publish(key_file: str | os.PathLike[str], out_dir: Path, *, producer: str = PRODUCER_DEFAULT,
            only: list[str] | None = None, autopublish: bool = False) -> tuple[Path, dict[str, int]]:
    try:
        key = vm_snapshot.load_key(key_file)
        files = collect_state_files(only)
        counts = {"state_files": len(files)}
        if only is None:
            files.update(collect_inventory_files())
            counts["inventory_files"] = sum(1 for name in files if name.startswith("inventory_"))
            reads, read_counts = collect_dashboard_reads()
            files.update(reads)
            counts.update(read_counts)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        target = vm_snapshot.write_bundle(output_path(out_dir, autopublish, now), files, key, producer, now)
    except vm_snapshot.SnapshotError as error:
        raise PublishRefused(error.code) from None
    counts["files_in_bundle"] = len(files)
    return target, counts


def autopublish_after_run() -> None:
    """Best-effort publish for the optional hook; every failure is swallowed (never changes a run result)."""
    if os.environ.get(AUTOPUBLISH_ENV) != "1":
        return
    try:
        key_file, out_dir = os.environ.get(KEY_FILE_ENV, "").strip(), os.environ.get(OUT_DIR_ENV, "").strip()
        if key_file and out_dir:
            publish(key_file, Path(out_dir), autopublish=True)
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the signed VM snapshot zip (local files only; nothing is sent).")
    parser.add_argument("--key-file", default=os.environ.get(KEY_FILE_ENV, ""), help="HMAC key file (outside the repository).")
    parser.add_argument("--out-dir", default=os.environ.get(OUT_DIR_ENV, ""), help="Local folder for the zip.")
    parser.add_argument("--producer", default=PRODUCER_DEFAULT, help="Short label stored in the manifest.")
    parser.add_argument("--only", nargs="+", metavar="NAME",
                        help="Publish only these state files (each must be on the allow-list); no queue or detail reads.")
    parser.add_argument("--dry-run", action="store_true", help="List what would be included; read no Salesforce, write nothing.")
    parser.add_argument("--autopublish", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.dry_run:
        try:
            state = collect_state_files(args.only)
        except PublishRefused as refusal:
            print("refused:" + refusal.code)
            return refusal.exit_code
        for name, data in sorted(state.items()):
            print(f"include {name} {len(data)} bytes")
        if args.only is None:
            for name, data in sorted(collect_inventory_files().items()):
                print(f"include {name} {len(data)} bytes")
            print(f"include {vm_snapshot.QUEUE_FILE} (live read of the open queue, not performed in a dry run)")
            print(f"include {vm_snapshot.CO_DETAILS_FILE} (live read of the queued and onboarded COs, not performed)")
            print(f"include {vm_snapshot.PRODUCTION_INPUTS_FILE} (what the production check expects per queued CO, not performed)")
        print("dry run: nothing written")
        return 0
    if not args.key_file or not args.out_dir:
        print("usage: --key-file and --out-dir are required (or the SURFACE_VM_SNAPSHOT_* variables)")
        return 64
    try:
        target, counts = publish(args.key_file, Path(args.out_dir), producer=args.producer, only=args.only,
                                 autopublish=args.autopublish)
    except PublishRefused as refusal:
        print("refused:" + refusal.code)
        return refusal.exit_code
    print(" ".join(f"{key}={value}" for key, value in sorted(counts.items())))
    print("written " + str(target))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
