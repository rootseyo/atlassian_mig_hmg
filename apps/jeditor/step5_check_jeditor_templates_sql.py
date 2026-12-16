#!/usr/bin/env python3
"""Check JEditor templates via MySQL SQL query or imported SQL HTML dump,
and generate an interactive dashboard report (template_report.html)
optimized for copying and pasting into Confluence.

Replaces the slow browser-based crawling of check_jeditor_templates_browser.py
by directly querying the Active Objects table `AO_BF4748_PROJECT_TEMPLATE` in Jira MySQL DB,
or parsing query runner SQL HTML dumps.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import html
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

from html_checkbox import checkbox_inputs_to_symbols
from default_value_policy import (
    Policy,
    load_snapshot,
    load_cloud_field_mapping,
    load_cloud_env_urls,
    build_cloud_custom_field_url,
)

try:
    import pymysql
except ImportError:
    pymysql = None

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECTS_FILE = SCRIPT_DIR.parent.parent / "data" / "projects.txt"
DEFAULT_OUTPUT_REPORT = SCRIPT_DIR / "template_report.html"
DEFAULT_CONFLUENCE_REPORT = SCRIPT_DIR / "template_report_confluence.html"
DEFAULT_SQL_FILE = SCRIPT_DIR / "jeditor_template_queries.sql"

# Built-in Jira Data Center standard issue types (IDs 1-7, 10000-10004, and common enterprise/Korean names)
DEFAULT_ISSUE_TYPES: dict[str, str] = {
    # Default Jira DC Issue Types
    "1": "Bug",
    "2": "New Feature",
    "3": "Task",
    "4": "Improvement",
    "5": "Sub-task",
    "6": "Epic",
    "7": "Story",
    "10000": "Epic",
    "10001": "Story",
    "10002": "Sub-task",
    "10003": "Bug",
    "10004": "Task",
    # Common Enterprise & Korean Jira Issue Types
    "10100": "결함",
    "10101": "사양",
    "10102": "개선",
    "10103": "요구사항",
    "10104": "개발이슈",
    "10105": "기술지원",
    "10200": "Defect",
    "10201": "Release",
    "10202": "Spec",
}


def load_issue_type_mappings(
    custom_file: str | Path | None = None,
    custom_map_str: str | None = None,
    base_jira_url: str | None = None,
    token: str | None = None,
) -> dict[str, str]:
    """Loads issue type ID-to-Name mappings from built-in defaults, local files, and optional API."""
    mapping = dict(DEFAULT_ISSUE_TYPES)

    # 1. Check local JSON files (issue_types.json, jira_issue_types_cache.json)
    search_paths = []
    if custom_file:
        search_paths.append(Path(custom_file))
    search_paths.extend([
        SCRIPT_DIR / "issue_types.json",
        SCRIPT_DIR.parent / "issue_types.json",
        SCRIPT_DIR / "jira_issue_types_cache.json",
        SCRIPT_DIR.parent / "jira_issue_types_cache.json",
    ])

    for p in search_paths:
        if p and p.exists() and p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for k, v in data.items():
                        if k and v:
                            mapping[str(k).strip()] = str(v).strip()
                    break
                elif isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and "id" in item and "name" in item:
                            mapping[str(item["id"]).strip()] = str(item["name"]).strip()
                    break
            except Exception:
                pass

    # 2. Parse inline CLI map string (e.g. "10000=Bug, 10001=Task")
    if custom_map_str:
        for pair in custom_map_str.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                mapping[k.strip()] = v.strip()
            elif ":" in pair:
                k, v = pair.split(":", 1)
                mapping[k.strip()] = v.strip()

    # 3. Optional Jira REST API fetch if credentials provided and cache not present
    if base_jira_url and token:
        api_cache = SCRIPT_DIR / "jira_issue_types_cache.json"
        if not api_cache.exists():
            try:
                import urllib.request
                req_url = f"{base_jira_url.rstrip('/')}/rest/api/2/issuetype"
                req = urllib.request.Request(req_url)
                req.add_header("Authorization", f"Bearer {token}")
                with urllib.request.urlopen(req, timeout=3) as resp:
                    api_data = json.loads(resp.read().decode())
                    if isinstance(api_data, list):
                        api_map = {}
                        for it in api_data:
                            if "id" in it and "name" in it:
                                it_id = str(it["id"]).strip()
                                it_name = str(it["name"]).strip()
                                mapping[it_id] = it_name
                                api_map[it_id] = it_name
                        if api_map:
                            api_cache.write_text(json.dumps(api_map, ensure_ascii=False, indent=2), encoding="utf-8")
                            print(f"🌐 Jira REST API에서 {len(api_map)}개 이슈 타입 자동 동기화 완료")
            except Exception:
                pass

    return mapping


def resolve_issue_types(
    raw_str: str,
    issue_type_map: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """Resolves raw issue types (numeric IDs or mixed names) into '숫자(문자)' format.

    Examples:
        '10000' -> ('10000(Epic)', ['10000(Epic)'])
        '10000, 10001' -> ('10000(Epic), 10001(Story)', ['10000(Epic)', '10001(Story)'])
        '10000(Epic)' -> ('10000(Epic)', ['10000(Epic)'])
        '10000 (Epic)' -> ('10000(Epic)', ['10000(Epic)'])
        'Bug, Defect' -> ('Bug, Defect', ['Bug', 'Defect'])
        '99999' -> ('99999', ['99999'])  (unknown ID kept as is)
    """
    if not raw_str or raw_str.strip() in ("", "EMPTY_VALUE", "null", "None", "-"):
        return "", []

    mapping = issue_type_map if issue_type_map is not None else DEFAULT_ISSUE_TYPES

    items = [it.strip() for it in re.split(r"[,;]+", raw_str) if it.strip()]
    if not items:
        return "", []

    resolved_items = []
    for item in items:
        # 1. Already in format ID(Name) or ID (Name)
        m = re.match(r"^(\d+)\s*\((.*?)\)$", item)
        if m:
            num_id = m.group(1).strip()
            name = m.group(2).strip()
            if not name and num_id in mapping:
                name = mapping[num_id]
            resolved_items.append(f"{num_id}({name})" if name else num_id)
            continue

        # 2. Pure numeric ID (e.g. 10000, 1) -> convert to 10000(Name)
        if item.isdigit():
            name = mapping.get(item)
            if name:
                resolved_items.append(f"{item}({name})")
            else:
                resolved_items.append(item)
            continue

        # 3. Non-numeric or custom text name -> keep as is
        resolved_items.append(item)

    display_str = ", ".join(resolved_items)
    return display_str, resolved_items


# Built-in Jira Data Center common custom field names
DEFAULT_CUSTOM_FIELDS: dict[str, str] = {
    "customfield_10010": "Release Notes",
    "customfield_10011": "Sprint Notes",
    "customfield_10020": "사양서 내용",
    "customfield_10500": "장르",
    "customfield_18908": "계획 완료일",
    "customfield_18909": "시작일",
    "customfield_18910": "완료일",
}


def load_custom_field_mappings(
    custom_file: str | Path | None = None,
    custom_map_str: str | None = None,
    base_jira_url: str | None = None,
    token: str | None = None,
) -> dict[str, str]:
    """Loads custom field ID-to-Name mappings from built-in defaults, local files, and optional API."""
    mapping = dict(DEFAULT_CUSTOM_FIELDS)

    # 1. Check local JSON files (custom_fields.json, jira_custom_fields_cache.json)
    search_paths = []
    if custom_file:
        search_paths.append(Path(custom_file))
    search_paths.extend([
        SCRIPT_DIR / "custom_fields.json",
        SCRIPT_DIR.parent / "custom_fields.json",
        SCRIPT_DIR / "jira_custom_fields_cache.json",
        SCRIPT_DIR.parent / "jira_custom_fields_cache.json",
    ])

    for p in search_paths:
        if p and p.exists() and p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for k, v in data.items():
                        if k and v:
                            k_str = str(k).strip()
                            v_str = str(v).strip()
                            mapping[k_str] = v_str
                            if k_str.startswith("customfield_"):
                                mapping[k_str.replace("customfield_", "")] = v_str
                            elif k_str.isdigit():
                                mapping[f"customfield_{k_str}"] = v_str
                    break
                elif isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and "id" in item and "name" in item:
                            k_str = str(item["id"]).strip()
                            v_str = str(item["name"]).strip()
                            mapping[k_str] = v_str
                            if k_str.startswith("customfield_"):
                                mapping[k_str.replace("customfield_", "")] = v_str
                    break
            except Exception:
                pass

    # 2. Parse inline CLI map string (e.g. "customfield_10010=Release Notes, 10020=Spec")
    if custom_map_str:
        for pair in custom_map_str.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                k_s, v_s = k.strip(), v.strip()
                mapping[k_s] = v_s
                if k_s.startswith("customfield_"):
                    mapping[k_s.replace("customfield_", "")] = v_s
                elif k_s.isdigit():
                    mapping[f"customfield_{k_s}"] = v_s
            elif ":" in pair:
                k, v = pair.split(":", 1)
                k_s, v_s = k.strip(), v.strip()
                mapping[k_s] = v_s
                if k_s.startswith("customfield_"):
                    mapping[k_s.replace("customfield_", "")] = v_s
                elif k_s.isdigit():
                    mapping[f"customfield_{k_s}"] = v_s

    # 3. Optional Jira REST API fetch if credentials provided and cache not present
    if base_jira_url and token:
        api_cache = SCRIPT_DIR / "jira_custom_fields_cache.json"
        if not api_cache.exists():
            try:
                import urllib.request
                req_url = f"{base_jira_url.rstrip('/')}/rest/api/2/field"
                req = urllib.request.Request(req_url)
                req.add_header("Authorization", f"Bearer {token}")
                with urllib.request.urlopen(req, timeout=3) as resp:
                    api_data = json.loads(resp.read().decode())
                    if isinstance(api_data, list):
                        api_map = {}
                        for f in api_data:
                            fid = str(f.get("id") or "").strip()
                            fname = str(f.get("name") or "").strip()
                            if fid.startswith("customfield_") and fname:
                                mapping[fid] = fname
                                mapping[fid.replace("customfield_", "")] = fname
                                api_map[fid] = fname
                                api_map[fid.replace("customfield_", "")] = fname
                        if api_map:
                            api_cache.write_text(json.dumps(api_map, ensure_ascii=False, indent=2), encoding="utf-8")
                            print(f"🌐 Jira REST API에서 {len(api_map)//2}개 커스텀 필드 자동 동기화 완료")
            except Exception:
                pass

    return mapping


def resolve_field_display(
    fields_raw: str,
    field_name: str = "",
    custom_field_map: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """Resolves applied field(s) into 'customfield_ID(Name)' format or standard system field names.

    Examples:
        'customfield_10010', 'Release Notes' -> ('customfield_10010(Release Notes)', ['customfield_10010(Release Notes)'])
        'customfield_10010', '' (mapped)     -> ('customfield_10010(Release Notes)', ['customfield_10010(Release Notes)'])
        'customfield_10010(Release Notes)'   -> ('customfield_10010(Release Notes)', ['customfield_10010(Release Notes)'])
        'description', 'Description'         -> ('Description', ['Description'])
        'environment', 'Environment'         -> ('Environment', ['Environment'])
        '', ''                               -> ('', [])
    """
    raw_clean = str(fields_raw or "").strip()
    if raw_clean in ("EMPTY_VALUE", "null", "None", "-"):
        raw_clean = ""

    name_clean = str(field_name or "").strip()
    if name_clean in ("EMPTY_VALUE", "null", "None", "-"):
        name_clean = ""

    if not raw_clean and not name_clean:
        return "", []

    mapping = custom_field_map if custom_field_map is not None else DEFAULT_CUSTOM_FIELDS

    # If raw_clean is empty but name_clean is provided:
    if not raw_clean and name_clean:
        m = re.match(r"^(customfield_\d+|\d+)\s*\((.*?)\)$", name_clean)
        if m:
            cid, cname = m.group(1), m.group(2).strip()
            if cid.isdigit():
                cid = f"customfield_{cid}"
            formatted = f"{cid}({cname})" if cname else cid
            return formatted, [formatted]
        if name_clean.lower() == "description":
            return "Description", ["Description"]
        if name_clean.lower() == "environment":
            return "Environment", ["Environment"]
        if name_clean.startswith("customfield_"):
            cid = name_clean
            lookup_name = mapping.get(cid) or mapping.get(cid.replace("customfield_", ""))
            formatted = f"{cid}({lookup_name})" if lookup_name else cid
            return formatted, [formatted]
        # Reverse lookup in mapping if name_clean matches custom field name
        reverse_cf = {v.lower(): k for k, v in mapping.items() if k.startswith("customfield_")}
        if name_clean.lower() in reverse_cf:
            cid = reverse_cf[name_clean.lower()]
            formatted = f"{cid}({name_clean})"
            return formatted, [formatted]
        return name_clean, [name_clean]

    raw_items = [it.strip() for it in re.split(r"[,;]+", raw_clean) if it.strip()]
    name_items = [it.strip() for it in re.split(r"[,;]+", name_clean) if it.strip()]

    resolved_items = []
    for idx, item in enumerate(raw_items):
        item_lower = item.lower()

        # Standard Jira system fields
        if item_lower == "description":
            resolved_items.append("Description")
            continue
        if item_lower == "environment":
            resolved_items.append("Environment")
            continue

        # Check if item is already in format ID(Name)
        m = re.match(r"^(customfield_\d+|\d+)\s*\((.*?)\)$", item)
        if m:
            cid, cname = m.group(1), m.group(2).strip()
            if cid.isdigit():
                cid = f"customfield_{cid}"
            if not cname:
                cname = mapping.get(cid) or mapping.get(cid.replace("customfield_", "")) or ""
            resolved_items.append(f"{cid}({cname})" if cname else cid)
            continue

        # Custom field ID (e.g. customfield_10010 or 10010)
        is_cf_id = item.startswith("customfield_") or item.isdigit()
        if is_cf_id:
            cid = item if item.startswith("customfield_") else f"customfield_{item}"
            cname = ""
            if idx < len(name_items) and name_items[idx] and not name_items[idx].startswith("customfield_"):
                cname = name_items[idx]
            if not cname:
                cname = mapping.get(cid) or mapping.get(cid.replace("customfield_", "")) or ""
            m_name = re.match(r"^(?:customfield_\d+|\d+)\s*\((.*?)\)$", cname)
            if m_name:
                cname = m_name.group(1).strip()

            if cname:
                resolved_items.append(f"{cid}({cname})")
            else:
                resolved_items.append(cid)
            continue

        # If item is not ID but a field name
        reverse_cf = {v.lower(): k for k, v in mapping.items() if k.startswith("customfield_")}
        if item_lower in reverse_cf:
            cid = reverse_cf[item_lower]
            resolved_items.append(f"{cid}({item})")
            continue

        resolved_items.append(item)

    display_str = ", ".join(resolved_items)
    return display_str, resolved_items


from common_utils import (
    format_duration,
    format_size as _format_size,
    get_db_config_from_env as get_db_config,
    load_env_file as _load_env_file,
)


def load_env_file() -> None:
    """Load environment variables from ../env or ./env file."""
    _load_env_file(SCRIPT_DIR, candidates=("env",))


load_env_file()


def format_size(size_bytes: int | float) -> str:
    """Formats byte size into a human-readable string (B, KB, MB, GB)."""
    return _format_size(size_bytes, precision=1)


def log_progress(msg: str) -> None:
    """Prints a timestamped progress log message flushed immediately to terminal."""
    now_str = datetime.now().strftime("%H:%M:%S")
    print(f"[{now_str}] {msg}", flush=True)


def load_projects_list() -> list[str]:
    """Load project keys from projects.txt if present."""
    if not PROJECTS_FILE.exists():
        return []
    projects = []
    seen = set()
    for line in PROJECTS_FILE.read_text(encoding="utf-8-sig").splitlines():
        p = line.split("#", 1)[0].strip().upper()
        if p and re.fullmatch(r"[A-Z0-9_-]+", p) and p not in seen:
            projects.append(p)
            seen.add(p)
    return projects


def clean_visibility(val: str | None) -> str:
    """Format visibility strings into clean, user-friendly labels."""
    if not val or val.strip() in ("", "EMPTY_VALUE", "null", "None"):
        return "전체 (All)"
    return val.strip()


def clean_template_content_html(source: str) -> str:
    """Clean and normalize JEditor template HTML into safe, Confluence-friendly rich HTML.
    Converts JEditor tabs into clear headings, normalizes breaks, and strips scripts/interactive tags.
    Preserves bolding, paragraphs, lists, tables, and text structure.
    """
    if not source or not source.strip():
        return '<span style="color:#6b778c;">(내용 없음)</span>'

    raw = checkbox_inputs_to_symbols(source.strip())
    raw = re.sub(r"</br>", "<br/>", raw, flags=re.IGNORECASE)
    raw = re.sub(r"<br\s*>", "<br/>", raw, flags=re.IGNORECASE)

    # Convert JEditor tab markup if present
    raw = re.sub(
        r'<div[^>]*class=["\'][^"\']*jeditor-tab-panel[^"\']*["\'][^>]*(?:data-tab-title|data-title)=["\']([^"\']+)["\'][^>]*>(.*?)</div>',
        r'<div style="margin:4px 0;"><strong style="color:#0052cc;">[\1]</strong><div style="padding-left:6px;">\2</div></div>',
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    raw = re.sub(r'<div[^>]*class=["\'][^"\']*jeditor-tabs[^"\']*["\'][^>]*>', "<div>", raw, flags=re.IGNORECASE)

    # Strip dangerous / interactive tags
    raw = re.sub(r"<(script|style|iframe|object|embed|form|input|button|svg)[^>]*>.*?</\1>", "", raw, flags=re.IGNORECASE | re.DOTALL)
    raw = re.sub(r"<(script|style|iframe|object|embed|form|input|button|svg)[^>]*/>", "", raw, flags=re.IGNORECASE)

    return raw.strip()


def simple_html_to_adf(source: str) -> dict:
    """Fallback parser that converts basic HTML into valid Atlassian Document Format (ADF) JSON.
    Used when bs4 or migration_content dependencies are not available.
    """
    if not source or not source.strip():
        return {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": []}]}

    source = checkbox_inputs_to_symbols(source)
    content_blocks = []
    paragraphs = re.split(r"</p>|<br\s*/?>|</div>|</h1>|</h2>|</h3>|</li>", source, flags=re.IGNORECASE)
    for p in paragraphs:
        p_clean = p.strip()
        if not p_clean:
            continue
        inline_nodes = []
        parts = re.split(r"(<b>.*?</b>|<strong>.*?</strong>)", p_clean, flags=re.IGNORECASE)
        for part in parts:
            if not part:
                continue
            is_bold = bool(re.match(r"<(b|strong)>.*?</(b|strong)>", part, re.IGNORECASE))
            text = html.unescape(re.sub(r"<[^>]+>", "", part)).strip()
            if text:
                node = {"type": "text", "text": text}
                if is_bold:
                    node["marks"] = [{"type": "strong"}]
                inline_nodes.append(node)
        if inline_nodes:
            content_blocks.append({"type": "paragraph", "content": inline_nodes})

    if not content_blocks:
        plain = html.unescape(re.sub(r"<[^>]+>", "", source)).strip()
        if plain:
            content_blocks.append({"type": "paragraph", "content": [{"type": "text", "text": plain}]})
        else:
            content_blocks.append({"type": "paragraph", "content": []})

    return {"type": "doc", "version": 1, "content": content_blocks}


def to_adf_document(source: str) -> dict:
    """Convert HTML template source to Atlassian Document Format (ADF) document dict."""
    if not source or not source.strip():
        return {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": []}]}

    def attachment(reference: str, *, image: bool, width=None, height=None):
        label = Path(reference.split("?", 1)[0]).name or reference or "attachment"
        if not image:
            return {"type": "paragraph", "content": [{"type": "text", "text": f"[Attachment: {label}]"}]}
        attrs = {
            "type": "file",
            "id": str(uuid.uuid4()),
            "collection": "",
            "alt": label,
            "width": int(width) if str(width).isdigit() and int(width) > 0 else 640,
            "height": int(height) if str(height).isdigit() and int(height) > 0 else 480,
        }
        return {
            "type": "mediaSingle",
            "attrs": {"layout": "center"},
            "content": [{"type": "media", "attrs": attrs}],
        }

    try:
        from migration_content import source_to_adf
        return source_to_adf(source, attachment)
    except Exception:
        return simple_html_to_adf(source)


def attach_cloud_settings(
    records: list[dict],
    cloud_field_map: dict[str, str] | None = None,
    cloud_urls: dict[str, str] | None = None,
    env_name: str = "ops",
    cloud_url_override: str = "",
) -> None:
    """모든 템플릿 레코드에 대해 Jira Cloud 커스텀 필드 ID 및 기본값 설정 URL을 매핑합니다."""
    if cloud_field_map is None:
        cloud_field_map, _ = load_cloud_field_mapping()
    if cloud_urls is None:
        cloud_urls = load_cloud_env_urls()

    sandbox_url = cloud_urls.get("JIRA_CLOUD_SANDBOX_URL", "")
    ops_url = cloud_urls.get("JIRA_CLOUD_OPS_URL", "")
    primary_cloud_url = (
        cloud_url_override
        or (ops_url if str(env_name).lower() == "ops" else sandbox_url)
        or cloud_urls.get("JIRA_CLOUD_URL", "")
        or ops_url
        or sandbox_url
    )

    for r in records:
        if "cloud_url" in r and r.get("cloud_field_id") is not None:
            continue

        fields = r.get("fields") or []
        if not fields and r.get("fields_str"):
            fields = [f.strip() for f in r["fields_str"].split(",") if f.strip()]

        cloud_field_id = None
        cloud_num_id = None
        for f_item in fields:
            clean = str(f_item).split("(")[0].strip()
            num_part = re.sub(r"[^\d]", "", clean)
            if num_part and (clean.startswith("customfield_") or clean.isdigit()):
                mapped = cloud_field_map.get(num_part) or cloud_field_map.get(f"customfield_{num_part}")
                if mapped:
                    cloud_num_id = str(mapped).replace("customfield_", "").strip()
                    cloud_field_id = f"customfield_{cloud_num_id}"
                    break

        r["cloud_field_id"] = cloud_field_id
        r["cloud_sandbox_url"] = build_cloud_custom_field_url(sandbox_url, cloud_num_id) if (sandbox_url and cloud_num_id) else ""
        r["cloud_ops_url"] = build_cloud_custom_field_url(ops_url, cloud_num_id) if (ops_url and cloud_num_id) else ""
        r["cloud_url"] = build_cloud_custom_field_url(primary_cloud_url, cloud_num_id) if (primary_cloud_url and cloud_num_id) else ""


def attach_content_and_adf(records: list[dict], silent: bool = False) -> None:
    """Ensure every template record has cleaned_content, adf_doc dict, and adf_json string."""
    attach_cloud_settings(records)
    total = len(records)
    if total == 0:
        return

    # 실제 변환이 필요한 레코드 수 파악
    needs_conversion = sum(1 for r in records if "adf_json" not in r or "adf_doc" not in r)
    if not silent and needs_conversion > 0:
        log_progress(f"🔄 템플릿 HTML 본문 정리 및 ADF 문서 변환 시작 (총 {total:,}개 중 {needs_conversion:,}개 변환 필요)...")

    start_t = time.monotonic()
    step_interval = max(1, min(50, total // 10))  # 10% 또는 50건 단위

    for idx, r in enumerate(records, 1):
        if "cleaned_content" not in r:
            r["cleaned_content"] = clean_template_content_html(r.get("code", ""))
        if "adf_json" not in r or "adf_doc" not in r:
            doc = to_adf_document(r.get("code", ""))
            r["adf_doc"] = doc
            r["adf_json"] = json.dumps(doc, ensure_ascii=False, indent=2)

        if not silent and needs_conversion > 0:
            if idx % step_interval == 0 or idx == total:
                pct = idx / total * 100.0
                elapsed = time.monotonic() - start_t
                log_progress(f"  └ ADF 변환 진행 중: {idx:,}/{total:,}개 ({pct:5.1f}%) [경과 {elapsed:.1f}초]")

    if not silent and needs_conversion > 0:
        elapsed = time.monotonic() - start_t
        log_progress(f"✅ HTML 정리 및 ADF 문서 변환 완료: 총 {total:,}개 ({elapsed:.2f}초)")


def validate_template_settings(row: dict) -> dict:
    """Validate template Autofill and Visibility settings.

    Autofill determines whether the template automatically populates a field for issue types.
    Visibility is purely a condition (condition일 뿐) for UI dropdown display, so its absence
    or differences do not exclude the template from migration.
    """
    aliases = {
        'autofill_fields': ('PREPOPULATION_FIELDS', 'FIELD_ID', 'fields_raw', 'field_id'),
        'autofill_types': ('PREPOPULATION_TYPES', 'ISSUE_TYPES_RAW', 'issue_types_raw', 'ISSUE_TYPES', 'issue_types'),
        'visibility_fields': ('VISIBILITY_FIELDS', 'visibility_fields'),
        'visibility_types': ('VISIBILITY_TYPES', 'visibility_types'),
        'visibility_groups': ('VISIBILITY_USER_GROUPS', 'VISIBILITY_GROUPS', 'visibility_user_groups'),
    }
    raw, present, normalized, reasons = {}, {}, {}, []
    for name, keys in aliases.items():
        key = next((k for k in keys if k in row), None)
        present[name] = key is not None
        value = row.get(key) if key else None
        raw[name] = value
        if key is None or value is None:
            normalized[name] = []
            continue
        value = str(value).strip()
        if name == 'visibility_groups':
            if value not in ('', 'EMPTY_VALUE') and value.upper() != 'ALL':
                reasons.append(f'사용자 그룹 가시성 조건: {value}')
            normalized[name] = value
            continue
        if value in ('', 'EMPTY_VALUE'):
            normalized[name] = []
            continue
        ids = set()
        for token in re.split(r'[,;]', value):
            token = token.strip().lower()
            if token == 'all' and (name.startswith('visibility_') or name == 'autofill_types'):
                ids.add('ALL')
                continue
            if name.endswith('fields') and re.fullmatch(r'(?:customfield_)?\d+', token):
                token = 'customfield_' + token.removeprefix('customfield_')
            m_num = re.match(r'^(\d+)', token)
            pattern = r'(?:customfield_\d+|description|environment|comment)' if name.endswith('fields') else r'\d+'
            if name.endswith('types') and m_num:
                ids.add(m_num.group(1))
            elif re.fullmatch(pattern, token):
                ids.add(token)
            else:
                ids.add(token)
        normalized[name] = sorted(ids)

    auto_f = normalized.get('autofill_fields', [])
    auto_t = normalized.get('autofill_types', [])
    has_autofill_settings = bool(auto_f and auto_t)

    vis_f = normalized.get('visibility_fields', [])
    vis_t = normalized.get('visibility_types', [])
    if not vis_f and not vis_t:
        reasons.append('Visibility 조건: 미지정 (전체 노출)')
    else:
        vis_summary = []
        if vis_f:
            vis_summary.append(f"Fields [{', '.join(vis_f)}]")
        if vis_t:
            vis_summary.append(f"Types [{', '.join(vis_t)}]")
        reasons.append(f"Visibility 조건: {', '.join(vis_summary)}")

    status = 'PASS' if has_autofill_settings else 'NO_AUTOFILL'
    return dict(
        version=1,
        status=status,
        has_autofill_settings=has_autofill_settings,
        reasons=reasons,
        raw=raw,
        present=present,
        normalized=normalized,
    )


def build_template_record(
    row: dict,
    env_name: str,
    base_jira_url: str,
    source_name: str = "SQL DB",
    issue_type_map: dict[str, str] | None = None,
    custom_field_map: dict[str, str] | None = None,
) -> dict:
    """Constructs a standardized template record dict from row mapping."""
    pkey = (
        row.get("PROJECT_KEY")
        or row.get("PROJECT")
        or row.get("PKEY")
        or (f"PROJ_{row['PROJECT_ID']}" if row.get("PROJECT_ID") else "UNKNOWN")
    )
    pname = row.get("PROJECT_NAME") or row.get("PNAME") or pkey
    tmpl_id = str(row.get("TEMPLATE_ID") or row.get("ID") or "")
    name = row.get("TEMPLATE_NAME") or row.get("NAME") or ""
    desc = row.get("DESCRIPTION") or ""
    body = row.get("BODY") or row.get("CONTENT") or ""

    # 1. Field Resolution
    fields_raw = str(
        row.get("FIELD_ID")
        or row.get("PREPOPULATION_FIELDS")
        or row.get("fields_raw")
        or ""
    ).strip()
    if fields_raw in ("EMPTY_VALUE", "null", "None", "-"):
        fields_raw = ""

    field_name_raw = str(
        row.get("FIELD_NAME_RESOLVED")
        or row.get("CUSTOM_FIELD_NAME")
        or row.get("FIELD_NAME")
        or row.get("field_name_resolved")
        or row.get("custom_field_name")
        or ""
    ).strip()
    if field_name_raw in ("EMPTY_VALUE", "null", "None", "-"):
        field_name_raw = ""

    field_display, field_list = resolve_field_display(fields_raw, field_name_raw, custom_field_map)
    has_field = bool((fields_raw or field_name_raw) and field_display)
    if not has_field:
        field_display = "미지정 (필드 없음)"
        field_list = []

    # 2. Issue Types Resolution
    it_raw = str(
        row.get("PREPOPULATION_TYPES")
        or row.get("ISSUE_TYPES_RAW")
        or row.get("ISSUE_TYPES_RESOLVED")
        or row.get("ISSUE_TYPES")
        or row.get("issue_types_raw")
        or row.get("issue_types_resolved")
        or row.get("issue_types")
        or ""
    ).strip()
    if it_raw in ("EMPTY_VALUE", "null", "None", "-"):
        it_raw = ""

    it_display, it_list = resolve_issue_types(it_raw, issue_type_map)
    has_issue_type = bool(it_raw and it_display)
    if not has_issue_type:
        it_display = "미지정 (이슈 타입 없음)"
        it_list = []

    # 3. Autofill & Migration Target Detection
    # autofill 이 없으면 마이그레이션 대상에서 제외
    # visibility 가 없어도 대상으로 포함 (visibility는 condition일 뿐)
    autofill_raw = row.get("AUTOFILL_ENABLED") or row.get("autofill_enabled")
    if autofill_raw is not None and str(autofill_raw).strip() not in ("", "EMPTY_VALUE"):
        autofill_str = str(autofill_raw).strip().upper()
        if autofill_str in ("YES", "Y", "TRUE", "1"):
            has_autofill = bool(has_field and has_issue_type)
        else:
            has_autofill = False
    else:
        has_autofill = bool(has_field and has_issue_type)

    has_content = bool(body and body.strip())
    validation = validate_template_settings(row)

    if not has_field:
        is_migration_target = False
        migration_status = "EXCLUDED_NO_FIELD"
        migration_status_label = "제외: 적용 필드 미설정"
    elif not has_issue_type:
        is_migration_target = False
        migration_status = "EXCLUDED_NO_ITYPE"
        migration_status_label = "제외: 적용 이슈 유형 미설정"
    elif not has_autofill:
        is_migration_target = False
        migration_status = "EXCLUDED_NO_AUTOFILL"
        migration_status_label = "제외: Autofill(자동 채우기) 비활성 또는 미설정"
    elif not has_content:
        is_migration_target = False
        migration_status = "EXCLUDED_EMPTY_CONTENT"
        migration_status_label = "제외: 템플릿 본문 내용 없음"
    else:
        is_migration_target = True
        migration_status = "TARGET"
        migration_status_label = "마이그레이션 대상 (Autofill 설정 완료)"

    autofill_display = (
        f"Issue Types [{it_display}], Fields [{field_display}]"
        if has_autofill
        else "None"
    )

    vis_display = ' / '.join(f"{name}: {validation['raw'][key] if validation['present'][key] else '설정 누락'}"
                             for name, key in [('Fields', 'visibility_fields'), ('Types', 'visibility_types'), ('Groups', 'visibility_groups')])

    url = (
        f"{base_jira_url}/plugins/servlet/jeditor-project-config/{pkey}/templates"
        if base_jira_url
        else "#"
    )

    renderer_init = str(row.get("RENDERER") or row.get("RENDERER_TYPE") or row.get("renderer") or "-").strip()

    return {
        "environment": env_name.lower(),
        "project": pkey,
        "project_name": pname,
        "template_id": tmpl_id,
        "name": name,
        "description": desc,
        "autofill": autofill_display,
        "fields_str": field_display,
        "field_name": field_name_raw or field_display,
        "fields": field_list,
        "has_field": has_field,
        "issue_types_str": it_display,
        "issue_types_raw": it_raw,
        "issue_types": it_list,
        "has_issue_type": has_issue_type,
        "has_content": has_content,
        "settings_validation": validation,
        "is_migration_target": is_migration_target,
        "migration_status": migration_status,
        "migration_status_label": migration_status_label,
        "visibility": vis_display,
        "renderer": renderer_init,
        "renderer_str": renderer_init,
        "code": body,
        "cleaned_content": clean_template_content_html(body),
        "has_autofill": has_autofill,
        "autofill_status": "AUTO_FILLED" if has_autofill else "NOT_CHECKED",
        "verification_msg": f"{source_name} 추출 / Autofill: {'설정' if has_autofill else '미설정'} / " + "; ".join(validation["reasons"]),
        "url": url,
    }


def fetch_templates_from_db(
    db_config: dict[str, str | int],
    target_projects: list[str] | None = None,
    env_name: str = "ops",
    issue_type_map: dict[str, str] | None = None,
    custom_field_map: dict[str, str] | None = None,
) -> list[dict]:
    """Directly fetch templates from MySQL AO_BF4748_PROJECT_TEMPLATE table."""
    if pymysql is None:
        raise RuntimeError("pymysql 패키지가 설치되어 있지 않습니다. pip install pymysql")

    log_progress(f"[DB] {db_config['host']}:{db_config['port']}/{db_config['database']} 에 연결 중...")
    conn = pymysql.connect(
        host=db_config["host"],
        port=db_config["port"],
        user=db_config["user"],
        password=db_config["password"],
        database=db_config["database"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=15,
    )

    base_jira_url = (
        os.getenv(f"JIRA_DC_{env_name.upper()}_URL")
        or os.getenv(f"{env_name.upper()}_JIRA_URL")
        or ""
    ).rstrip("/")

    if issue_type_map is None:
        issue_type_map = dict(DEFAULT_ISSUE_TYPES)
    if custom_field_map is None:
        custom_field_map = dict(DEFAULT_CUSTOM_FIELDS)

    # 1. Fetch live issue types from issuetype table to enrich mapping
    try:
        with conn.cursor() as it_cursor:
            it_cursor.execute("SELECT id, pname FROM issuetype;")
            it_count = 0
            for r in it_cursor.fetchall():
                i_id = str(r.get("id") or r.get("ID") or "").strip()
                i_name = str(r.get("pname") or r.get("PNAME") or "").strip()
                if i_id and i_name:
                    issue_type_map[i_id] = i_name
                    it_count += 1
            if it_count > 0:
                cache_file = SCRIPT_DIR / "jira_issue_types_cache.json"
                cache_file.write_text(json.dumps(issue_type_map, ensure_ascii=False, indent=2), encoding="utf-8")
                log_progress(f"  └ issuetype 테이블에서 {it_count}개 이슈 타입 매핑 동기화 완료")
    except Exception as e:
        log_progress(f"  └ issuetype 테이블 조회 건너뜀: {e}")

    # 2. Fetch live custom fields from customfield table to enrich mapping
    try:
        with conn.cursor() as cf_cursor:
            cf_cursor.execute("SELECT id, cfname FROM customfield;")
            cf_count = 0
            for r in cf_cursor.fetchall():
                c_id = str(r.get("id") or r.get("ID") or "").strip()
                c_name = str(r.get("cfname") or r.get("CFNAME") or "").strip()
                if c_id and c_name:
                    custom_field_map[f"customfield_{c_id}"] = c_name
                    custom_field_map[c_id] = c_name
                    cf_count += 1
            if cf_count > 0:
                cf_cache_file = SCRIPT_DIR / "jira_custom_fields_cache.json"
                cf_cache_file.write_text(json.dumps(custom_field_map, ensure_ascii=False, indent=2), encoding="utf-8")
                log_progress(f"  └ customfield 테이블에서 {cf_count}개 커스텀 필드 매핑 동기화 완료")
    except Exception as e:
        log_progress(f"  └ customfield 테이블 조회 건너뜀: {e}")

    records: list[dict] = []
    try:
        where_clause = ""
        params: list[str] = []
        if target_projects:
            placeholders = ",".join(["%s"] * len(target_projects))
            where_clause = f"WHERE p.pkey IN ({placeholders})"
            params = target_projects

        sql = f"""
        SELECT
            p.pkey AS project_key,
            p.pname AS project_name,
            pt.ID AS template_id,
            pt.NAME AS template_name,
            COALESCE(pt.DESCRIPTION, '') AS description,
            COALESCE(pt.BODY, '') AS content,
            COALESCE(pt.PREPOPULATION_FIELDS, '') AS fields_raw,
            COALESCE(pt.PREPOPULATION_TYPES, '') AS issue_types_raw,
            COALESCE(pt.SHARED, 0) AS is_shared,
            COALESCE(pt.VISIBILITY_FIELDS, '') AS visibility_fields,
            COALESCE(pt.VISIBILITY_TYPES, '') AS visibility_types,
            COALESCE(pt.VISIBILITY_USER_GROUPS, '') AS visibility_user_groups,
            cf.cfname AS custom_field_name,
            CASE
                WHEN pt.PREPOPULATION_FIELDS IS NULL OR pt.PREPOPULATION_FIELDS IN ('', 'EMPTY_VALUE') THEN ''
                WHEN pt.PREPOPULATION_FIELDS = 'description' THEN 'Description'
                WHEN pt.PREPOPULATION_FIELDS = 'environment' THEN 'Environment'
                WHEN cf.cfname IS NOT NULL THEN CONCAT(pt.PREPOPULATION_FIELDS, '(', cf.cfname, ')')
                ELSE COALESCE(pt.PREPOPULATION_FIELDS, '')
            END AS field_name_resolved,
            CASE
                WHEN pt.PREPOPULATION_TYPES IS NULL OR pt.PREPOPULATION_TYPES IN ('', 'EMPTY_VALUE') THEN ''
                ELSE COALESCE(
                    (
                        SELECT GROUP_CONCAT(CONCAT(it.id, '(', it.pname, ')') ORDER BY it.id SEPARATOR ', ')
                        FROM issuetype it
                        WHERE FIND_IN_SET(it.id, REPLACE(pt.PREPOPULATION_TYPES, ' ', '')) > 0
                    ),
                    pt.PREPOPULATION_TYPES
                )
            END AS issue_types_resolved
        FROM ao_bf4748_project_template pt
        JOIN project p ON p.id = pt.PROJECT_ID
        LEFT JOIN customfield cf ON pt.PREPOPULATION_FIELDS = CONCAT('customfield_', cf.id)
        {where_clause}
        ORDER BY p.pkey, pt.ID;
        """

        with conn.cursor() as cursor:
            log_progress(f"[DB] AO_BF4748_PROJECT_TEMPLATE 쿼리 실행 중 (대상 프로젝트: {len(params)}개)...")
            q_start = time.monotonic()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            log_progress(f"[DB] 쿼리 수신 완료: 총 {len(rows):,}개 템플릿 행 ({time.monotonic() - q_start:.2f}초)")

            log_progress(f"템플릿 레코드 변환 시작 (총 {len(rows):,}개)...")
            b_start = time.monotonic()
            step_r = max(1, min(100, len(rows) // 10))
            for idx, r in enumerate(rows, 1):
                records.append(
                    build_template_record(
                        {
                            "PROJECT_KEY": r["project_key"],
                            "PROJECT_NAME": r["project_name"],
                            "TEMPLATE_ID": r["template_id"],
                            "TEMPLATE_NAME": r["template_name"],
                            "DESCRIPTION": r["description"],
                            "BODY": r["content"],
                            "PREPOPULATION_FIELDS": r["fields_raw"],
                            "CUSTOM_FIELD_NAME": r["custom_field_name"],
                            "FIELD_NAME_RESOLVED": r.get("field_name_resolved"),
                            "PREPOPULATION_TYPES": r["issue_types_raw"],
                            "ISSUE_TYPES_RESOLVED": r.get("issue_types_resolved"),
                            "VISIBILITY_FIELDS": r["visibility_fields"],
                            "VISIBILITY_TYPES": r["visibility_types"],
                            "VISIBILITY_USER_GROUPS": r["visibility_user_groups"],
                        },
                        env_name=env_name,
                        base_jira_url=base_jira_url,
                        source_name="AO_BF4748_PROJECT_TEMPLATE",
                        issue_type_map=issue_type_map,
                        custom_field_map=custom_field_map,
                    )
                )
                if idx % step_r == 0 or idx == len(rows):
                    pct = idx / len(rows) * 100.0
                    log_progress(f"  └ 레코드 변환 진행: {idx:,}/{len(rows):,}개 ({pct:5.1f}%)")
            log_progress(f"템플릿 레코드 변환 완료: {len(records):,}개 ({time.monotonic() - b_start:.2f}초)")

    finally:
        conn.close()

    attach_content_and_adf(records)
    return records


def parse_html_table_dump(
    html_path: str | Path,
    env_name: str = "ops",
    issue_type_map: dict[str, str] | None = None,
    custom_field_map: dict[str, str] | None = None,
) -> list[dict]:
    """Parse template records from an HTML table dump (e.g. from step2_query_runner.py or DBeaver export).
    Supports BeautifulSoup with resilient regex fallback when bs4 is not installed.
    """
    p = Path(html_path)
    if not p.exists():
        raise FileNotFoundError(f"HTML 파일을 찾을 수 없습니다: {html_path}")

    raw_html = p.read_text(encoding="utf-8", errors="replace")
    base_jira_url = (
        os.getenv(f"JIRA_DC_{env_name.upper()}_URL")
        or os.getenv(f"{env_name.upper()}_JIRA_URL")
        or ""
    ).rstrip("/")

    token = (
        os.getenv(f"JIRA_DC_{env_name.upper()}_API_TOKEN")
        or os.getenv(f"{env_name.upper()}_JIRA_PASSWORD")
        or os.getenv(f"JIRA_DC_{env_name.upper()}_TOKEN")
        or ""
    )
    if issue_type_map is None:
        issue_type_map = load_issue_type_mappings(base_jira_url=base_jira_url, token=token)
    if custom_field_map is None:
        custom_field_map = load_custom_field_mappings(base_jira_url=base_jira_url, token=token)

    records = []

    log_progress(f"HTML 덤프 파일 읽기 완료 ({format_size(len(raw_html.encode('utf-8')))}). 테이블 행 파싱 중...")
    p_start = time.monotonic()

    # 1. BeautifulSoup parsing if available
    if BeautifulSoup:
        log_progress("  └ BeautifulSoup 엔진 사용 파싱...")
        soup = BeautifulSoup(raw_html, "html.parser")
        headers = []
        for th in soup.find_all("th"):
            txt = th.get_text(strip=True).upper()
            if txt and not th.find("pre") and not th.find("code"):
                headers.append(txt)

        rows = soup.find_all("tr")
        step_h = max(1, min(100, len(rows) // 10))
        for idx, tr in enumerate(rows, 1):
            tds = tr.find_all("td")
            if not tds:
                continue
            row = {}
            for i in range(min(len(headers), len(tds))):
                col_name = headers[i]
                if col_name in ("BODY", "CONTENT"):
                    content_val = tds[i].decode_contents().strip()
                    content_val = re.sub(r"<br\s*/?>\n?", "\n", content_val)
                    content_val = html.unescape(content_val)
                    row[col_name] = content_val
                else:
                    row[col_name] = tds[i].get_text(strip=True)

            if row:
                records.append(
                    build_template_record(
                        row,
                        env_name,
                        base_jira_url,
                        p.name,
                        issue_type_map=issue_type_map,
                        custom_field_map=custom_field_map,
                    )
                )
            if idx % step_h == 0 or idx == len(rows):
                pct = idx / len(rows) * 100.0
                log_progress(f"  └ 파싱 진행 중: {idx:,}/{len(rows):,}행 ({pct:5.1f}%)")
    else:
        # 2. Resilient standard library regex fallback (Zero external dependency)
        log_progress("  └ 정규식(Regex) 엔진 사용 파싱...")
        th_matches = re.findall(r"<th[^>]*>(.*?)</th>", raw_html, re.DOTALL | re.IGNORECASE)
        headers = [
            re.sub(r"<[^>]+>", "", th).strip().upper()
            for th in th_matches
            if th.strip() and "<pre" not in th.lower()
        ]

        tr_matches = re.findall(r"<tr[^>]*>(.*?)</tr>", raw_html, re.DOTALL | re.IGNORECASE)
        step_h = max(1, min(100, len(tr_matches) // 10))
        for idx, tr in enumerate(tr_matches, 1):
            td_matches = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.DOTALL | re.IGNORECASE)
            if not td_matches:
                continue
            row = {}
            for i in range(min(len(headers), len(td_matches))):
                col_name = headers[i]
                td_raw = td_matches[i]
                if col_name in ("BODY", "CONTENT"):
                    val = re.sub(r"<br\s*/?>\n?", "\n", td_raw)
                    val = html.unescape(val.strip())
                    row[col_name] = val
                else:
                    clean_txt = re.sub(r"<[^>]+>", "", td_raw)
                    clean_txt = html.unescape(clean_txt).strip()
                    row[col_name] = clean_txt
            if row:
                records.append(
                    build_template_record(
                        row,
                        env_name,
                        base_jira_url,
                        p.name,
                        issue_type_map=issue_type_map,
                        custom_field_map=custom_field_map,
                    )
                )
            if idx % step_h == 0 or idx == len(tr_matches):
                pct = idx / len(tr_matches) * 100.0
                log_progress(f"  └ 파싱 진행 중: {idx:,}/{len(tr_matches):,}행 ({pct:5.1f}%)")

    log_progress(f"HTML 파싱 완료: 총 {len(records):,}개 템플릿 추출 ({time.monotonic() - p_start:.2f}초)")
    attach_content_and_adf(records)
    return records


# ==============================================================================
# Confluence-Friendly Table Content Generation (8-Column Layout)
# Columns: # | 프로젝트 | 템플릿명 | 설명 | 적용 필드 | 적용 이슈 유형 | 템플릿 내용 | Jira 설정
# ==============================================================================

def generate_confluence_table_html(
    records: list[dict],
    title: str = "JEditor 템플릿 현황 리포트",
) -> str:
    """Generate a clean, self-contained HTML table specifically designed for copying and pasting
    directly into Confluence page editors (Atlassian Fabric and Classic editor).
    Excluded columns: 환경, 템플릿 ID, 공개 범위, Auto-fill.
    Included at former Auto-fill position: 템플릿 내용 (rendered template content).
    """
    rows = []
    for idx, r in enumerate(records, 1):
        pkey = html.escape(r.get("project") or "")
        pname = html.escape(r.get("project_name") or "")
        pname_sub = (
            f"<br/><span style=\"color:#6b778c;font-size:11px;\">{pname}</span>"
            if pname and pname != pkey
            else ""
        )

        tmpl_name = html.escape(r.get("name") or "")
        desc = html.escape(r.get("description") or "-")
        field = html.escape(r.get("fields_str") or "미지정 (필드 없음)")
        has_field = r.get("has_field", True)
        if has_field:
            field_badge = f'<span style="background-color:#deebff;color:#0747a6;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">{field}</span>'
        else:
            field_badge = f'<span style="background-color:#ffebe6;color:#de350b;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">{field}</span>'

        renderer_str = r.get("renderer_str") or r.get("renderer") or "-"
        if "jeditor" in renderer_str.lower():
            renderer_badge = f'<span style="background-color:#e3fcef;color:#006644;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">{html.escape(renderer_str)}</span>'
        elif renderer_str in ("-", "미지정", "확인 불가", "확인 불가 (Layout 없음)", "미확인"):
            renderer_badge = f'<span style="color:#6b778c;font-size:11px;">{html.escape(renderer_str)}</span>'
        else:
            renderer_badge = f'<span style="background-color:#fff0b3;color:#172b4d;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">⚠️ {html.escape(renderer_str)}</span>'

        itypes = html.escape(r.get("issue_types_str") or "미지정 (이슈 타입 없음)")
        has_itype = r.get("has_issue_type", True)
        if has_itype:
            itypes_badge = f'<span style="font-family:monospace;font-size:12px;color:#172b4d;">{itypes}</span>'
        else:
            itypes_badge = f'<span style="background-color:#ffebe6;color:#de350b;padding:2px 6px;border-radius:3px;font-weight:bold;font-size:11px;">{itypes}</span>'

        content_html = r.get("cleaned_content") or clean_template_content_html(r.get("code", ""))

        url = r.get("url") or "#"
        cloud_url = r.get("cloud_url") or ""
        cloud_fid = r.get("cloud_field_id") or ""

        link_parts = []
        if url and url != "#":
            link_parts.append(
                f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer" style="color:#0052cc;text-decoration:none;font-weight:bold;display:block;margin-bottom:3px;">DC 설정 ↗</a>'
            )
        if cloud_url:
            cloud_title = f"Cloud 기본값 설정 ({cloud_fid})" if cloud_fid else "Cloud 기본값 설정"
            link_parts.append(
                f'<a href="{html.escape(cloud_url)}" target="_blank" rel="noopener noreferrer" style="color:#00875a;text-decoration:none;font-weight:bold;display:block;" title="{html.escape(cloud_title)}">Cloud 설정 ↗</a>'
            )
        link_html = "".join(link_parts) if link_parts else "-"

        rows.append(f"""    <tr style="border-bottom:1px solid #dfe1e6;">
      <td style="border:1px solid #dfe1e6;padding:8px 10px;text-align:center;font-family:monospace;color:#6b778c;">{idx}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;"><strong>{pkey}</strong>{pname_sub}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;font-weight:bold;color:#172b4d;">{tmpl_name}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;color:#172b4d;">{desc}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">{field_badge}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">{renderer_badge}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;">{itypes_badge}</td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;vertical-align:top;color:#172b4d;">
        <div style="line-height:1.45;font-size:12.5px;">
          {content_html}
        </div>
      </td>
      <td style="border:1px solid #dfe1e6;padding:8px 10px;text-align:center;">{link_html}</td>
    </tr>""")

    tbody_content = "\n".join(rows) if rows else """<tr><td colspan="9" style="text-align:center;padding:24px;color:#6b778c;">조회된 JEditor 템플릿이 없습니다.</td></tr>"""

    return f"""<table class="confluenceTable" border="1" style="border-collapse:collapse;width:100%;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;font-size:13px;color:#172b4d;border:1px solid #dfe1e6;">
  <thead>
    <tr style="background-color:#f4f5f7;border-bottom:2px solid #dfe1e6;text-align:left;">
      <th style="border:1px solid #dfe1e6;padding:10px 8px;text-align:center;width:40px;background-color:#f4f5f7;font-weight:bold;">#</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:140px;background-color:#f4f5f7;font-weight:bold;">프로젝트</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:180px;background-color:#f4f5f7;font-weight:bold;">템플릿명</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:150px;background-color:#f4f5f7;font-weight:bold;">설명</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:130px;background-color:#f4f5f7;font-weight:bold;">적용 필드</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:120px;background-color:#f4f5f7;font-weight:bold;">렌더러</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;width:110px;background-color:#f4f5f7;font-weight:bold;">적용 이슈 유형</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:left;min-width:260px;background-color:#f4f5f7;font-weight:bold;">템플릿 내용</th>
      <th style="border:1px solid #dfe1e6;padding:10px;text-align:center;width:90px;background-color:#f4f5f7;font-weight:bold;">Jira 설정</th>
    </tr>
  </thead>
  <tbody>
{tbody_content}
  </tbody>
