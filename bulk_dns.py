#!/usr/bin/env python3
"""
bulk_dns.py — Bulk create DNS policies (overrides, redirects, rejects, skips)
               from a CSV file, per-site.

Author: Mike Dechow (@m1k3d)
Repo:   github.com/m1k3d/ztb-site-automation
License: MIT
Version: 1.3.0

Usage:
    python3 bulk_dns.py --dry-run
    python3 bulk_dns.py
    python3 bulk_dns.py --append          # add to bottom instead of top
    python3 bulk_dns.py --debug
    python3 bulk_dns.py --csv other_policies.csv

CSV columns:
    post            - 1 = deploy this row, 0/blank = skip
    site_id         - UUID of the site  (use one OR site_name, not both)
    site_name       - Display name of the site (resolved to site_id automatically)
    name            - Policy rule name (required)
    source          - Source group display name, e.g. "All IPv4 Networks", "Guest Networks"
    destination     - Existing group display name OR a raw domain like "reddit.com"
                      If it matches a known group → use that group ID
                      If not → create a custom domain group on the fly, then use its ID
                      Supports comma-separated FQDNs for multiple domains, e.g. "reddit.com,imgur.com"
    action          - override | redirect | reject | skip
    override_ip     - Required when action=override. IP to respond with.
    dns_gateway     - Required when action=redirect. Gateway group display name.
    error_code      - Optional when action=reject. Default: 5
    cache_level     - Optional when action=redirect. Default: low
    description     - Optional policy description

Actions:
    override  → action_params: { "override_ip": "<ip>" }
    redirect  → action_params: { "dns_gateway_group_id": <id>, "cache_level": "<level>" }
    reject    → action_params: { "error_code": <int> }
    skip      → action_params: {}

Sequence ordering:
    Default   → new policies inserted at the TOP (sequence_number starts at 1)
    --append  → new policies added to the BOTTOM (sequence_number starts after existing)

Environment (.env):
    ZTB_API_BASE=https://<tenant>-api.goairgap.com
    BEARER=<auto-populated by ztb_login.py>
"""

import os
import sys
import csv
import json
import pathlib
import argparse
import subprocess
from typing import Any, Dict, List, Optional, Tuple

import requests

# ── .env loader ───────────────────────────────────────────────────────────────

def load_env_file(path: str = ".env"):
    p = pathlib.Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if "#" in line:
            line = line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            os.environ[k] = v

load_env_file(".env")

# ── globals ───────────────────────────────────────────────────────────────────

DEBUG = False
ROOT = pathlib.Path(__file__).resolve().parent
LOGIN_SCRIPT = ROOT / "ztb_login.py"

# ── auth helpers ──────────────────────────────────────────────────────────────

def _normalize_base(raw: str) -> str:
    base = (raw or "").strip().rstrip("/")
    for suffix in ("/api/v3", "/api/v2"):
        if base.endswith(suffix):
            base = base.rsplit("/api/", 1)[0]
    return base


def _ensure_bearer():
    if (os.environ.get("BEARER") or "").strip():
        return
    if not LOGIN_SCRIPT.exists():
        print("ERROR: BEARER not set and ztb_login.py not found.", file=sys.stderr)
        sys.exit(1)
    print("🔐 BEARER missing — invoking ztb_login.py…")
    try:
        subprocess.run([sys.executable, str(LOGIN_SCRIPT)], check=True)
    except subprocess.CalledProcessError as e:
        print(f"ERROR: ztb_login.py exited {e.returncode}", file=sys.stderr)
        sys.exit(1)
    load_env_file(".env")


def _refresh_bearer(session: requests.Session) -> bool:
    if not LOGIN_SCRIPT.exists():
        print("ERROR: ztb_login.py not found — cannot refresh.", file=sys.stderr)
        return False
    print("🔄 401 — refreshing token via ztb_login.py…")
    try:
        subprocess.run([sys.executable, str(LOGIN_SCRIPT)], check=True)
    except subprocess.CalledProcessError:
        return False
    load_env_file(".env")
    new = (os.environ.get("BEARER") or "").strip()
    if not new:
        return False
    session.headers["Authorization"] = f"Bearer {new}"
    return True


