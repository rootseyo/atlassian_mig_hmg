#!/usr/bin/env python3
"""
Step 3: Generate Box Verification Page
Generates an interactive HTML dashboard to compare Data Center (Source) and Jira Cloud (Target) boxes.
Uses dedicated environment variables for Data Center and Cloud BigGantt Base URLs:
  - Source DC: JIRA_DC_STG_URL / JIRA_DC_OPS_URL (or JIRA_DC_STG_BIGGANTT_BASE_URL / JIRA_DC_OPS_BIGGANTT_BASE_URL)
  - Target Cloud: JIRA_CLOUD_SANDBOX_BIGGANTT_BASE_URL / JIRA_CLOUD_OPS_BIGGANTT_BASE_URL
"""

from __future__ import annotations

import argparse
import json
import os
import re
from html import escape
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from common_config import PROJECT_ROOT, get_cloud_config, get_dc_config, load_env_into_environ

DATA_FILE = str(PROJECT_ROOT / "migration_box.json")
OUTPUT_HTML = str(PROJECT_ROOT / "box_verification.html")
TEMPLATE_FILE = PROJECT_ROOT / "step3_verification.html"

DEFAULT_DC_STG_URL = "https://stg-jira.hmg-corp.io"
DEFAULT_DC_OPS_URL = "https://jira.hmg-corp.io"

# Jira Cloud BigGantt's current route is a hash route without a slash after
# the hash. Keep the app identifiers and query string fixed; only the box ID
# between ``#box/`` and the following slash is replaced per migrated box.
DEFAULT_CLOUD_BIGGANTT_URL = (
    "https://hmg.atlassian.net/jira/apps/"
    "bf8faa39-5ae4-4289-ad2f-cc0cfdd1245a/"
    "bb4f6f47-1446-4a8e-8312-e03f32029cf5#box/BOX-ID/g?redirect=true"
)


def detect_environments_from_data(boxes: List[dict]) -> Tuple[Optional[str], Optional[str]]:
    """Detect source and target environments from migration_box.json metadata."""
    detected_source: Optional[str] = None
    detected_target: Optional[str] = None
    for box in boxes:
        if not detected_source and box.get("source_environment"):
            detected_source = str(box.get("source_environment")).upper()
        if not detected_target and box.get("target_environment"):
            detected_target = str(box.get("target_environment")).upper()
    return detected_source, detected_target


def select_source_env(cli_val: Optional[str], detected_env: Optional[str]) -> str:
    if cli_val:
        return "OPS" if cli_val.upper() in ("OPS", "PROD", "2") else "STG"

    stg_url = os.getenv("JIRA_DC_STG_URL") or "Not configured"
    ops_url = os.getenv("JIRA_DC_OPS_URL") or "Not configured"
    default_choice = "2" if detected_env == "OPS" else "1"

    print("\nSelect Source (Data Center) Environment:")
    print(f"  1. STG (Staging) - {stg_url} {'[Detected]' if detected_env == 'STG' else ''}")
    print(f"  2. OPS (Operations) - {ops_url} {'[Detected]' if detected_env == 'OPS' else ''}")

    raw = input(f"Enter choice (1/2, default {default_choice}): ").strip()
    choice = raw if raw else default_choice
    return "OPS" if choice == "2" else "STG"


def select_target_env(cli_val: Optional[str], detected_env: Optional[str]) -> str:
    if cli_val:
        return "OPS" if cli_val.upper() in ("OPS", "PROD", "2") else "SANDBOX"

    sandbox_url = os.getenv("JIRA_CLOUD_SANDBOX_BIGGANTT_BASE_URL") or os.getenv("JIRA_CLOUD_SANDBOX_URL") or "Not configured"
    ops_url = os.getenv("JIRA_CLOUD_OPS_BIGGANTT_BASE_URL") or os.getenv("JIRA_CLOUD_OPS_URL") or "Not configured"
    default_choice = "2" if detected_env == "OPS" else "1"

    print("\nSelect Target (Jira Cloud) Environment:")
    print(f"  1. Sandbox (SANDBOX) - {sandbox_url} {'[Detected]' if detected_env in ('SANDBOX', 'STG') else ''}")
    print(f"  2. Production (OPS) - {ops_url} {'[Detected]' if detected_env == 'OPS' else ''}")

    raw = input(f"Enter choice (1/2, default {default_choice}): ").strip()
    choice = raw if raw else default_choice
    return "OPS" if choice == "2" else "SANDBOX"


def get_dc_base_url(source_env: str = "OPS") -> str:
    """Resolve Data Center base URL from ../env, falling back to default host."""
    dc_cfg = get_dc_config(source_env)
    env_key = "JIRA_DC_STG_BIGGANTT_BASE_URL" if source_env == "STG" else "JIRA_DC_OPS_BIGGANTT_BASE_URL"
    configured = os.getenv(env_key) or dc_cfg.get("base_url")
    if configured:
        return configured.split("/rest/")[0].rstrip("/")
    return DEFAULT_DC_STG_URL if source_env == "STG" else DEFAULT_DC_OPS_URL


