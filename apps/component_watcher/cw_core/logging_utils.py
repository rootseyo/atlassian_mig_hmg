"""표준 logging 기반 로깅 및 HTTP 진단 유틸리티."""

import logging
from datetime import datetime
from pathlib import Path

LOGGER_NAME = "component_watcher"


def setup_logging(log_file: Path, header: str = "") -> logging.Logger:
    """파일 로거를 초기화하고 시작 헤더를 기록한다."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    # 기존 핸들러 정리 (중복 출력 방지)
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    log_file.parent.mkdir(parents=True, exist_ok=True)
    if header:
        log_file.write_text(
            f"=== {header} at {datetime.now()} ===\n", encoding="utf-8"
        )
        file_mode = "a"
    else:
        file_mode = "w"

    file_handler = logging.FileHandler(log_file, mode=file_mode, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(file_handler)
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log_http_error(logger: logging.Logger, context: str, response) -> None:
    """HTTP 진단 정보를 자격증명 노출 없이 기록한다."""
    if response is None:
        logger.error(
            "HTTP 진단 (%s): 응답 객체 없음 (연결/DNS/타임아웃 가능성)", context
        )
        return

    request = response.request
    authorization = request.headers.get("Authorization", "") if request else ""
    auth_scheme = authorization.split(" ", 1)[0] if authorization else "none"
    redirect_chain = [
        {"status": item.status_code, "location": item.headers.get("Location", "")}
        for item in response.history
    ]
    diagnostic_headers = {
        name: response.headers[name]
        for name in (
            "WWW-Authenticate",
            "X-Seraph-LoginReason",
            "X-AREQUESTID",
            "Server",
            "Via",
            "Location",
        )
        if name in response.headers
    }
    response_preview = " ".join((response.text or "")[:500].split())
    logger.error(
        "HTTP 진단 (%s): status=%s, request_method=%s, request_url=%s, "
        "final_url=%s, auth_header_present=%s, auth_scheme=%s, "
        "redirects=%s, headers=%s, response_preview=%s",
        context,
        response.status_code,
        request.method if request else "unknown",
        request.url if request else "unknown",
        response.url,
        bool(authorization),
        auth_scheme,
        redirect_chain or "none",
        diagnostic_headers or "none",
        response_preview or "empty",
    )
