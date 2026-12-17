"""Network and file-type helpers for the phase-0 crawlers.

HTTP session with retries, per-domain rate limiting, streamed downloads and
magic-byte file type detection. Depends on ``common`` (never the reverse).
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .common import domain_of, sanitize_filename

LOGGER = logging.getLogger(__name__)

_EXTENSION_BY_TYPE = {
    "pdf": ".pdf", "docx": ".docx", "doc": ".doc", "png": ".png",
    "jpg": ".jpg", "webp": ".webp", "gif": ".gif", "html": ".html",
}


@dataclass
class DownloadedFile:
    """Result of a streamed download."""

    path: Path
    final_url: str
    content_type: str
    size_bytes: int
    sha256: str


# --------------------------------------------------------------------------
# HTTP: session, rate limiter, download
# --------------------------------------------------------------------------
class TimeoutSession(requests.Session):
    """``requests.Session`` that applies a default timeout to every request."""

    def __init__(self, timeout_s: float) -> None:
        super().__init__()
        self.timeout_s = timeout_s

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Send a request, defaulting ``timeout`` to the session timeout."""
        kwargs.setdefault("timeout", self.timeout_s)
        return super().request(method, url, **kwargs)


def build_session(cfg: dict[str, Any]) -> TimeoutSession:
    """Create an HTTP session with User-Agent, retries with backoff and timeout.

    Args:
        cfg: Crawl config (uses the ``http`` section).

    Returns:
        Configured session.
    """
    http_cfg = cfg["http"]
    session = TimeoutSession(http_cfg["timeout_s"])
    session.headers["User-Agent"] = http_cfg["user_agent"]
    retry = Retry(
        total=http_cfg["max_retries"],
        backoff_factor=http_cfg["backoff_factor"],
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "HEAD"),
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class DomainRateLimiter:
    """Thread-safe limiter guaranteeing a minimum delay between hits per domain."""

    def __init__(self, min_delay_s: float) -> None:
        self._min_delay_s = min_delay_s
        self._next_slot: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, domain: str) -> None:
        """Block until the caller may send a request to ``domain``.

        Args:
            domain: Host name the request goes to.
        """
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(domain, now))
            self._next_slot[domain] = slot + self._min_delay_s
        if slot > now:
            time.sleep(slot - now)


def filename_from_content_disposition(header: str) -> str | None:
    """Extract a file name from a ``Content-Disposition`` header value.

    Args:
        header: Raw header value.

    Returns:
        The file name, or None if the header has none.
    """
    match = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", header, re.IGNORECASE)
    if match:
        try:
            return unquote(match.group(2).strip(), encoding=match.group(1) or "utf-8")
        except LookupError:
            return unquote(match.group(2).strip())
    match = re.search(r'filename\s*=\s*"?([^";]+)"?', header, re.IGNORECASE)
    return match.group(1).strip() if match else None


def _pick_filename(response: requests.Response, override: str | None) -> str:
    """Choose a safe local file name for a download."""
    if override:
        return sanitize_filename(override)
    name = filename_from_content_disposition(response.headers.get("Content-Disposition", ""))
    if not name:
        name = Path(unquote(urlparse(response.url).path)).name
    return sanitize_filename(name or "download.bin")


def download_file(
    session: requests.Session,
    url: str,
    dest_dir: Path,
    limiter: DomainRateLimiter,
    filename: str | None = None,
    chunk_size: int = 64 * 1024,
) -> DownloadedFile:
    """Stream a URL to disk, hashing while writing.

    Args:
        session: HTTP session.
        url: URL to download (redirects are followed).
        dest_dir: Folder for the file (created if missing).
        limiter: Per-domain rate limiter.
        filename: Optional name overriding Content-Disposition and the URL.
        chunk_size: Stream chunk size in bytes.

    Returns:
        Path, final URL, content type, size and SHA-256 of the saved file.

    Raises:
        requests.RequestException: On network or HTTP errors.
        ValueError: If the response body is empty.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    limiter.wait(domain_of(url))
    digest = hashlib.sha256()
    size = 0
    with session.get(url, stream=True, allow_redirects=True) as response:
        response.raise_for_status()
        final_path = dest_dir / _pick_filename(response, filename)
        tmp_path = final_path.with_name(final_path.name + ".part")
        try:
            with tmp_path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size):
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            if size == 0:
                raise ValueError(f"Empty response body from {url}")
            os.replace(tmp_path, final_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        final_url, content_type = response.url, response.headers.get("Content-Type", "")
    LOGGER.info("Downloaded %s -> %s (%d bytes)", url, final_path.name, size)
    return DownloadedFile(final_path, final_url, content_type, size, digest.hexdigest())


# --------------------------------------------------------------------------
# File type detection
# --------------------------------------------------------------------------
def sniff_file_type(path: Path) -> str:
    """Detect the real file type from magic bytes, ignoring the extension.

    Args:
        path: File to inspect.

    Returns:
        One of ``pdf``, ``docx``, ``doc``, ``png``, ``jpg``, ``webp``, ``gif``,
        ``html`` or ``unknown``. ``doc`` means an OLE2 container (legacy Word,
        but Excel/PowerPoint files share the signature).
    """
    with path.open("rb") as handle:
        head = handle.read(4096)
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "doc"
    if head.startswith(b"PK\x03\x04"):
        return _sniff_zip(path)
    if head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
        return "html"
    return "unknown"


def _sniff_zip(path: Path) -> str:
    """Return ``docx`` for a zip containing ``word/document.xml``, else ``unknown``."""
    try:
        with zipfile.ZipFile(path) as archive:
            return "docx" if "word/document.xml" in archive.namelist() else "unknown"
    except zipfile.BadZipFile:
        return "unknown"


def rename_to_original(path: Path, file_type: str) -> Path:
    """Rename a downloaded file to ``original.<ext>`` based on its real type.

    Args:
        path: Downloaded file.
        file_type: Result of :func:`sniff_file_type`.

    Returns:
        The new path (``original.bin`` for unknown types).
    """
    target = path.with_name("original" + _EXTENSION_BY_TYPE.get(file_type, ".bin"))
    os.replace(path, target)
    return target