def get_dc_box_url(box_id: object, source_env: str = "OPS") -> str:
    """Build Data Center BigGantt Box URL using configured DC base URL."""
    base = get_dc_base_url(source_env)
    if "#/box" in base:
        return f"{base.rstrip('/')}/{box_id}/g"
    return f"{base}/plugins/servlet/softwareplant-biggantt/#/box/{box_id}/g"


def get_cloud_box_url(box_id: object, target_env: str) -> str:
    """
    Build Jira Cloud BigGantt Box URL using dedicated environment variable:
    - Sandbox: JIRA_CLOUD_SANDBOX_BIGGANTT_BASE_URL
    - OPS: JIRA_CLOUD_OPS_BIGGANTT_BASE_URL
    """
    cloud_cfg = get_cloud_config(target_env)
    base = (cloud_cfg.get("biggantt_base_url") or DEFAULT_CLOUD_BIGGANTT_URL).strip()

    if "${boxKey}" in base or "{boxId}" in base:
        return base.replace("${boxKey}", str(box_id)).replace("{boxId}", str(box_id))

    if re.search(r"#box/[^/?#]+", base):
        return re.sub(r"(#box/)[^/?#]+", rf"\g<1>{box_id}", base, count=1)

    base = base.rstrip("/")
    if "#/box" in base:
        return f"{base}/{box_id}"
    if "#/" in base:
        return f"{base}/box/{box_id}"

    return f"{base}#box/{box_id}/g?redirect=true"


def build_verification_items(boxes: List[dict], source_env: str, target_env: str) -> Tuple[List[Dict[str, object]], int]:
    """Filter migrated boxes and build normalized row items for HTML rendering."""
    items: List[Dict[str, object]] = []
    skipped_count = 0
    for idx, box in enumerate(boxes, 1):
        origin_id = str(box.get("boxId") or "")
        cloud_id = str(box.get("newBoxId") or "")
        if not cloud_id:
            skipped_count += 1
            continue

        jira_projects = box.get("jira_projects", [])
        items.append({
            "index": idx,
            "name": box.get("boxName") or "-",
            "type": str(box.get("boxType") or "-"),
            "originId": origin_id,
            "cloudId": cloud_id,
            "originUrl": get_dc_box_url(origin_id, source_env),
            "cloudUrl": get_cloud_box_url(cloud_id, target_env),
            "projects": ", ".join(str(p) for p in jira_projects) if jira_projects else "-",
        })
    return items, skipped_count


def render_table_rows(items: List[Dict[str, object]]) -> str:
    """Render <tr> rows for the verification table."""
    rows: List[str] = []
    for item in items:
        item_type = str(item["type"])
        type_lower = item_type.lower()
        if "program" in type_lower or item_type == "2":
            badge_class, type_label = "program", "Program"
        elif "agile" in type_lower or item_type == "8":
            badge_class, type_label = "agile", "Agile"
        else:
            badge_class, type_label = "", item_type

        origin_id = escape(str(item["originId"]))
        cloud_id = escape(str(item["cloudId"]))
        name = escape(str(item["name"]))
        origin_url = escape(str(item["originUrl"]))
        cloud_url = escape(str(item["cloudUrl"]))
        projects = escape(str(item["projects"]))

        rows.append(
            f"""                    <tr id="row-{origin_id}">
                        <td>
                            <div class="box-title">{name}</div>
                            <span class="box-type-badge {badge_class}">{escape(type_label)}</span>
                        </td>
                        <td>
                            <div style="display: flex; flex-direction: column; gap: 0.25rem;">
                                <div><span class="key-badge">{origin_id}</span></div>
                                <label class="checkbox-container">
                                    <input type="checkbox" id="check-dc-{origin_id}" onchange="toggleVerify('{origin_id}', 'dc', '{origin_url}')">
                                    <span class="checkmark"></span>
                                    <span style="font-size: 0.85rem; color: var(--text-muted); margin-left: 0.25rem;">Verify DC</span>
                                </label>
                                <a href="{origin_url}" target="_blank" class="link-btn">
                                    Open DC Box
                                    <svg class="ext-icon" viewBox="0 0 24 24"><path d="M21 13v10h-21v-23h17v2h-15v19h17v-8h2zm3-12h-10.988l4.035 4-6.97 7 1.986 2 7.03-7 3.937 4v-10z"/></svg>
                                </a>
                            </div>
                        </td>
                        <td>
                            <div style="display: flex; flex-direction: column; gap: 0.25rem;">
                                <div><span class="key-badge">{cloud_id}</span></div>
                                <label class="checkbox-container">
                                    <input type="checkbox" id="check-cloud-{origin_id}" onchange="toggleVerify('{origin_id}', 'cloud', '{cloud_url}')">
                                    <span class="checkmark"></span>
                                    <span style="font-size: 0.85rem; color: var(--text-muted); margin-left: 0.25rem;">Verify Cloud</span>
                                </label>
                                <a href="{cloud_url}" target="_blank" class="link-btn cloud-link">
                                    Open Cloud Box
                                    <svg class="ext-icon" viewBox="0 0 24 24"><path d="M21 13v10h-21v-23h17v2h-15v19h17v-8h2zm3-12h-10.988l4.035 4-6.97 7 1.986 2 7.03-7 3.937 4v-10z"/></svg>
                                </a>
                            </div>
                        </td>
                        <td>
                            <div class="project-text" title="{projects}">{projects}</div>
                        </td>
                    </tr>"""
        )
    return "\n".join(rows)


