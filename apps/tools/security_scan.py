#!/usr/bin/env python3
"""
Cross-platform Security & Privacy Scanner (macOS / Windows)
- 현대자동차(HMC) 관련 고객정보 및 개인정보(PII) 노출 점검
- API Key, 토큰, 비밀번호, Private Key 등 민감정보 노출 점검
- Python 3 표준 라이브러리만 사용하여 macOS / Windows 환경에서 별도 설치 없이 실행 가능
"""

import argparse
import csv
import ctypes
import datetime
import hashlib
import html
import json
import os
import platform
import re
import string
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Pattern, Set, Tuple

# ==============================================================================
# 기본 설정 및 제외 대상
# ==============================================================================

DEFAULT_EXCLUDE_DIRS = {
    ".git",
    ".svn",
    ".hg",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "env",
    ".idea",
    ".vscode",
    "dist",
    "build",
    "target",
    ".pytest_cache",
    ".mypy_cache",
}

# 전체 디스크(--full-disk) 검사 시 OS 시스템/가상/캐시 영역 제외 목록
FULL_DISK_EXCLUDE_NAMES = {
    ".Spotlight-V100",
    ".fseventsd",
    ".Trashes",
    ".TemporaryItems",
    ".DocumentRevisions-V100",
    "$Recycle.Bin",
    "System Volume Information",
    "Caches",
    "Cache",
}

MAC_EXCLUDE_PREFIXES = (
    "/System",
    "/dev",
    "/Volumes",
    "/cores",
    "/private/var/vm",
    "/private/var/folders",
    "/private/var/db",
    "/bin",
    "/sbin",
    "/usr/bin",
    "/usr/sbin",
    "/usr/lib",
    "/usr/libexec",
    "/usr/share",
)

WIN_EXCLUDE_TOP_DIRS = {
    "windows",
    "program files",
    "program files (x86)",
    "recovery",
    "perflogs",
    "msocache",
}

LINUX_EXCLUDE_PREFIXES = (
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/snap",
    "/mnt",
    "/media",
)

BINARY_EXTENSIONS = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib",
    ".dmg", ".pkg", ".msi", ".app", ".deb", ".rpm",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg", ".tiff",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv", ".flv",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".pyc", ".pyo", ".class", ".jar", ".war",
    ".sqlite", ".db", ".mdb",
}

SENSITIVE_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "credentials.json",
    "service_account.json",
    "id_rsa",
    "id_ed25519",
    "auth.py",
}

SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}

ENCODINGS_TO_TRY = ("utf-8-sig", "utf-8", "cp949", "euc-kr", "latin-1")

PLACEHOLDER_KEYWORDS = (
    "example",
    "sample",
    "placeholder",
    "your_",
    "your-",
    "changeme",
    "replace_me",
    "dummy",
    "test_token",
    "xxxx",
    "****",
)


@dataclass
class Rule:
    rule_id: str
    category: str       # API_KEY_EXPOSURE | HMC_CUSTOMER_INFO | PII_EXPOSURE
    severity: str       # CRITICAL | HIGH | MEDIUM | LOW | INFO
    title: str
    pattern: Pattern[str]
    description: str
    require_context: Optional[Pattern[str]] = None
    filter_placeholder: bool = False


@dataclass
class Finding:
    severity: str
    category: str
    rule_id: str
    title: str
    file_path: str
    line_number: int
    masked_match: str
    masked_snippet: str
    description: str