def _build_session() -> Tuple[requests.Session, str, str, str, str]:
    raw = os.environ.get("ZTB_API_BASE") or os.environ.get("ZIA_API_BASE") or ""
    base_root = _normalize_base(raw)
    if not base_root:
        print("ERROR: ZTB_API_BASE missing in .env", file=sys.stderr)
        sys.exit(1)
    _ensure_bearer()
    bearer = (os.environ.get("BEARER") or "").strip()
    if not bearer:
        print("ERROR: BEARER still empty after login.", file=sys.stderr)
        sys.exit(1)
    api_v2 = f"{base_root}/api/v2"
    api_v3 = f"{base_root}/api/v3"
    origin = base_root.replace("-api.", ".")
    referer = origin + "/"
    s = requests.Session()
    s.headers.update({
        "Authorization": f"Bearer {bearer}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "bulk_dns.py",
    })
    return s, api_v2, api_v3, origin, referer


session, API_V2, API_V3, ORIGIN, REFERER = _build_session()

# ── request helpers ───────────────────────────────────────────────────────────

def _dbg(method: str, url: str, status: int):
    if DEBUG:
        print(f"  * {method} {url} → {status}")


def _request(method: str, url: str, **kwargs) -> requests.Response:
    r = session.request(method, url, timeout=60, **kwargs)
    if r.status_code == 401:
        if _refresh_bearer(session):
            r = session.request(method, url, timeout=60, **kwargs)
    _dbg(method, url, r.status_code)
    return r


def _hdrs() -> Dict[str, str]:
    return {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": ORIGIN,
        "Referer": REFERER,
        "X-Requested-With": "XMLHttpRequest",
    }


def _get(url: str, params: Optional[Dict] = None) -> Any:
    r = _request("GET", url, params=params, headers=_hdrs())
    if r.status_code != 200:
        raise RuntimeError(f"GET {url} → {r.status_code}: {r.text[:300]}")
    return r.json()


def _post(url: str, payload: Any) -> requests.Response:
    return _request("POST", url, headers=_hdrs(), data=json.dumps(payload))

# ── CSV helper ────────────────────────────────────────────────────────────────

def read_csv(path: pathlib.Path) -> List[Dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))

# ── group resolver ────────────────────────────────────────────────────────────

class GroupResolver:
    """
    Loads all groups globally once per run.
    API returns {"result": [...], "count": N}.
    """

    def __init__(self):
        self._loaded = False
        self._by_name: Dict[str, int] = {}  # display_name_lower → group_id

    def _load(self):
        if self._loaded:
            return
        url = f"{API_V2}/groups"
        params = {
            "sort": "display_name",
            "group_type": "all",
            "refresh_token": "enabled",
        }
        data = _get(url, params=params)

        if isinstance(data, list):
            groups = data
        elif isinstance(data, dict):
            groups = data.get("result") or data.get("groups") or data.get("rows") or []
        else:
            groups = []

        for g in groups:
            gid = g.get("group_id") or g.get("id")
            name = (g.get("display_name") or g.get("name") or "").strip()
            if gid and name:
                self._by_name[name.lower()] = int(gid)

        self._loaded = True

        if DEBUG:
            print(f"  Loaded {len(self._by_name)} groups")
            print(f"  Sample: {list(self._by_name.keys())[:8]}")

    def resolve(self, name: str) -> Optional[int]:
        self._load()
        return self._by_name.get(name.strip().lower())

    def is_known(self, name: str) -> bool:
        self._load()
        return name.strip().lower() in self._by_name

    def available(self) -> List[str]:
        self._load()
        return sorted(self._by_name.keys())


GROUPS = GroupResolver()

# ── custom domain group creator ───────────────────────────────────────────────

def create_custom_domain_group(policy_name: str, fqdns: List[str]) -> Optional[int]:
    """
    POSTs a hidden domain group to /api/v2/groups and returns its group_id.
    Mirrors exactly what the UI does before calling group-policies/bulk.
    """
    group_name = f"{policy_name}-custom-internal-destination-group"
    payload = {
        "name": group_name,
        "type": "domains",
        "autonomous": False,
        "member_attributes": {"fqdn": fqdns},
        "hidden": True,
    }
    url = f"{API_V2}/groups?refresh_token=enabled"

    if DEBUG:
        print(f"  Creating custom domain group '{group_name}' fqdns={fqdns}")

    r = _post(url, payload)
    if r.status_code not in (200, 201, 202):
        print(f"    ❌ Failed to create custom domain group for '{policy_name}': "
              f"{r.status_code} {r.text[:200]}")
        return None

    data = r.json()
    if isinstance(data, dict):
        gid = (data.get("group_id")
               or data.get("id")
               or (data.get("result") or {}).get("group_id"))
    else:
        gid = None

    if gid:
        if DEBUG:
            print(f"  Custom domain group created → group_id={gid}")
        return int(gid)

    print(f"    ❌ Could not parse group_id from response: {r.text[:200]}")
    return None