</table>"""


def generate_confluence_table_markdown(records: list[dict]) -> str:
    """Generate a clean GFM / Confluence-compatible Markdown table."""
    lines = [
        "| # | 프로젝트 | 템플릿명 | 설명 | 적용 필드 | 렌더러 | 적용 이슈 유형 | 템플릿 내용 | Jira 설정 |",
        "|:---:|:---|:---|:---|:---|:---|:---|:---|:---:|",
    ]
    for idx, r in enumerate(records, 1):
        pkey = r.get("project") or ""
        pname = r.get("project_name") or ""
        proj_cell = f"{pkey} ({pname})" if pname and pname != pkey else pkey

        tmpl_name = (r.get("name") or "").replace("|", "\\|")
        desc = (r.get("description") or "-").replace("|", "\\|").replace("\n", " ")
        field = (r.get("fields_str") or "미지정 (필드 없음)").replace("|", "\\|")
        if not r.get("has_field", True):
            field = f"⚠️ {field}"

        renderer_val = (r.get("renderer_str") or r.get("renderer") or "-").replace("|", "\\|")

        itypes = (r.get("issue_types_str") or "미지정 (이슈 타입 없음)").replace("|", "\\|")
        if not r.get("has_issue_type", True):
            itypes = f"⚠️ {itypes}"

        content = r.get("cleaned_content") or clean_template_content_html(r.get("code", ""))
        content_cell = content.replace("|", "\\|").replace("\r\n", "<br/>").replace("\n", "<br/>")

        url = r.get("url") or "#"
        cloud_url = r.get("cloud_url") or ""
        md_links = []
        if url and url != "#":
            md_links.append(f"[DC 설정]({url})")
        if cloud_url:
            md_links.append(f"[Cloud 설정]({cloud_url})")
        link_md = "<br/>".join(md_links) if md_links else "-"

        lines.append(
            f"| {idx} | {proj_cell} | {tmpl_name} | {desc} | {field} | {renderer_val} | {itypes} | {content_cell} | {link_md} |"
        )
    return "\n".join(lines)


from step5_report_templates import (
    load_adf_text_renderers,
    write_confluence_report,
    write_template_report,
)


def load_report_records(path: Path) -> list[dict]:
    """기존 보고서의 JSON만 읽는다. 내장 JavaScript는 실행하지 않는다."""
    text = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower() == '.json':
        records = json.loads(text)
    else:
        match = re.search(r'\b(?:const|let|var)\s+TEMPLATES_DATA\s*=\s*', text)
        if not match:
            raise ValueError('TEMPLATES_DATA가 있는 template_report.html 또는 Export JSON이 필요합니다.')
        records, _ = json.JSONDecoder().raw_decode(text[match.end():])
    if not isinstance(records, list):
        raise ValueError('기존 보고서 데이터는 레코드 배열이어야 합니다.')
    for record in records:
        if (not isinstance(record, dict) or not record.get('template_id') or not record.get('project')
                or not isinstance(record.get('code'), str)):
            raise ValueError('template_id·project·원본 code가 있는 보고서가 필요합니다.')
        # 원본 HTML에서 미리보기와 ADF만 재생성. 기존 대상 판정과 검증 근거는 유지.
        for key in ('cleaned_content', 'adf_doc', 'adf_json'):
            record.pop(key, None)
    return records


def main():
    start_time = time.time()
    parser = argparse.ArgumentParser(
        description="Fast SQL-based JEditor Template Extractor & Confluence-Ready Report Generator",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "input_file",
        nargs="?",
        default=None,
        help="입력 HTML 파일 경로 (생략 시 templates_output.html 자동 감지 또는 DB 직접 조회)",
    )
    parser.add_argument(
        "--input", "-i",
        type=str,
        default="",
        help="SQL 실행 결과 HTML 덤프 파일 경로 (예: templates_output.html 또는 ao_bf4748_project_template_*.html)\n"
             "지정하지 않으면 templates_output.html 자동 탐색 또는 MySQL DB에 직접 연결하여 쿼리합니다.",
    )
    parser.add_argument(
        "--project", "-p",
        type=str,
        default="",
        help="대상 프로젝트 키 지정 (쉼표 구분, 기본: 스크립트 상위 폴더의 projects.txt)",
    )
    parser.add_argument(
        "--env",
        choices=["ops", "stg"],
        default="ops",
        help="대상 Jira 환경 이름 (기본값: ops)",
    )
    parser.add_argument(
        "--all-templates",
        action="store_true",
        help="Autofill 설정 여부와 상관없이 모든 템플릿을 리포트에 포함합니다 (기본: 전체 포함)",
    )
    parser.add_argument(
        "--autofill-only",
        action="store_true",
        help="Prepopulation(Auto-fill) 설정이 활성화된 템플릿만 필터링하여 포함합니다.",
    )
    parser.add_argument(
        "--migration-only", "--target-only",
        action="store_true",
        help="적용 필드와 적용 이슈 타입이 모두 설정된 마이그레이션 대상 템플릿만 필터링하여 포함합니다.",
    )
    parser.add_argument(
        "--excluded-only",
        action="store_true",
        help="적용 필드 또는 이슈 타입이 미지정된 제외/미설정 대상 템플릿만 필터링하여 포함합니다.",
    )
    parser.add_argument(
        "--output", "-o",
        type=str,
        default=str(DEFAULT_OUTPUT_REPORT),
        help=f"출력 HTML 대시보드 보고서 경로 (기본값: {DEFAULT_OUTPUT_REPORT.name})",
    )
    parser.add_argument(
        "--confluence", "-c",
        type=str,
        default="",
        help=f"Confluence 전용 복사 보고서 경로 (기본값: <output_name>_confluence.html)",
    )
    parser.add_argument(
        "--issue-types-file", "--types-file",
        type=str,
        default="",
        help="이슈 타입 ID-이름 매핑 파일 경로 (JSON/CSV 형식, 기본: issue_types.json 자동 감지)",
    )
    parser.add_argument(
        "--issue-types-map", "--types-map",
        type=str,
        default="",
        help="이슈 타입 ID-이름 인라인 매핑 (예: '1=Bug,2=New Feature,10000=Epic')",
    )
    parser.add_argument(
        "--custom-fields-file", "--fields-file",
        type=str,
        default="",
        help="커스텀 필드 ID-이름 매핑 파일 경로 (JSON/CSV 형식, 기본: custom_fields.json 자동 감지)",
    )
    parser.add_argument(
        "--custom-fields-map", "--fields-map",
        type=str,
        default="",
        help="커스텀 필드 ID-이름 인라인 매핑 (예: 'customfield_10010=Release Notes, 10020=사양서')",
    )
    parser.add_argument(
        "--no-prompt",
        action="store_true",
        help="대화형 질문을 생략하고 인자 기본값으로 바로 실행합니다.",
    )
    parser.add_argument(
        "--cloud-url",
        type=str,
        default="",
        help="Jira Cloud 베이스 URL (예: https://hmg-mig-test-sandbox3.atlassian.net, 미지정 시 env 자동 로드)",
    )
    parser.add_argument(
        "--cloud-mapping-file",
        type=str,
        default="",
        help="Jira Classic 커스텀 필드 ID 매핑 파일 경로 (기본: id-mappings-jira-classic-customField.html)",
    )

    parser.add_argument('--default-values', type=Path, default=SCRIPT_DIR / 'default_values.json', help='run_default_values.py로 생성한 비교용 JSON')
    parser.add_argument('--jeditor-renderer-key', action='append', help='실제 JEditor renderer 키 (기본: jeditor-renderer, 반복 지정 가능)')
    parser.add_argument('--from-report', type=Path,
                        help='기존 template_report.html 또는 Export JSON으로 표시만 재생성 (DB·REST 조회 및 정책 재검증 생략)')
    args = parser.parse_args()

    if args.from_report:
        if args.input or args.input_file:
            parser.error('--from-report는 SQL 덤프 입력 옵션과 함께 사용할 수 없습니다.')
        if args.migration_only and args.excluded_only:
            parser.error('--migration-only와 --excluded-only는 함께 사용할 수 없습니다.')
        try:
            records = load_report_records(args.from_report)
            if args.project:
                projects = {key.strip().upper() for key in args.project.split(',') if key.strip()}
                if not projects or any(not re.fullmatch(r'[A-Z0-9_-]+', key) for key in projects):
                    raise ValueError('유효한 프로젝트 키를 지정하세요.')
                records = [record for record in records if record['project'].upper() in projects]
            if args.migration_only:
                records = [record for record in records if record.get('is_migration_target')]
            elif args.excluded_only:
                records = [record for record in records if not record.get('is_migration_target')]
            output = Path(args.output).resolve()
            companion = Path(args.confluence).resolve() if args.confluence else output.with_name(output.stem + '_confluence.html')
            if output == companion or companion == args.from_report.resolve():
                raise ValueError('Confluence 출력 경로는 입력 보고서 및 기본 출력 경로와 달라야 합니다.')
            if not records:
                raise ValueError('재생성할 레코드가 없습니다.')
            output.parent.mkdir(parents=True, exist_ok=True)
            companion.parent.mkdir(parents=True, exist_ok=True)
            log_progress(f'기존 보고서 {len(records):,}개 재생성 · DB·REST 조회 없음 · 기존 대상 판정 유지')
            write_template_report(records, report_path=output,
                                  filter_autofill=args.autofill_only and not args.all_templates,
                                  confluence_path=companion)
            return
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f'보고서 재생성 실패: {error}')

    if args.project:
        target_projects = list(dict.fromkeys(p.strip().upper() for p in args.project.split(",") if p.strip()))
        if not target_projects or any(not re.fullmatch(r"[A-Z0-9_-]+", p) for p in target_projects):
            parser.error("--project에 유효한 프로젝트 키를 지정하세요. 예: ATCU,BDD")
        project_source = "--project"
    else:
        try:
            target_projects = load_projects_list()
        except (OSError, UnicodeError) as error:
            parser.error(f"프로젝트 목록을 읽을 수 없습니다: {PROJECTS_FILE}: {error}")
        if not target_projects:
            parser.error(f"프로젝트 목록이 없거나 유효한 키가 없습니다: {PROJECTS_FILE}. 파일을 준비하거나 --project를 지정하세요.")
        project_source = str(PROJECTS_FILE)
    proj_preview = ', '.join(target_projects[:8]) + (f" 외 {len(target_projects)-8}개" if len(target_projects) > 8 else "")
    log_progress(f"🎯 대상 프로젝트 ({project_source}, 총 {len(target_projects):,}개): {proj_preview}")

    print("\n" + "=" * 65)
    print("🐘 JEditor Template SQL Extractor & Confluence Reporter")
    print("=" * 65)

    base_jira_url = (
        os.getenv(f"JIRA_DC_{args.env.upper()}_URL")
        or os.getenv(f"{args.env.upper()}_JIRA_URL")
        or ""
    ).rstrip("/")
    token = (
        os.getenv(f"JIRA_DC_{args.env.upper()}_API_TOKEN")
        or os.getenv(f"{args.env.upper()}_JIRA_PASSWORD")
        or os.getenv(f"JIRA_DC_{args.env.upper()}_TOKEN")
        or ""
    )
    issue_type_map = load_issue_type_mappings(
        custom_file=args.issue_types_file,
        custom_map_str=args.issue_types_map,
        base_jira_url=base_jira_url,
        token=token,
    )
    custom_field_map = load_custom_field_mappings(
        custom_file=args.custom_fields_file,
        custom_map_str=args.custom_fields_map,
        base_jira_url=base_jira_url,
        token=token,
    )
    log_progress(f"🔍 메타데이터 매핑 준비 완료 (이슈 타입: {len(issue_type_map):,}개, 커스텀 필드: {len(custom_field_map):,}개)")

    # 1. Determine Input Mode
    if not args.input and getattr(args, "input_file", None):
        args.input = args.input_file

    records: list[dict] = []
    output_path = Path(args.output).resolve()
    confluence_path = Path(args.confluence).resolve() if args.confluence else output_path.parent / f"{output_path.stem}_confluence.html"

    # Check for HTML dump candidates if not specified
    if not args.input:
        candidates = [
            SCRIPT_DIR / "templates_output.html",
            Path("templates_output.html"),
        ]
        for cand in candidates:
            if cand.exists() and (not os.getenv("JIRA_DB_HOST") or cand.name == "templates_output.html"):
                log_progress(f"💡 템플릿 HTML 덤프 파일이 자동 감지되었습니다: {cand}")
                args.input = str(cand)
                break

    if args.input:
        input_file = Path(args.input).resolve()
        log_progress(f"📂 [HTML 파일 덤프 모드] '{input_file.name}' 파싱 시작...")
        records = parse_html_table_dump(
            input_file,
            env_name=args.env,
            issue_type_map=issue_type_map,
            custom_field_map=custom_field_map,
        )
        if target_projects:
            records = [
                r for r in records
                if r["project"] in target_projects
                or r["project"].replace("PROJ_", "") in target_projects
            ]
            log_progress(f"🎯 대상 프로젝트 필터 적용: {len(records):,}개 템플릿 매칭")
    else:
        db_config = get_db_config()
        if not db_config["host"] or not db_config["user"] or not db_config["database"]:
            print("\n[ERROR] DB 접속 정보가 env 파일에 설정되어 있지 않습니다.")
            print("다음 키를 env 파일에 설정하거나, --input <HTML덤프파일> 옵션을 사용하세요:")
            print("  JIRA_DB_HOST, JIRA_DB_PORT, JIRA_DB_USER, JIRA_DB_PASSWORD, JIRA_DB_NAME\n")
            print(f"참고: step2_query_runner.py로 '{DEFAULT_SQL_FILE.name}'을 실행하여 생성된 HTML 파일을 사용할 수도 있습니다.")
            sys.exit(1)

        log_progress("🚀 [MySQL 직접 쿼리 모드] AO_BF4748_PROJECT_TEMPLATE 테이블 조회 시작...")
        records = fetch_templates_from_db(
            db_config,
            target_projects=target_projects,
            env_name=args.env,
            issue_type_map=issue_type_map,
            custom_field_map=custom_field_map,
        )

    if not records:
        print("\n⚠️ 조회된 JEditor 템플릿 데이터가 없습니다.")
        sys.exit(0)

    # Jira Cloud 커스텀 필드 ID 및 기본값 설정 링크 매핑
    cloud_field_map, cloud_mapping_src = load_cloud_field_mapping(
        mapping_path=args.cloud_mapping_file or None
    )
    cloud_urls = load_cloud_env_urls()
    attach_cloud_settings(
        records,
        cloud_field_map=cloud_field_map,
        cloud_urls=cloud_urls,
        env_name=args.env,
        cloud_url_override=args.cloud_url,
    )
    mapped_cloud_n = sum(1 for r in records if r.get("cloud_url"))
    log_progress(
        f"☁️ Jira Cloud 커스텀 필드 매핑 완료: {mapped_cloud_n:,}/{len(records):,}개 매핑됨 "
        f"(매핑 소스: {Path(cloud_mapping_src).name if cloud_mapping_src else '기본/없음'})"
    )

    # 2. 메모리 최적화: 템플릿에 실제 존재하는 대상 프로젝트만 선별하여 스냅샷 스트리밍 로드
    eval_projects = list(dict.fromkeys(r["project"] for r in records if r.get("project")))
    log_progress(f"📋 기본값 스냅샷 스트리밍 로드 중: {args.default_values.name} (대상 프로젝트 {len(eval_projects):,}개 필터링 및 메모리 경량화 적용)")
    try:
        default_snapshot = load_snapshot(
            args.default_values,
            args.env,
            get_db_config(),
            target_projects=eval_projects,
            slim=True,
            progress=log_progress,
        )
    except (OSError, ValueError, KeyError) as error:
        parser.error(f'기본값 우선 검증 준비 실패: {error}. run_default_values.py를 먼저 실행하세요.')

    defaults_count = len(default_snapshot.get('defaults', [])) if isinstance(default_snapshot, dict) else 0
    scanned_count = default_snapshot.get('defaults_scanned_count', defaults_count)
    projects_count = len(default_snapshot.get('checked_projects', [])) if isinstance(default_snapshot, dict) else 0
    log_progress(f"  └ 기본값 스냅샷 로드 완료: {defaults_count:,}개 기본값 항목 (전체 {scanned_count:,}개 중 대상 선별, 조사 프로젝트 {projects_count:,}개)")
    if (default_snapshot.get('create_screen_inventory_version') != 3
            or not isinstance(default_snapshot.get('create_screen_items'), list)
            or not isinstance(default_snapshot.get('create_screen_checked_projects'), list)):
        parser.error('Create 화면 검증용 스냅샷이 없습니다. 최신 run_default_values.py에서 DB 신규 조회를 실행하세요.')
    log_progress(f"  └ DC Create 화면 배치 {len(default_snapshot['create_screen_items']):,}행 로드 (Cloud 화면은 별도 확인)")
    policy = Policy(default_snapshot, args.jeditor_renderer_key or ('jeditor-renderer',))

    log_progress(f"⚖️ 마이그레이션 정책 및 기본값·DC Create 화면·Renderer 검증 시작 (총 {len(records):,}개)...")
    policy.apply(records, progress=log_progress)
    target_cnt = sum(1 for r in records if r.get("is_migration_target", False))
    log_progress(f"  └ 정책 검증 완료: 대상 {target_cnt:,}개 / 제외 {len(records) - target_cnt:,}개")

    # 리포트 생성 전 대용량 스냅샷 임시 객체 메모리 해제
    del default_snapshot
    import gc
    gc.collect()

    # Apply migration-only or excluded-only filter if requested via CLI
    if args.migration_only:
        records = [r for r in records if r.get("is_migration_target", False)]
        log_progress(f"🎯 [--migration-only 적용] 총 {len(records):,}개의 마이그레이션 대상 템플릿만 추출합니다.")
    elif args.excluded_only:
        records = [r for r in records if not r.get("is_migration_target", False)]
        log_progress(f"⚠️ [--excluded-only 적용] 총 {len(records):,}개의 미설정/제외 대상 템플릿만 추출합니다.")

    if not records:
        print("\n⚠️ 필터 조건에 부합하는 JEditor 템플릿이 없습니다.")
        sys.exit(0)

    # 2. Generate Dashboard Report & Confluence Report
    log_progress("📝 최종 리포트 파일 생성 단계 진입...")
    filter_autofill = args.autofill_only
    write_template_report(
        records,
        report_path=output_path,
        filter_autofill=filter_autofill,
        confluence_path=confluence_path,
    )

    # 3. Print Summary & Duration
    elapsed = time.time() - start_time
    projects_with_tmpl = len({r["project"] for r in records})
    target_count = sum(1 for r in records if r.get("is_migration_target", False))
    excluded_count = len(records) - target_count

    cloud_mapped_count = sum(1 for r in records if r.get("cloud_url"))

    print("\n" + "=" * 65)
    print("🎉 [완료] JEditor 템플릿 SQL 추출 및 Confluence 리포트 생성 완료!")
    print(f"  • 총 템플릿 수         : {len(records):,}개")
    print(f"  • 🎯 마이그레이션 대상 : {target_count:,}개 (설정·기본값 우선·Renderer 검증 통과)")
    print(f"  • ⚠️ 제외/미설정 대상  : {excluded_count:,}개 (검증 제외 또는 검토 필요)")
    print(f"  • ☁️ Cloud 설정 링크   : {cloud_mapped_count:,}개 커스텀 필드 매핑 완료")
    print(f"  • 템플릿 보유 프로젝트 : {projects_with_tmpl:,}개")
    print(f"  • 대시보드 리포트 파일 : {output_path}")
    print(f"  • Confluence 복사 파일 : {confluence_path}")
    print(f"  • ⏱️  총 실행 소요 시간  : {format_duration(elapsed)}")
    print("  • 💡 Tip: 대시보드를 브라우저에서 열고 [📋 Confluence 표 복사] 버튼을 누르면")
    print("           템플릿 본문 내용이 포함된 표를 Confluence에 즉시 붙여넣기(Ctrl+V)할 수 있습니다!")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    main()
