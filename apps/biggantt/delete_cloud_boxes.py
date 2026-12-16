#!/usr/bin/env python3
"""Jira Cloud BigGantt Box cleanup / rollback utility."""

from __future__ import annotations

import argparse
import sys
import time
from typing import Dict, List, Optional

import requests

from common_config import ENV_FILE, get_cloud_config, get_ssl_verify, load_env_values
from common_http_client import create_retry_session

CLOUD_API_BASE = "https://api.bigpicture.one/public/biggantt/rest/public/ppm"


def select_environment(cli_env: Optional[str], env_values: Dict[str, Optional[str]]) -> str:
    if cli_env:
        return "OPS" if cli_env.upper().strip() in ("OPS", "PROD", "2") else "SANDBOX"

    sandbox_url = env_values.get("JIRA_CLOUD_SANDBOX_URL") or "Not configured"
    ops_url = env_values.get("JIRA_CLOUD_OPS_URL") or "Not configured"

    print("\nSelect Target Cloud Environment:")
    print(f"1. Sandbox (SANDBOX) - {sandbox_url}")
    print(f"2. Production/Operations (OPS) - {ops_url}")
    choice = input("Enter choice (1/2, default 1): ").strip()
    return "OPS" if choice == "2" else "SANDBOX"


def get_cloud_headers(token: str) -> Dict[str, str]:
    return {
        "accept": "application/json",
        "Authorization": f"APIToken {token}",
        "Content-Type": "application/json",
    }


def _extract_top_level_box_ids(data: dict) -> List[str]:
    cargo = data.get("cargo")
    root_node = cargo if cargo is not None else data
    children = root_node.get("boxChildren", []) or []
    box_ids: List[str] = []
    for child in children:
        if isinstance(child, dict):
            b_id = child.get("boxId")
        elif isinstance(child, (str, int)):
            b_id = str(child)
        else:
            b_id = None
        if b_id:
            box_ids.append(str(b_id))
    return box_ids


def get_all_box_ids(session: requests.Session, headers: Dict[str, str], max_retries: int = 5) -> List[str]:
    url = f"{CLOUD_API_BASE.rstrip('/')}/box/box-hierarchy"
    print(f"\nFetching hierarchy from URL: {url}")
    for attempt in range(max_retries):
        try:
            resp = session.get(url, headers=headers, timeout=30)
            if resp.status_code == 200:
                return _extract_top_level_box_ids(resp.json())
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                wait_time = int(retry_after) if retry_after and retry_after.isdigit() else (attempt + 1) * 3
                print(
                    f"[429 Too Many Requests] Retrying hierarchy fetch in {wait_time}s... "
                    f"(Attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(wait_time)
            else:
                print(f"Failed to fetch hierarchy: {resp.status_code} - {resp.text}")
                break
        except Exception as exc:
            print(f"Exception during hierarchy fetch: {exc}")
            if attempt < max_retries - 1:
                time.sleep(2)
                continue
            break
    return []


def delete_boxes(
    session: requests.Session,
    headers: Dict[str, str],
    box_ids: List[str],
    max_retries: int = 5,
) -> None:
    if not box_ids:
        print("No boxes to delete.")
        return

    print(f"\nDeleting {len(box_ids)} top-level boxes one by one...")
    for b_id in box_ids:
        url = f"{CLOUD_API_BASE.rstrip('/')}/box/boxes?boxIds={b_id}"
        print(f"Deleting box {b_id} (URL: {url})...", end=" ")

        for attempt in range(max_retries):
            time.sleep(0.5)
            try:
                resp = session.delete(url, headers=headers, timeout=30)
                if resp.status_code in (200, 204):
                    print("SUCCESS")
                    break
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    wait_time = int(retry_after) if retry_after and retry_after.isdigit() else (attempt + 1) * 3
                    print(
                        f"\n[429 Too Many Requests] Retrying delete in {wait_time}s... "
                        f"(Attempt {attempt + 1}/{max_retries})"
                    )
                    time.sleep(wait_time)
                else:
                    print(f"FAILED ({resp.status_code} - {resp.text})")
                    break
            except Exception as exc:
                print(f"EXCEPTION: {exc}")
                if attempt < max_retries - 1:
                    time.sleep(2)
                    continue
                break


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Delete top-level BigGantt boxes in Jira Cloud.")
    parser.add_argument("--env", choices=["sandbox", "ops"], help="Target Cloud environment (sandbox or ops)")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    print("--- Jira Cloud BigGantt Box Cleanup Tool ---")

    try:
        env_values = load_env_values(required=True)
    except FileNotFoundError as exc:
        print(f"Error: {exc}")
        return 1
    print(f"Loaded environment variables from '{ENV_FILE}'.")

    selected_env = select_environment(args.env, env_values)
    cloud_cfg = get_cloud_config(selected_env, values=env_values)
    token = cloud_cfg["biggantt_token"]
    if not token:
        print(f"Error: Missing {cloud_cfg['biggantt_token_key']} (or JIRA_BIGGANTT_API_TOKEN) in env file.")
        return 1

    verify, _ = get_ssl_verify("BIGPICTURE_SSL_VERIFY", default=False, values=env_values)
    session = create_retry_session(total=3, backoff_factor=1.5, timeout=30, verify=verify)
    headers = get_cloud_headers(token)

    print(f"Target Environment: {cloud_cfg['label']}")
    box_ids = get_all_box_ids(session, headers)
    if not box_ids:
        print("No boxes found to delete (excluding ROOT).")
        return 0

    print(f"\nFound {len(box_ids)} boxes to delete:")
    for b_id in box_ids:
        print(f" - {b_id}")

    confirm1 = input(f"\nAre you sure you want to delete these {len(box_ids)} boxes? (y/n): ")
    if confirm1.lower() != "y":
        print("Cleanup cancelled.")
        return 0

    print("\nWARNING: This action is permanent and will delete all data within these boxes in Jira Cloud.")
    confirm2 = input("Final confirmation - Type 'DELETE' to proceed: ")
    if confirm2 == "DELETE":
        delete_boxes(session, headers, box_ids)
    else:
        print("Cleanup cancelled (Confirmation text mismatch).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