def render_verification_html(
    items: List[Dict[str, object]],
    source_env: str,
    target_env: str,
    source_label: str,
    source_base_url: str,
    target_label: str,
    target_base_url: str,
    template_path: Path = TEMPLATE_FILE,
) -> str:
    """Populate the Step 3 HTML template with verification rows and metadata."""
    template = template_path.read_text(encoding="utf-8")
    replacements = {
        "__SOURCE_LABEL__": escape(source_label),
        "__SOURCE_BASE_URL__": escape(source_base_url),
        "__TARGET_LABEL__": escape(target_label),
        "__TARGET_BASE_URL__": escape(target_base_url),
        "__TOTAL_ITEMS__": str(len(items)),
        "__TABLE_ROWS__": render_table_rows(items),
        "__SOURCE_ENV__": escape(source_env),
        "__TARGET_ENV__": escape(target_env),
    }
    for token, value in replacements.items():
        template = template.replace(token, value)
    return template


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate Step 3 Box Verification comparison HTML dashboard.")
    parser.add_argument("--source-env", choices=["stg", "ops"], help="Data Center source environment (stg or ops)")
    parser.add_argument("--target-env", choices=["sandbox", "stg", "ops"], help="Jira Cloud target environment (sandbox or ops)")
    parser.add_argument("--output", default=OUTPUT_HTML, help="Output HTML file path (default: box_verification.html)")
    parser.add_argument("-y", "--yes", action="store_true", help="Auto-confirm using detected or default environments")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    load_env_into_environ(required=False)
    args = parse_args(argv)

    print("=" * 60)
    print(" [Step 3: Generate Box Verification Page] (BigGantt Mode)")
    print("=" * 60)

    if not os.path.exists(DATA_FILE):
        print(f"Error: Required migration results file '{DATA_FILE}' not found.")
        print("Please run Step 1 (export) and Step 2 (import) first.")
        return 1

    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            boxes = json.load(f)
    except Exception as exc:
        print(f"Error loading {DATA_FILE}: {exc}")
        return 1

    print(f"Loaded {len(boxes)} boxes from '{DATA_FILE}'.")

    detected_source, detected_target = detect_environments_from_data(boxes)
    if detected_source or detected_target:
        print("\n[*] Detected metadata from Step 1 / Step 2:")
        if detected_source:
            print(f"  - Source (DC) Environment : {detected_source}")
        if detected_target:
            print(f"  - Target (Cloud) Environment: {detected_target}")

    if args.yes:
        source_env = "OPS" if (args.source_env == "ops" or detected_source == "OPS") else "STG"
        target_env = "OPS" if (args.target_env == "ops" or detected_target == "OPS") else "SANDBOX"
    else:
        source_env = select_source_env(args.source_env, detected_source)
        target_env = select_target_env(args.target_env, detected_target)

    source_base_url = get_dc_base_url(source_env)
    source_label = f"DC {'STG' if source_env == 'STG' else 'OPS'}"

    cloud_cfg = get_cloud_config(target_env)
    target_base_url = cloud_cfg.get("biggantt_base_url") or cloud_cfg.get("base_url") or ""
    target_label = f"Cloud {'OPS' if target_env == 'OPS' else 'SANDBOX'}"

    print("\n" + "=" * 60)
    print(" [Verification Configuration]")
    print("=" * 60)
    print(f"Source (Origin DC) : {source_label} -> {source_base_url}")
    print(f"Target (Cloud App) : {target_label} -> {target_base_url}")
    print(f"Output HTML        : {args.output}")
    print("=" * 60)

    items, skipped_count = build_verification_items(boxes, source_env, target_env)
    print(f"\nGenerated {len(items)} items for verification (Skipped {skipped_count} boxes without Cloud ID).")

    html_output = render_verification_html(
        items=items,
        source_env=source_env,
        target_env=target_env,
        source_label=source_label,
        source_base_url=source_base_url,
        target_label=target_label,
        target_base_url=target_base_url,
    )

    try:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(html_output)
        print(f"\n[Success] Verification HTML generated successfully -> '{args.output}'")
        print(f"Open '{args.output}' in your browser to start comparing the boxes.")
        return 0
    except Exception as exc:
        print(f"Error writing HTML output: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
