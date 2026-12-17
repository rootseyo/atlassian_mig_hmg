"""Unified environment configuration and SSL helpers for BigGantt migration."""

from __future__ import annotations
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(next(_p for _p in _Path(__file__).resolve().parents if (_p / "env.py").is_file())))
import env as _env  # noqa: E402  접속 정보는 루트 .env 하나 (env.py 가 os.environ 에 올림)

import os
from pathlib import Path
from typing import Dict, Optional, Tuple, Union

import urllib3

PROJECT_ROOT = Path(__file__).resolve().parent
ENV_FILE = _env.env_file_path()  # 루트 .env
PROJECTS_FILE = (PROJECT_ROOT.parent.parent / "data" / "projects.txt").resolve()


def bool_env(
    name: str,
    default: bool = False,
    values: Optional[Dict[str, Optional[str]]] = None,
) -> bool:
    """Parse a boolean environment variable from a mapping or os.environ."""
    raw = values.get(name) if values is not None else os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def load_env_values(env_path: Optional[Union[str, Path]] = None, required: bool = True) -> Dict[str, Optional[str]]:
    """Read key-value pairs from the repo root .env without mutating os.environ."""
    path = Path(env_path).resolve() if env_path else ENV_FILE
    if not path.is_file():
        if required:
            raise FileNotFoundError(f"Environment file not found: {path}")
        return {}
    return dict(_env.file_values(path))


def load_env_into_environ(env_path: Optional[Union[str, Path]] = None, required: bool = True) -> Path:
    """Load the repo root .env into os.environ (env.py)."""
    path = Path(env_path).resolve() if env_path else ENV_FILE
    if not path.is_file():
        if required:
            raise FileNotFoundError(f"Environment file not found: {path}")
        return path
    _env.load_file(path)
    return path


def get_ssl_verify(
    env_var: str = "JIRA_SSL_VERIFY",
    default: bool = False,
    values: Optional[Dict[str, Optional[str]]] = None,
) -> Tuple[Union[bool, str], Optional[str]]:
    """
    Resolve requests `verify` parameter from JIRA_CA_BUNDLE / JIRA_SSL_VERIFY.
    Returns (verify_param, ca_bundle_path).
    Disables urllib3 InsecureRequestWarning when verification is disabled.
    """
    ca_bundle = (values.get("JIRA_CA_BUNDLE") if values is not None else os.getenv("JIRA_CA_BUNDLE")) or None
    if ca_bundle:
        return ca_bundle, ca_bundle

    verify_bool = bool_env(env_var, default=default, values=values)
    if not verify_bool:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return verify_bool, None


def get_dc_config(env_name: str, values: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Optional[str]]:
    """Return Data Center URL and tokens for STG or OPS."""
    env = env_name.upper().strip()
    prefix = "JIRA_DC_OPS" if env == "OPS" else "JIRA_DC_STG"
    getter = (lambda k: values.get(k)) if values is not None else os.getenv
    return {
        "env": "OPS" if env == "OPS" else "STG",
        "url_key": f"{prefix}_URL",
        "jira_token_key": f"{prefix}_API_TOKEN",
        "biggantt_token_key": f"{prefix}_BIGGANTT_API_TOKEN",
        "base_url": getter(f"{prefix}_URL"),
        "jira_token": getter(f"{prefix}_API_TOKEN"),
        "biggantt_token": getter(f"{prefix}_BIGGANTT_API_TOKEN"),
    }


def get_cloud_config(env_name: str, values: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Optional[str]]:
    """Return Jira Cloud URL, credentials, and BigGantt Cloud token for SANDBOX or OPS."""
    env = env_name.upper().strip()
    is_ops = env in ("OPS", "PROD")
    prefix = "JIRA_CLOUD_OPS" if is_ops else "JIRA_CLOUD_SANDBOX"
    bg_key = "JIRA_BIGGANTT_OPS_API_TOKEN" if is_ops else "JIRA_BIGGANTT_SANDBOX_API_TOKEN"
    getter = (lambda k: values.get(k)) if values is not None else os.getenv
    return {
        "env": "OPS" if is_ops else "SANDBOX",
        "label": "Production/Operations (OPS)" if is_ops else "Sandbox (SANDBOX)",
        "base_url": getter(f"{prefix}_URL"),
        "admin_email": getter(f"{prefix}_ADMIN_EMAIL"),
        "api_token": getter(f"{prefix}_API_TOKEN"),
        "biggantt_token": getter(bg_key) or getter("JIRA_BIGGANTT_API_TOKEN"),
        "biggantt_token_key": bg_key,
        "biggantt_base_url": (
            getter(f"{prefix}_BIGGANTT_BASE_URL")
            or getter("JIRA_CLOUD_BIGGANTT_BASE_URL")
        ),
    }