def build_rules(mode: str = "all") -> List[Rule]:
    """점검 규칙 목록을 생성합니다."""
    secret_rules: List[Rule] = [
        Rule(
            rule_id="SEC-001",
            category="API_KEY_EXPOSURE",
            severity="CRITICAL",
            title="Atlassian API Token",
            pattern=re.compile(r"ATATT3x[A-Za-z0-9_\-=]{20,}"),
            description="Atlassian Cloud API 토큰이 코드 또는 설정에 하드코딩되어 있습니다.",
        ),
        Rule(
            rule_id="SEC-002",
            category="API_KEY_EXPOSURE",
            severity="CRITICAL",
            title="AWS Access Key ID",
            pattern=re.compile(r"\b(?:AKIA|ASIA|AROA|AIDA)[0-9A-Z]{16}\b"),
            description="AWS Access Key ID가 노출되어 있습니다.",
        ),
        Rule(
            rule_id="SEC-003",
            category="API_KEY_EXPOSURE",
            severity="CRITICAL",
            title="Google / GCP API Key",
            pattern=re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"),
            description="Google Cloud / Firebase API Key가 노출되어 있습니다.",
        ),
        Rule(
            rule_id="SEC-004",
            category="API_KEY_EXPOSURE",
            severity="CRITICAL",
            title="GitHub Personal Access Token",
            pattern=re.compile(
                r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}\b"
            ),
            description="GitHub 액세스 토큰이 노출되어 있습니다.",
        ),
        Rule(
            rule_id="SEC-005",
            category="API_KEY_EXPOSURE",
            severity="CRITICAL",
            title="Slack Token",
            pattern=re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b"),
            description="Slack API 토큰이 노출되어 있습니다.",
        ),
        Rule(
            rule_id="SEC-006",
            category="API_KEY_EXPOSURE",
            severity="CRITICAL",
            title="Private Key Block",
            pattern=re.compile(
                r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
            ),
            description="개인키(Private Key) 블록이 포함되어 있습니다.",
        ),
        Rule(
            rule_id="SEC-007",
            category="API_KEY_EXPOSURE",
            severity="HIGH",
            title="Hardcoded Authorization Header",
            pattern=re.compile(
                r"""(?:Authorization|Bearer|Basic)\s*[:=]\s*["']?(?:Bearer|Basic)\s+[A-Za-z0-9+/=._\-]{16,}["']?""",
                re.IGNORECASE,
            ),
            description="하드코딩된 인증 헤더(Bearer/Basic)가 발견되었습니다.",
            filter_placeholder=True,
        ),
        Rule(
            rule_id="SEC-008",
            category="API_KEY_EXPOSURE",
            severity="HIGH",
            title="Hardcoded Secret / API Key / Password",
            pattern=re.compile(
                r"""(?:api[_-]?key|apikey|api[_-]?token|access[_-]?token|secret[_-]?key|client[_-]?secret|auth[_-]?token|jira[_-]?token|conf[_-]?token|password|passwd|pwd)\s*[:=]\s*["']([^"'\s]{8,})["']""",
                re.IGNORECASE,
            ),
            description="API 키, 토큰 또는 비밀번호가 문자열 리터럴로 하드코딩되어 있습니다.",
            filter_placeholder=True,
        ),
    ]

    hmc_rules: List[Rule] = [
        Rule(
            rule_id="HMC-001",
            category="HMC_CUSTOMER_INFO",
            severity="HIGH",
            title="Hyundai / Group Domain Email",
            pattern=re.compile(
                r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)*(?:hyundai|hmc|kia|hyundai-autoever|autoever)[A-Za-z0-9.-]*\.[A-Za-z]{2,}",
                re.IGNORECASE,
            ),
            description="현대자동차 및 관계사 도메인 이메일 주소가 포함되어 있습니다.",
        ),
        Rule(
            rule_id="HMC-002",
            category="HMC_CUSTOMER_INFO",
            severity="MEDIUM",
            title="Hyundai Motor Keyword / Domain",
            pattern=re.compile(
                r"현대자동차|현대차|Hyundai\s*Motor|\bHMC\b|hmc\.co\.kr|hyundai\.com|hyundai-autoever\.com",
                re.IGNORECASE,
            ),
            description="현대자동차 관련 키워드 또는 내부 도메인 언급이 발견되었습니다.",
        ),
        Rule(
            rule_id="PII-001",
            category="PII_EXPOSURE",
            severity="CRITICAL",
            title="Korean Resident Registration Number (주민등록번호)",
            pattern=re.compile(
                r"\b\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[-\s]?[1-4]\d{6}\b"
            ),
            description="주민등록번호 형식의 민감 개인정보가 발견되었습니다.",
        ),
        Rule(
            rule_id="PII-002",
            category="PII_EXPOSURE",
            severity="HIGH",
            title="Korean Mobile Phone Number (휴대전화번호)",
            pattern=re.compile(r"\b01[016789][-\s]?\d{3,4}[-\s]?\d{4}\b"),
            description="휴대전화번호 형식의 개인정보가 발견되었습니다.",
        ),
        Rule(
            rule_id="PII-003",
            category="PII_EXPOSURE",
            severity="HIGH",
            title="Korean Vehicle License Plate (차량번호)",
            pattern=re.compile(r"\b\d{2,3}[가-힣]\s?\d{4}\b"),
            description="한국 자동차 번호판 형식의 데이터가 발견되었습니다.",
        ),
        Rule(
            rule_id="PII-004",
            category="PII_EXPOSURE",
            severity="HIGH",
            title="Vehicle Identification Number (차대번호 VIN)",
            pattern=re.compile(r"\b(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])(?=[A-HJ-NPR-Z0-9]*\d)[A-HJ-NPR-Z0-9]{17}\b"),
            require_context=re.compile(
                r"차대|VIN|차량|현대|HMC|hyundai|chassis", re.IGNORECASE
            ),
            description="차대번호(VIN, 17자리) 형식과 차량/현대자동차 컨텍스트가 함께 발견되었습니다.",
        ),
        Rule(
            rule_id="PII-005",
            category="HMC_CUSTOMER_INFO",
            severity="MEDIUM",
            title="Customer Info Column / Keyword (고객정보 키워드)",
            pattern=re.compile(
                r"(?:고객명|고객번호|고객정보|고객연락처|차주명|차대번호|주민번호|customer_name|customer_id|customer_phone|customer_email)",
                re.IGNORECASE,
            ),
            description="고객정보 관련 필드명 또는 키워드가 발견되었습니다.",
        ),
    ]

    if mode == "secrets":
        return secret_rules
    if mode == "hmc":
        return hmc_rules
    return secret_rules + hmc_rules


