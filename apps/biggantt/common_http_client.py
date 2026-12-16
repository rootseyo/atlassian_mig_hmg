"""Shared HTTP client factory with connection pooling, retries, and timeouts."""

from __future__ import annotations

from typing import Iterable, Optional, Union

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


DEFAULT_TIMEOUT = 30
DEFAULT_RETRY_STATUS = (429, 500, 502, 503, 504)
DEFAULT_ALLOWED_METHODS = ("HEAD", "GET", "POST", "PUT", "DELETE", "OPTIONS")


class TimeoutHTTPAdapter(HTTPAdapter):
    """HTTPAdapter that enforces a default timeout on every request."""

    def __init__(self, *args, timeout: int = DEFAULT_TIMEOUT, **kwargs):
        self.timeout = timeout
        super().__init__(*args, **kwargs)

    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = self.timeout
        return super().send(request, **kwargs)


def create_retry_session(
    total: int = 3,
    backoff_factor: float = 1.5,
    status_forcelist: Iterable[int] = DEFAULT_RETRY_STATUS,
    allowed_methods: Iterable[str] = DEFAULT_ALLOWED_METHODS,
    timeout: int = DEFAULT_TIMEOUT,
    verify: Optional[Union[bool, str]] = None,
) -> requests.Session:
    """Create a requests.Session configured with exponential backoff and default timeout."""
    session = requests.Session()
    retries = Retry(
        total=total,
        backoff_factor=backoff_factor,
        status_forcelist=list(status_forcelist),
        allowed_methods=list(allowed_methods),
        respect_retry_after_header=True,
    )
    adapter = TimeoutHTTPAdapter(max_retries=retries, timeout=timeout)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    if verify is not None:
        session.verify = verify
    return session
