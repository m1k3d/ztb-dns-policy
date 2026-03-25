# 🧠 ZTB DNS Policy Automation

Bulk create DNS policies for Zscaler Zero Trust Branch (ZTB) sites — API-driven, CSV-based, and fully automated.

**Author:** Mike Dechow ([@m1k3d](https://github.com/m1k3d))
**License:** MIT
**Version:** 1.3.0

---

## 🚀 Overview

This script automates the creation of DNS policies across ZTB sites using a simple CSV workflow. It mirrors the exact API calls made by the ZTB UI, supporting all four policy actions — override, redirect, reject, and skip — including custom domain group creation on the fly.

---

## ✨ Key Capabilities

- Bulk create DNS policies from a single CSV file
- Supports all four actions: **Override**, **Redirect**, **Reject**, **Skip**
- **Smart destination resolution** — if the destination matches an existing group (e.g. `All Domains`, `All ZPA App Segments`) it uses that group directly; if not, it automatically creates a custom domain group for raw FQDNs like `reddit.com`
- Supports **comma-separated FQDNs** for multi-domain rules, e.g. `reddit.com,imgur.com`
- **Target by site UUID or site name** — resolves site names to IDs automatically
- New policies inserted at the **top** by default; use `--append` to add to the bottom
- **Dry-run mode** for safe validation before any changes are made
- Auto-authentication via `ztb_login.py` — no manual token management required
- Automatic **401 token refresh** and retry mid-run

---

## 📁 Directory Layout
```
ztb-dns-automation/
├── bulk_dns.py        — Main script
├── ztb_login.py       — Authenticates and writes BEARER token to .env automatically
├── dns_policies.csv   — CSV input file defining policies to create
├── requirements.txt   — Python dependencies
├── .env.example       — Environment variable template (copy to .env and fill in)
└── .env               — Your local config (never commit this)
```

---

## ⚙️ Setup

### 1️⃣ Clone the repo and install dependencies
```bash
git clone https://github.com/m1k3d/ztb-dns-automation
cd ztb-dns-automation
pip install -r requirements.txt
```

### 2️⃣ Configure your environment

Copy the example file and fill in your values:
```bash
cp .env.example .env
```
```ini
ZTB_API_BASE="https://<tenant>-api.goairgap.com"
API_KEY="<your api key from the ZTB UI>"
BEARER=""  # Auto-populated on first run — do not edit manually
```

> 💡 Your API key can be created in the ZTB UI under **Settings → API Key**.

### 3️⃣ Prepare your CSV

Edit `dns_policies.csv` with the policies you want to create. See the [CSV Reference](#-csv-reference) section below.

---

## 🏁 Usage
```bash
# Dry run — preview what would be created, no changes made
python3 bulk_dns.py --dry-run

# Live run — create policies
python3 bulk_dns.py

# Add policies to the bottom instead of the top
python3 bulk_dns.py --append

# Use a different CSV file
python3 bulk_dns.py --csv my_overrides.csv

# Verbose output for debugging
python3 bulk_dns.py --debug
```

---

## 📋 CSV Reference

| Column | Required | Description |
|---|---|---|
| `post` | ✅ | `1` = deploy this row, `0` or blank = skip |
| `site_id` | ✅ * | UUID of the target site |
| `site_name` | ✅ * | Display name of the site (resolved to UUID automatically) |
| `name` | ✅ | Policy rule name |
| `source` | ✅ | Source group display name, e.g. `All IPv4 Networks`, `Guest Networks` |
| `destination` | ✅ | Existing group display name **or** a raw domain like `reddit.com`. Supports comma-separated FQDNs. |
| `action` | ✅ | `override` \| `redirect` \| `reject` \| `skip` |
| `override_ip` | ⚠️ | Required when `action=override`. IP address to respond with. |
| `dns_gateway` | ⚠️ | Required when `action=redirect`. Gateway group display name. |
| `error_code` | — | Used with `action=reject`. Default: `5` (Query Refused) |
| `cache_level` | — | Used with `action=redirect`. Default: `low` |
| `description` | — | Optional policy description |

> \* Provide either `site_id` **or** `site_name` — not both. If `site_name` is provided the UUID is resolved automatically.

### Example CSV
```csv
post,site_id,site_name,name,source,destination,action,override_ip,dns_gateway,error_code,cache_level,description
1,30bd3b2b-8dcd-4031-bc90-6fa67c486f16,,Override-internal,All IPv4 Networks,corp.internal,override,10.0.0.53,,,,Override internal domain DNS
1,,Utrecht-NL-BR,Override-reddit,All IPv4 Networks,reddit.com,override,10.0.0.1,,,,Block reddit via DNS override
1,,Utrecht-NL-BR,Reject-ZPA-guest,Guest Networks,All ZPA App Segments,reject,,,5,,Block ZPA for guest network
0,,Utrecht-NL-BR,Redirect-all,All IPv4 Networks,All Domains,redirect,,WAN DNS Servers,,high,Disabled example
```

---

## 🔁 How Authentication Works

1. On first run, if no valid `BEARER` token exists in `.env`, the script automatically calls `ztb_login.py`
2. `ztb_login.py` uses your `API_KEY` to fetch a fresh delegate token and writes it to `.env`
3. The token is reloaded automatically — no manual steps needed
4. If a `401 Unauthorized` is returned mid-run, the token is refreshed once and the request is retried

---

## 🔄 Actions Reference

| Action | Required Field | What it does |
|---|---|---|
| `override` | `override_ip` | Responds to DNS queries with the specified IP |
| `redirect` | `dns_gateway` | Forwards DNS queries to the specified gateway group |
| `reject` | `error_code` (opt) | Drops the DNS query with an error code (default: 5 - Query Refused) |
| `skip` | — | Skips policy processing for matching traffic |

---

## 🔗 Integration with ztb-site-automation

This script is designed to work standalone **or** be imported directly into [ztb-site-automation](https://github.com/m1k3d/ztb-site-automation) as a post-provisioning step after site creation.

Add a `dns_policies_file` column to `sites.csv` pointing to a per-site DNS policy CSV, then add the following to the post-provisioning block in `bulk_create.py`:
```python
import bulk_dns

dns_csv = r.get("dns_policies_file", "").strip()
if dns_csv and os.path.exists(dns_csv):
    bulk_dns.provision_dns_policies_for_site(
        site_id=site_id,
        csv_path=dns_csv,
        dry_run=args.dry_run,
        debug=DEBUG,
    )
```

---

## 💡 Best Practices

- ✅ Always run `--dry-run` before a live deployment
- ✅ Use `site_name` for readability in your CSV — UUID is resolved automatically
- ✅ Keep `.env` out of version control — it is listed in `.gitignore`
- ✅ Use `post=0` to disable rows without deleting them from the CSV
- ✅ For custom domains, type the FQDN directly — no need to pre-create groups in the UI

---

## 🧰 Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| `source '...' not found` | Group name typo or doesn't exist | Run `--debug` to see all available group names |
| `could not resolve site_id` | Site name typo or site doesn't exist yet | Check site name in the ZTB UI |
| `401 Unauthorized` on start | Expired or missing API key | Check `API_KEY` in `.env` |
| `500 Invalid Destination Group ID` | Old version of script | Update to latest version |
| Policies created at wrong position | Using `--append` unintentionally | Remove `--append` to insert at top (default) |

---

## 🧭 License

MIT — free to use, modify, and extend for your own organization.