def mask_value(value: str) -> str:
    """민감정보 원문이 리포트에 그대로 남지 않도록 마스킹 처리합니다."""
    clean = value.strip()
    length = len(clean)
    if length <= 4:
        return "*" * length
    if length <= 8:
        return clean[:2] + "*" * (length - 2)
    return f"{clean[:4]}{'*' * min(8, length - 8)}{clean[-4:]}"


def is_placeholder(text: str) -> bool:
    """예시/플레이스홀더 문자열이나 환경변수 참조인지 판별합니다."""
    lowered = text.lower()
    if any(kw in lowered for kw in PLACEHOLDER_KEYWORDS):
        return True
    if lowered.startswith("<") and lowered.endswith(">"):
        return True
    if "${" in text or "{{" in text:
        return True
    return False


def is_binary_file(file_path: Path) -> bool:
    """확장자 및 널 바이트 검사를 통해 바이너리 파일 여부를 판별합니다."""
    if file_path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    try:
        with file_path.open("rb") as f:
            chunk = f.read(4096)
            if b"\x00" in chunk:
                return True
    except OSError:
        return True
    return False


def compute_file_sha256(file_path: Path) -> str:
    """대용량 파일도 메모리 부담 없이 64KB 청크 단위로 SHA-256 해시를 계산합니다."""
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_payload_sha256(meta: Dict[str, object], findings: List[Dict[str, object]]) -> str:
    """리포트 메타데이터(report_sha256 제외)와 탐지 결과의 정규화 JSON SHA-256 해시를 계산합니다."""
    clean_meta = {k: v for k, v in meta.items() if k != "report_sha256"}
    canonical = json.dumps(
        {"metadata": clean_meta, "findings": findings},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def get_full_disk_roots() -> List[Path]:
    """OS별 전체 디스크 루트 경로 목록을 반환합니다."""
    system = platform.system()
    if system == "Windows":
        roots: List[Path] = []
        drive_fixed = 3
        drive_removable = 2
        for letter in string.ascii_uppercase:
            drive_path = f"{letter}:\\"
            if not os.path.exists(drive_path):
                continue
            try:
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(drive_path)
                if drive_type in (drive_fixed, drive_removable):
                    roots.append(Path(drive_path))
            except Exception:
                roots.append(Path(drive_path))
        return roots or [Path("C:\\")]
    return [Path("/")]


def is_excluded_system_path(dir_path: Path, system: str) -> bool:
    """전체 디스크 스캔 시 OS 시스템/가상 경로 여부를 판별합니다."""
    if dir_path.name in FULL_DISK_EXCLUDE_NAMES:
        return True

    path_str = str(dir_path)
    if system == "Darwin":
        return any(path_str == p or path_str.startswith(p + "/") for p in MAC_EXCLUDE_PREFIXES)
    if system == "Windows":
        parts = dir_path.parts
        # 드라이브 루트 바로 아래 시스템 폴더 제외 (예: C:\Windows)
        if len(parts) >= 2 and parts[1].lower() in WIN_EXCLUDE_TOP_DIRS:
            return True
        lowered = path_str.lower()
        if "\\appdata\\local\\temp" in lowered or "\\appdata\\local\\microsoft\\windows" in lowered:
            return True
        return False
    return any(path_str == p or path_str.startswith(p + "/") for p in LINUX_EXCLUDE_PREFIXES)


def iter_target_files(
    targets: List[Path],
    exclude_dirs: Set[str],
    max_size_bytes: int,
    include_exts: Optional[Set[str]],
    self_path: Path,
    stats: Dict[str, int],
    full_disk: bool = False,
    include_system: bool = False,
) -> Iterator[Path]:
    """점검 대상 파일을 스트리밍(제너레이터) 방식으로 반환하여 전체 디스크 스캔 시 메모리 누적을 방지합니다."""
    system = platform.system()

    def on_walk_error(_err: OSError) -> None:
        stats["denied_dirs"] += 1

    for target in targets:
        if target.is_file():
            yield target
            continue

        for root, dirs, filenames in os.walk(target, followlinks=False, onerror=on_walk_error):
            root_path = Path(root)

            kept_dirs = []
            for d in dirs:
                if d in exclude_dirs:
                    continue
                if full_disk and not include_system and is_excluded_system_path(root_path / d, system):
                    continue
                kept_dirs.append(d)
            dirs[:] = kept_dirs

            for fname in filenames:
                fpath = root_path / fname

                # 자기 자신 및 기존 리포트 파일 스킵
                try:
                    if fpath.resolve() == self_path:
                        stats["skipped"] += 1
                        continue
                except OSError:
                    pass

                if fname.startswith("security_scan_report_"):
                    stats["skipped"] += 1
                    continue

                if include_exts and fpath.suffix.lower() not in include_exts:
                    stats["skipped"] += 1
                    continue

                try:
                    if fpath.is_symlink() or fpath.stat().st_size > max_size_bytes:
                        stats["skipped"] += 1
                        continue
                except OSError:
                    stats["skipped"] += 1
                    continue

                yield fpath


def scan_file(
    file_path: Path,
    rules: List[Rule],
    check_sensitive_files: bool = True,
) -> Tuple[List[Finding], bool]:
    """단일 파일을 라인 단위 스트리밍으로 스캔하여 메모리 사용량을 최소화합니다."""
    findings: List[Finding] = []

    # 1. 민감 파일명/확장자 체크
    if check_sensitive_files:
        fname_lower = file_path.name.lower()
        ext_lower = file_path.suffix.lower()
        if fname_lower in SENSITIVE_FILENAMES or ext_lower in SENSITIVE_EXTENSIONS:
            findings.append(
                Finding(
                    severity="MEDIUM",
                    category="API_KEY_EXPOSURE",
                    rule_id="FILE-001",
                    title="Sensitive Credential / Key File",
                    file_path=str(file_path),
                    line_number=0,
                    masked_match=file_path.name,
                    masked_snippet="(파일명/확장자 기반 탐지)",
                    description="인증 정보 또는 개인키를 포함할 수 있는 민감 파일이 존재합니다.",
                )
            )

    if is_binary_file(file_path):
        return findings, False

    # 2. 인코딩별 라인 단위 스트리밍 스캔 (전체 파일 메모리 적재 방지)
    for enc in ENCODINGS_TO_TRY:
        line_findings: List[Finding] = []
        try:
            with file_path.open("r", encoding=enc) as f:
                for line_no, raw_line in enumerate(f, start=1):
                    line = raw_line.rstrip("\r\n")
                    if not line.strip():
                        continue

                    for rule in rules:
                        if rule.require_context and not rule.require_context.search(line):
                            continue

                        for match in rule.pattern.finditer(line):
                            matched_text = match.group(1) if match.groups() else match.group(0)

                            if rule.filter_placeholder and is_placeholder(matched_text):
                                continue

                            masked = mask_value(matched_text)
                            snippet = line.strip().replace(matched_text, masked)
                            if len(snippet) > 160:
                                snippet = snippet[:157] + "..."

                            line_findings.append(
                                Finding(
                                    severity=rule.severity,
                                    category=rule.category,
                                    rule_id=rule.rule_id,
                                    title=rule.title,
                                    file_path=str(file_path),
                                    line_number=line_no,
                                    masked_match=masked,
                                    masked_snippet=snippet,
                                    description=rule.description,
                                )
                            )
            findings.extend(line_findings)
            return findings, True
        except UnicodeDecodeError:
            continue
        except OSError:
            return findings, False

    return findings, False


def save_csv_report(findings: List[Finding], output_path: Path) -> None:
    """Windows/macOS Excel 호환 UTF-8 BOM(utf-8-sig) CSV 리포트를 저장합니다."""
    fieldnames = [
        "severity",
        "category",
        "rule_id",
        "title",
        "file_path",
        "line_number",
        "masked_match",
        "masked_snippet",
        "description",
    ]
    with output_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in findings:
            writer.writerow(asdict(item))


def save_json_report(
    findings: List[Finding],
    output_path: Path,
    meta: Dict[str, object],
) -> None:
    """무결성 해시(report_sha256)를 포함한 JSON 형식 리포트를 저장합니다."""
    findings_dicts = [asdict(item) for item in findings]
    json_meta = dict(meta)
    json_meta["report_sha256"] = compute_payload_sha256(json_meta, findings_dicts)
    payload = {
        "metadata": json_meta,
        "findings": findings_dicts,
    }
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def save_html_report(
    findings: List[Finding],
    output_path: Path,
    meta: Dict[str, object],
) -> None:
    """무결성 해시(report_sha256, tbody_sha256)가 내장된 단일 HTML 대시보드 리포트를 저장합니다."""
    sev_order = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
    priority = {s: idx for idx, s in enumerate(sev_order)}
    sorted_findings = sorted(
        findings,
        key=lambda x: (priority.get(x.severity, 99), x.file_path, x.line_number),
    )

    sev_counts = {s: 0 for s in sev_order}
    for item in sorted_findings:
        sev_counts[item.severity] = sev_counts.get(item.severity, 0) + 1

    rows_html: List[str] = []
    for idx, item in enumerate(sorted_findings, start=1):
        sev_lower = item.severity.lower()
        loc = f"{item.file_path}:{item.line_number}" if item.line_number > 0 else item.file_path
        rows_html.append(
            f'<tr data-severity="{html.escape(item.severity)}" data-category="{html.escape(item.category)}">'
            f"<td>{idx}</td>"
            f'<td><span class="badge badge-{html.escape(sev_lower)}">{html.escape(item.severity)}</span></td>'
            f"<td>{html.escape(item.category)}</td>"
            f"<td><strong>{html.escape(item.rule_id)}</strong><br><span class=\"sub\">{html.escape(item.title)}</span></td>"
            f'<td class="mono path">{html.escape(loc)}</td>'
            f'<td class="mono">{html.escape(item.masked_match)}</td>'
            f'<td class="mono snippet">{html.escape(item.masked_snippet)}</td>'
            f"<td>{html.escape(item.description)}</td>"
            f"</tr>"
        )

    table_body = (
        "\n".join(rows_html)
        if rows_html
        else '<tr><td colspan="8" class="empty">탐지된 항목이 없습니다.</td></tr>'
    )

    findings_dicts = [asdict(item) for item in sorted_findings]
    html_meta = dict(meta)
    html_meta["tbody_sha256"] = hashlib.sha256(table_body.encode("utf-8")).hexdigest()
    html_meta["report_sha256"] = compute_payload_sha256(html_meta, findings_dicts)

    embedded_json = json.dumps(
        {"metadata": html_meta, "findings": findings_dicts},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")

    targets_text = ", ".join(str(t) for t in html_meta.get("targets", []))
    html_doc = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>보안 점검 리포트 (Security Scan Report)</title>
  <style>
    :root {{
      --bg: #f5f7fb;
      --card: #ffffff;
      --text: #1e293b;
      --muted: #64748b;
      --border: #e2e8f0;
      --critical: #dc2626;
      --high: #ea580c;
      --medium: #d97706;
      --low: #2563eb;
      --info: #475569;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 24px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Malgun Gothic", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    .container {{ max-width: 1440px; margin: 0 auto; }}
    .header {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px 24px;
      margin-bottom: 16px;
    }}
    .header h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
    .meta {{ color: var(--muted); font-size: 13px; display: flex; flex-wrap: wrap; gap: 16px; }}
    .cards {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
    }}
    .card .label {{ font-size: 12px; color: var(--muted); }}
    .card .value {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
    .controls {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 16px;
      margin-bottom: 16px;
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
    }}
    .controls input, .controls select {{
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 6px;
      font-size: 13px;
      background: #fff;
    }}
    .controls input {{ min-width: 260px; flex: 1; }}
    .table-wrap {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow-x: auto;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      vertical-align: top;
    }}
    th {{ background: #f8fafc; font-weight: 600; position: sticky; top: 0; }}
    tr:hover {{ background: #f8fafc; }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      color: #fff;
      font-size: 11px;
      font-weight: 700;
    }}
    .badge-critical {{ background: var(--critical); }}
    .badge-high {{ background: var(--high); }}
    .badge-medium {{ background: var(--medium); }}
    .badge-low {{ background: var(--low); }}
    .badge-info {{ background: var(--info); }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }}
    .path, .snippet {{ max-width: 320px; word-break: break-all; }}
    .sub {{ color: var(--muted); font-size: 12px; }}
    .empty {{ text-align: center; padding: 32px; color: var(--muted); }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>보안 점검 리포트 (API Key &amp; 현대자동차 고객정보)</h1>
      <div class="meta">
        <span><strong>점검 일시:</strong> {html.escape(str(html_meta.get("scanned_at", "")))}</span>
        <span><strong>OS:</strong> {html.escape(str(html_meta.get("os", "")))}</span>
        <span><strong>점검 모드:</strong> {html.escape(str(html_meta.get("mode", "")))}</span>
        <span><strong>점검 대상:</strong> {html.escape(targets_text)}</span>
        <span class="mono"><strong>스크립트 SHA-256:</strong> {html.escape(str(html_meta.get("script_sha256", "")))}</span>
        <span class="mono"><strong>리포트 SHA-256:</strong> {html.escape(str(html_meta.get("report_sha256", "")))}</span>
      </div>
    </div>

    <div class="cards">
      <div class="card"><div class="label">총 탐지</div><div class="value">{len(sorted_findings)}</div></div>
      <div class="card"><div class="label">CRITICAL</div><div class="value" style="color:var(--critical)">{sev_counts["CRITICAL"]}</div></div>
      <div class="card"><div class="label">HIGH</div><div class="value" style="color:var(--high)">{sev_counts["HIGH"]}</div></div>
      <div class="card"><div class="label">MEDIUM</div><div class="value" style="color:var(--medium)">{sev_counts["MEDIUM"]}</div></div>
      <div class="card"><div class="label">스캔 파일</div><div class="value">{html.escape(str(meta.get("scanned_files", 0)))}</div></div>
      <div class="card"><div class="label">스킵 / 접근 불가</div><div class="value">{html.escape(str(meta.get("skipped_files", 0)))} / {html.escape(str(meta.get("denied_dirs", 0)))}</div></div>
    </div>

    <div class="controls">
      <input type="text" id="searchInput" placeholder="파일 경로, 규칙, 스니펫 검색..." />
      <select id="severityFilter">
        <option value="">전체 심각도</option>
        <option value="CRITICAL">CRITICAL</option>
        <option value="HIGH">HIGH</option>
        <option value="MEDIUM">MEDIUM</option>
        <option value="LOW">LOW</option>
        <option value="INFO">INFO</option>
      </select>
      <select id="categoryFilter">
        <option value="">전체 카테고리</option>
        <option value="API_KEY_EXPOSURE">API_KEY_EXPOSURE</option>
        <option value="HMC_CUSTOMER_INFO">HMC_CUSTOMER_INFO</option>
        <option value="PII_EXPOSURE">PII_EXPOSURE</option>
      </select>
      <span id="visibleCount" class="sub"></span>
    </div>

    <div class="table-wrap">
      <table id="reportTable">
        <thead>
          <tr>
            <th>#</th>
            <th>심각도</th>
            <th>카테고리</th>
            <th>규칙</th>
            <th>파일 위치</th>
            <th>탐지 값 (마스킹)</th>
            <th>코드/라인 스니펫</th>
            <th>설명</th>
          </tr>
        </thead>
        <tbody><!-- TBODY_START -->{table_body}<!-- TBODY_END --></tbody>
      </table>
    </div>
  </div>

  <script id="report-integrity-data" type="application/json">{embedded_json}</script>

  <script>
    const searchInput = document.getElementById("searchInput");
    const severityFilter = document.getElementById("severityFilter");
    const categoryFilter = document.getElementById("categoryFilter");
    const visibleCount = document.getElementById("visibleCount");
    const rows = Array.from(document.querySelectorAll("#reportTable tbody tr[data-severity]"));

    function applyFilters() {{
      const q = searchInput.value.trim().toLowerCase();
      const sev = severityFilter.value;
      const cat = categoryFilter.value;
      let shown = 0;

      rows.forEach((row) => {{
        const matchSev = !sev || row.dataset.severity === sev;
        const matchCat = !cat || row.dataset.category === cat;
        const matchQuery = !q || row.textContent.toLowerCase().includes(q);
        const visible = matchSev && matchCat && matchQuery;
        row.style.display = visible ? "" : "none";
        if (visible) shown += 1;
      }});
      visibleCount.textContent = `표시 중: ${{shown}} / ${{rows.length}}건`;
    }}

    searchInput.addEventListener("input", applyFilters);
    severityFilter.addEventListener("change", applyFilters);
    categoryFilter.addEventListener("change", applyFilters);
    applyFilters();
  </script>
</body>
</html>
"""
    with output_path.open("w", encoding="utf-8") as f:
        f.write(html_doc)


def verify_report(report_path: Path) -> int:
    """저장된 JSON 또는 HTML 리포트의 무결성 해시(위변조 여부)를 검증합니다."""
    if not report_path.exists():
        print(f"오류: 검증할 리포트 파일을 찾을 수 없습니다: {report_path}", file=sys.stderr)
        return 2

    suffix = report_path.suffix.lower()
    if suffix == ".json":
        try:
            payload = json.loads(report_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"❌ JSON 파싱 실패: {e}", file=sys.stderr)
            return 1
        meta = payload.get("metadata", {})
        findings = payload.get("findings", [])
        expected_hash = meta.get("report_sha256")
        if not expected_hash:
            print("❌ 검증 실패: 리포트에 report_sha256 필드가 없습니다.")
            return 1
        actual_hash = compute_payload_sha256(meta, findings)
        if actual_hash != expected_hash:
            print("❌ 무결성 검증 실패: JSON 리포트 내용이 위변조되었습니다!")
            print(f"   - 기록된 해시: {expected_hash}")
            print(f"   - 실제   해시: {actual_hash}")
            return 1
        print("✅ 무결성 검증 통과 (JSON 리포트)")
        print(f"   - 스크립트 SHA-256 : {meta.get('script_sha256', 'N/A')}")
        print(f"   - 리포트   SHA-256 : {actual_hash}")
        print(f"   - 총 탐지 건수     : {len(findings)}건")
        return 0

    if suffix in (".html", ".htm"):
        try:
            content = report_path.read_text(encoding="utf-8")
        except Exception as e:
            print(f"❌ HTML 읽기 실패: {e}", file=sys.stderr)
            return 1

        data_match = re.search(
            r'<script id="report-integrity-data" type="application/json">(.*?)</script>',
            content,
            re.DOTALL,
        )
        tbody_match = re.search(
            r"<!-- TBODY_START -->(.*?)<!-- TBODY_END -->",
            content,
            re.DOTALL,
        )
        if not data_match or not tbody_match:
            print("❌ 검증 실패: HTML 리포트에서 무결성 검증 블록을 찾을 수 없습니다.")
            return 1

        try:
            raw_json = data_match.group(1).replace("<\\/", "</")
            payload = json.loads(raw_json)
        except Exception as e:
            print(f"❌ 내장 JSON 파싱 실패: {e}", file=sys.stderr)
            return 1

        meta = payload.get("metadata", {})
        findings = payload.get("findings", [])
        expected_report_hash = meta.get("report_sha256")
        expected_tbody_hash = meta.get("tbody_sha256")
        if not expected_report_hash or not expected_tbody_hash:
            print("❌ 검증 실패: 리포트 해시 메타데이터가 누락되었습니다.")
            return 1

        actual_report_hash = compute_payload_sha256(meta, findings)
        actual_tbody_hash = hashlib.sha256(tbody_match.group(1).encode("utf-8")).hexdigest()

        if actual_report_hash != expected_report_hash or actual_tbody_hash != expected_tbody_hash:
            print("❌ 무결성 검증 실패: HTML 리포트가 위변조되었습니다!")
            print(f"   - 데이터 해시 일치: {actual_report_hash == expected_report_hash}")
            print(f"   - 테이블 해시 일치: {actual_tbody_hash == expected_tbody_hash}")
            return 1

        print("✅ 무결성 검증 통과 (HTML 리포트)")
        print(f"   - 스크립트 SHA-256 : {meta.get('script_sha256', 'N/A')}")
        print(f"   - 리포트   SHA-256 : {actual_report_hash}")
        print(f"   - 총 탐지 건수     : {len(findings)}건")
        return 0

    print("오류: --verify 는 .json 또는 .html 리포트만 지원합니다.", file=sys.stderr)
    return 2


def print_summary(
    findings: List[Finding],
    scanned_count: int,
    skipped_count: int,
    denied_dirs: int,
    targets: List[Path],
) -> None:
    """콘솔에 점검 요약 및 주요 탐지 결과를 출력합니다."""
    sev_order = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
    sev_counts = {s: 0 for s in sev_order}
    cat_counts: Dict[str, int] = {}

    for f in findings:
        sev_counts[f.severity] = sev_counts.get(f.severity, 0) + 1
        cat_counts[f.category] = cat_counts.get(f.category, 0) + 1

    target_str = ", ".join(str(t.resolve()) for t in targets)
    print("=" * 72)
    print("🔐 보안 점검 결과 요약 (Security & Privacy Scan Summary)")
    print("=" * 72)
    print(f"- 실행 OS        : {platform.system()} {platform.release()} ({platform.machine()})")
    print(f"- 점검 대상      : {target_str}")
    print(f"- 스캔 파일 수   : {scanned_count}개 (스킵: {skipped_count}개, 접근 불가 폴더: {denied_dirs}개)")
    print(f"- 총 탐지 건수   : {len(findings)}건")
    print(
        "  · 심각도별     : "
        + ", ".join(f"{s}: {sev_counts[s]}" for s in sev_order if sev_counts[s] > 0 or s in ("CRITICAL", "HIGH"))
    )
    if cat_counts:
        print(
            "  · 카테고리별   : "
            + ", ".join(f"{k}: {v}" for k, v in sorted(cat_counts.items()))
        )
    print("-" * 72)

    if not findings:
        print("✅ 탐지된 API Key 노출 또는 현대자동차 고객정보/개인정보가 없습니다.")
        print("=" * 72)
        return

    # 심각도 순으로 최대 30건 콘솔 미리보기
    priority = {s: idx for idx, s in enumerate(sev_order)}
    sorted_findings = sorted(findings, key=lambda x: (priority.get(x.severity, 99), x.file_path, x.line_number))

    preview_limit = 30
    for idx, item in enumerate(sorted_findings[:preview_limit], start=1):
        loc = f"{item.file_path}:{item.line_number}" if item.line_number > 0 else item.file_path
        print(f"[{idx:02d}] [{item.severity}] ({item.rule_id}) {item.title}")
        print(f"     위치: {loc}")
        print(f"     탐지: {item.masked_match} | {item.masked_snippet}")

    if len(sorted_findings) > preview_limit:
        print(f"\n... 외 {len(sorted_findings) - preview_limit}건은 저장된 리포트 파일에서 확인하세요.")
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="macOS / Windows 대상 현대자동차 고객정보 및 API Key 노출 보안점검 스크립트"
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=".",
        help="점검할 디렉터리 또는 파일 경로 (기본값: 현재 디렉터리)",
    )
    parser.add_argument(
        "--full-disk",
        action="store_true",
        help="전체 디스크 검사 (macOS: /, Windows: 모든 고정/이동식 드라이브 자동 탐색)",
    )
    parser.add_argument(
        "--include-system",
        action="store_true",
        help="--full-disk 사용 시 OS 시스템 폴더(/System, C:\\Windows 등)도 제외하지 않고 검사",
    )
    parser.add_argument(
        "--only",
        choices=["all", "secrets", "hmc"],
        default="all",
        help="점검 범위 선택: all(전체), secrets(API Key/비밀정보), hmc(현대자동차/고객정보)",
    )
    parser.add_argument(
        "--format",
        choices=["console", "csv", "json", "html", "all"],
        default="all",
        help="리포트 출력 형식 (기본값: all - 콘솔 + CSV + JSON + HTML)",
    )
    parser.add_argument(
        "--output-dir",
        default=".",
        help="리포트 저장 디렉터리 (기본값: 현재 디렉터리)",
    )
    parser.add_argument(
        "--max-size-mb",
        type=float,
        default=5.0,
        help="스캔할 최대 파일 크기(MB) (기본값: 5.0)",
    )
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        help="추가 제외 디렉터리 이름 (여러 번 지정 가능)",
    )
    parser.add_argument(
        "--include-ext",
        action="append",
        default=[],
        help="특정 확장자만 점검 (예: --include-ext .py --include-ext .csv)",
    )
    parser.add_argument(
        "--fail-on-finding",
        action="store_true",
        help="CRITICAL 또는 HIGH 등급 탐지 시 종료 코드 1 반환",
    )
    parser.add_argument(
        "--progress-interval",
        type=int,
        default=0,
        help="진행 로그 출력 주기 (파일 개수, 0이면 기본 주기 자동 적용)",
    )
    parser.add_argument(
        "--verify",
        metavar="REPORT_FILE",
        help="생성된 HTML 또는 JSON 리포트의 무결성 해시(위변조 여부)를 검증",
    )

    args = parser.parse_args()

    if args.verify:
        return verify_report(Path(args.verify))

    if args.full_disk:
        target_paths = get_full_disk_roots()
        print(f"🔎 전체 디스크 검사 시작: {', '.join(str(p) for p in target_paths)}", flush=True)
    else:
        target_path = Path(args.target)
        if not target_path.exists():
            print(f"오류: 점검 대상 경로를 찾을 수 없습니다: {target_path}", file=sys.stderr)
            return 2
        target_paths = [target_path]
        print(f"🔎 보안 점검 시작: {target_path.resolve()} (모드: {args.only})", flush=True)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    exclude_dirs = DEFAULT_EXCLUDE_DIRS | set(args.exclude_dir)
    include_exts = {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in args.include_ext} or None
    max_size_bytes = int(args.max_size_mb * 1024 * 1024)
    self_path = Path(__file__).resolve()

    rules = build_rules(mode=args.only)
    script_sha256 = compute_file_sha256(self_path)
    walk_stats: Dict[str, int] = {"skipped": 0, "denied_dirs": 0}
    file_iter = iter_target_files(
        targets=target_paths,
        exclude_dirs=exclude_dirs,
        max_size_bytes=max_size_bytes,
        include_exts=include_exts,
        self_path=self_path,
        stats=walk_stats,
        full_disk=args.full_disk,
        include_system=args.include_system,
    )

    progress_interval = (
        args.progress_interval
        if args.progress_interval > 0
        else (1000 if args.full_disk else 100)
    )

    all_findings: List[Finding] = []
    sev_live = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0}
    candidate_count = 0
    scanned_count = 0
    skipped_in_scan = 0
    live_alert_count = 0
    check_sensitive = args.only in ("all", "secrets")
    scan_start = time.monotonic()

    def format_finding_status() -> str:
        total_f = len(all_findings)
        if total_f == 0:
            return "취약점 0개 발견"
        return (
            f"취약점 {total_f:,}개 발견 "
            f"(CRITICAL {sev_live['CRITICAL']}, HIGH {sev_live['HIGH']}, MEDIUM {sev_live['MEDIUM']})"
        )

    for fpath in file_iter:
        candidate_count += 1
        file_findings, was_scanned = scan_file(fpath, rules, check_sensitive_files=check_sensitive)
        if was_scanned:
            scanned_count += 1
        else:
            skipped_in_scan += 1

        for finding in file_findings:
            if finding.severity in sev_live:
                sev_live[finding.severity] += 1
            if finding.severity == "CRITICAL" and live_alert_count < 20:
                live_alert_count += 1
                loc = f"{finding.file_path}:{finding.line_number}" if finding.line_number > 0 else finding.file_path
                print(
                    f"🚨 [CRITICAL] {finding.rule_id} {finding.title} -> {loc} ({finding.masked_match})",
                    flush=True,
                )
        all_findings.extend(file_findings)

        if candidate_count % progress_interval == 0:
            elapsed = time.monotonic() - scan_start
            print(
                f"⏳ [{candidate_count:,}개 확인 / {scanned_count:,}개 검사 중...] "
                f"{format_finding_status()} | 경과: {elapsed:.1f}초",
                flush=True,
            )

    skipped_count = walk_stats["skipped"] + skipped_in_scan
    denied_dirs = walk_stats["denied_dirs"]
    total_elapsed = time.monotonic() - scan_start
    print(
        f"✅ 검사 완료: 총 {scanned_count:,}개 파일 검사 "
        f"(스킵 {skipped_count:,}개, 접근 불가 폴더 {denied_dirs:,}개) | "
        f"{format_finding_status()} | 총 소요: {total_elapsed:.2f}초",
        flush=True,
    )

    print_summary(all_findings, scanned_count, skipped_count, denied_dirs, target_paths)

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    meta = {
        "scanned_at": datetime.datetime.now().isoformat(),
        "os": f"{platform.system()} {platform.release()}",
        "targets": [str(p.resolve()) for p in target_paths],
        "full_disk": args.full_disk,
        "mode": args.only,
        "scanned_files": scanned_count,
        "skipped_files": skipped_count,
        "denied_dirs": denied_dirs,
        "total_findings": len(all_findings),
        "script_sha256": script_sha256,
    }

    if args.format in ("csv", "all"):
        csv_path = output_dir / f"security_scan_report_{timestamp}.csv"
        save_csv_report(all_findings, csv_path)
        print(f"📄 CSV 리포트 저장 완료 : {csv_path.resolve()}")

    if args.format in ("json", "all"):
        json_path = output_dir / f"security_scan_report_{timestamp}.json"
        save_json_report(all_findings, json_path, meta)
        print(f"📄 JSON 리포트 저장 완료: {json_path.resolve()}")

    if args.format in ("html", "all"):
        html_path = output_dir / f"security_scan_report_{timestamp}.html"
        save_html_report(all_findings, html_path, meta)
        print(f"🌐 HTML 리포트 저장 완료: {html_path.resolve()}")

    if args.fail_on_finding and any(f.severity in ("CRITICAL", "HIGH") for f in all_findings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