# ── site resolver ─────────────────────────────────────────────────────────────

class SiteResolver:
    """Resolves a site display name to its UUID."""

    def __init__(self):
        self._cache: Dict[str, str] = {}

    def resolve(self, site_name: str) -> Optional[str]:
        key = site_name.strip().lower()
        if key in self._cache:
            return self._cache[key]
        url = f"{API_V2}/cluster/clusterByName/get"
        params = {
            "site_name": site_name.strip(),
            "cluster_name": f"{site_name.strip()}-cluster",
            "refresh_token": "enabled",
        }
        try:
            data = _get(url, params=params)
        except RuntimeError as e:
            if DEBUG:
                print(f"  cluster lookup failed for '{site_name}': {e}")
            return None
        site_id = (
            data.get("site_id")
            or data.get("siteId")
            or (data.get("cluster") or {}).get("site_id")
            or (data.get("result") or {}).get("site_id")
        )
        if site_id:
            self._cache[key] = str(site_id)
            if DEBUG:
                print(f"  Resolved site_name='{site_name}' → site_id={site_id}")
        return str(site_id) if site_id else None


SITES = SiteResolver()

# ── existing policy fetcher ───────────────────────────────────────────────────

def get_existing_policies(site_id: str) -> List[Dict[str, Any]]:
    """Returns current DNS policies for a site (used for sequence numbering)."""
    url = f"{API_V2}/group-policies"
    params = {"site_id": site_id, "type": "dns", "refresh_token": "enabled"}
    try:
        data = _get(url, params=params)
    except RuntimeError as e:
        if DEBUG:
            print(f"  Could not fetch existing policies: {e}")
        return []
    if isinstance(data, dict):
        result = data.get("result") or []
    else:
        result = data or []
    return result if isinstance(result, list) else []

# ── action params builder ─────────────────────────────────────────────────────

def build_action_params(row: Dict[str, str]) -> Tuple[str, Dict[str, Any]]:
    """Returns (action, action_params) from a CSV row. Raises ValueError on bad input."""
    action = row.get("action", "").strip().lower()
    if action not in ("override", "redirect", "reject", "skip"):
        raise ValueError(f"Unknown action '{action}'. Must be: override, redirect, reject, skip.")

    params: Dict[str, Any] = {}

    if action == "override":
        ip = row.get("override_ip", "").strip()
        if not ip:
            raise ValueError("action=override requires 'override_ip' column.")
        params["override_ip"] = ip

    elif action == "redirect":
        gw_name = row.get("dns_gateway", "").strip()
        if not gw_name:
            raise ValueError("action=redirect requires 'dns_gateway' column.")
        params["_dns_gateway_name"] = gw_name  # resolved to ID below
        params["cache_level"] = row.get("cache_level", "low").strip().lower() or "low"

    elif action == "reject":
        code = row.get("error_code", "5").strip() or "5"
        try:
            params["error_code"] = int(code)
        except ValueError:
            raise ValueError(f"error_code must be an integer, got '{code}'.")

    # skip → empty params

    return action, params

# ── row processor ─────────────────────────────────────────────────────────────

def process_row(
    row: Dict[str, str],
    seq: int,
    site_id: str,
    dry_run: bool,
) -> Optional[Dict[str, Any]]:
    """
    Validates a CSV row, resolves/creates group IDs, returns a ready-to-POST payload.

    Destination logic:
      - Matches a known group name  → use its group_id directly
      - Unknown value               → pre-create a hidden domain group,
                                      use the returned group_id
    """

    name = row.get("name", "").strip()
    if not name:
        print("    ⚠️  SKIP: missing 'name' in row")
        return None

    # ── Source (must be a known group) ───────────────────────────────────────
    src_name = row.get("source", "").strip()
    if not src_name:
        print(f"    ⚠️  SKIP [{name}]: missing 'source'")
        return None
    src_id = GROUPS.resolve(src_name)
    if src_id is None:
        print(f"    ⚠️  SKIP [{name}]: source '{src_name}' not found as a known group.")
        if not DEBUG:
            print(f"           Tip: run with --debug to see all available group names.")
        return None

    # ── Destination (known group OR custom domain) ────────────────────────────
    dst_name = row.get("destination", "").strip()
    if not dst_name:
        print(f"    ⚠️  SKIP [{name}]: missing 'destination'")
        return None

    dst_id = GROUPS.resolve(dst_name)
    custom_domain_dto = None

    if dst_id is not None:
        # Matched an existing group — use it directly
        if DEBUG:
            print(f"  [{name}] destination '{dst_name}' → existing group_id {dst_id}")
    else:
        # Not a known group — treat value as one or more FQDNs
        fqdns = [d.strip() for d in dst_name.split(",") if d.strip()]
        if dry_run:
            print(f"    [DRY-RUN] Would create custom domain group for fqdns={fqdns}")
            dst_id = 0  # placeholder for dry-run display only
        else:
            dst_id = create_custom_domain_group(name, fqdns)
            if dst_id is None:
                return None  # error already printed

        custom_domain_dto = {
            "name": f"{name}-custom-internal-destination-group",
            "type": "domains",
            "autonomous": False,
            "member_attributes": {"fqdn": fqdns},
            "hidden": True,
        }

    # ── Action params ─────────────────────────────────────────────────────────
    try:
        action, action_params = build_action_params(row)
    except ValueError as e:
        print(f"    ⚠️  SKIP [{name}]: {e}")
        return None

    # Resolve redirect gateway group
    if action == "redirect" and "_dns_gateway_name" in action_params:
        gw_name = action_params.pop("_dns_gateway_name")
        gw_id = GROUPS.resolve(gw_name)
        if gw_id is None:
            print(f"    ⚠️  SKIP [{name}]: dns_gateway '{gw_name}' not found.")
            return None
        action_params["dns_gateway_group_id"] = gw_id

    # ── Build final payload ───────────────────────────────────────────────────
    payload: Dict[str, Any] = {
        "sequence_number": seq,
        "name": name,
        "src_group_id_set": [src_id],
        "dst_group_id_set": [dst_id],
        "action": action,
        "site_id": site_id,
        "type": "dns",
        "policy_description": row.get("description", "").strip(),
        "action_params": action_params,
        "policy_id": None,
    }

    if custom_domain_dto is not None:
        payload["dstGroupRequestDtos"] = custom_domain_dto

    return payload

# ── policy creator ────────────────────────────────────────────────────────────

def create_policies(
    site_id: str,
    policies: List[Dict[str, Any]],
    dry_run: bool = False,
) -> Tuple[int, int]:
    """POSTs policies one at a time to /api/v2/group-policies/bulk. Returns (ok, fail)."""
    if not policies:
        return 0, 0

    url = f"{API_V2}/group-policies/bulk?refresh_token=enabled"
    ok = fail = 0

    for p in policies:
        if dry_run:
            custom = p.get("dstGroupRequestDtos")
            dst_info = (f"custom_domain={custom['member_attributes']['fqdn']}"
                        if custom else f"dst_id={p['dst_group_id_set']}")
            print(f"    [DRY-RUN] {p['name']} | seq={p['sequence_number']} | "
                  f"action={p['action']} | src_id={p['src_group_id_set']} | "
                  f"{dst_info} | params={p['action_params']}")
            ok += 1
            continue

        r = _post(url, [p])
        if r.status_code in (200, 201, 202):
            ok += 1
            custom = p.get("dstGroupRequestDtos")
            dst_label = (f"→ {custom['member_attributes']['fqdn']}"
                         if custom else "")
            print(f"    ✅ Created: {p['name']} {dst_label}".strip())
        else:
            fail += 1
            print(f"    ❌ Failed:  {p['name']} → {r.status_code} {r.text[:200]}")

    return ok, fail

# ── importable entry point (for bulk_create.py integration) ──────────────────

def provision_dns_policies_for_site(
    site_id: str,
    csv_path: str,
    dry_run: bool = False,
    debug: bool = False,
    append: bool = False,
) -> Tuple[int, int]:
    """
    Importable by bulk_create.py. Processes a DNS policies CSV for a given site.

    Args:
        site_id:  UUID of the target site
        csv_path: Path to a DNS policies CSV file
        dry_run:  If True, preview only — no API calls
        debug:    Verbose output
        append:   If True, add policies to the bottom; default is insert at top

    Example usage in bulk_create.py:
        import bulk_dns
        dns_csv = r.get("dns_policies_file", "").strip()
        if dns_csv and os.path.exists(dns_csv):
            bulk_dns.provision_dns_policies_for_site(
                site_id=site_id,
                csv_path=dns_csv,
                dry_run=args.dry_run,
                debug=DEBUG,
            )
    """
    global DEBUG
    DEBUG = debug

    p = pathlib.Path(csv_path)
    if not p.exists():
        print(f"  ⚠️  DNS policy CSV not found: {csv_path}")
        return 0, 0

    rows = read_csv(p)
    todo = [r for r in rows if r.get("post", "").strip() == "1"]
    if not todo:
        print(f"  ℹ️  No rows with post=1 in {csv_path}")
        return 0, 0

    if append:
        existing = get_existing_policies(site_id)
        start_seq = len(existing) + 1
    else:
        start_seq = 1  # insert at top

    payloads = []
    for i, row in enumerate(todo):
        payload = process_row(row, seq=start_seq + i, site_id=site_id, dry_run=dry_run)
        if payload:
            payloads.append(payload)

    return create_policies(site_id, payloads, dry_run=dry_run)

# ── CLI main ──────────────────────────────────────────────────────────────────

def main():
    global DEBUG

    ap = argparse.ArgumentParser(description="Bulk create DNS policies from a CSV file.")
    ap.add_argument("--csv", default="dns_policies.csv",
                    help="Path to DNS policies CSV (default: dns_policies.csv)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Preview only — no API calls made")
    ap.add_argument("--append", action="store_true",
                    help="Add new policies to the BOTTOM instead of the top")
    ap.add_argument("--debug", action="store_true",
                    help="Verbose HTTP output")
    args = ap.parse_args()
    DEBUG = args.debug

    csv_path = pathlib.Path(args.csv)
    if not csv_path.exists():
        print(f"ERROR: {csv_path} not found.", file=sys.stderr)
        sys.exit(1)

    rows = read_csv(csv_path)
    todo = [r for r in rows if r.get("post", "").strip() == "1"]
    if not todo:
        print("Nothing to do — mark rows with post=1 in your CSV.")
        return

    print(f"Processing {len(todo)} row(s) from {csv_path}…\n")

    # Group rows by site
    by_site: Dict[str, List[Dict[str, str]]] = {}
    skipped = 0

    for row in todo:
        site_id = row.get("site_id", "").strip()
        site_name = row.get("site_name", "").strip()

        if not site_id and site_name:
            site_id = SITES.resolve(site_name) or ""
            if not site_id:
                print(f"⚠️  SKIP [{row.get('name', '?')}]: "
                      f"could not resolve site_id from site_name='{site_name}'")
                skipped += 1
                continue

        if not site_id:
            print(f"⚠️  SKIP [{row.get('name', '?')}]: "
                  f"both site_id and site_name are blank.")
            skipped += 1
            continue

        by_site.setdefault(site_id, []).append(row)

    total_ok = total_fail = 0

    for site_id, site_rows in by_site.items():
        label = site_rows[0].get("site_name", "").strip() or site_id
        print(f"Site: {label} ({site_id})")
        print(f"  {len(site_rows)} polic(ies) to create")

        if args.append:
            existing = get_existing_policies(site_id)
            start_seq = len(existing) + 1
            if DEBUG:
                print(f"  Existing policies: {len(existing)}  →  appending at seq {start_seq}")
        else:
            start_seq = 1
            if DEBUG:
                print(f"  Inserting at top (seq=1)")

        payloads = []
        fail_count = 0
        for i, row in enumerate(site_rows):
            payload = process_row(row, seq=start_seq + i, site_id=site_id, dry_run=args.dry_run)
            if payload:
                payloads.append(payload)
            else:
                fail_count += 1

        ok, fail = create_policies(site_id, payloads, dry_run=args.dry_run)
        total_ok += ok
        total_fail += fail + fail_count
        print()

    print(f"Done.  ✅ {total_ok} created   ❌ {total_fail} failed   ⏭️  {skipped} skipped\n")


if __name__ == "__main__":
    main()