"""
Shared helpers for the keyless job sources: browser-ish headers, a small disk cache
(public job APIs are free and slow to change - hitting them on every run is rude and
gets IPs blocked), and tolerant date parsing.
"""
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

class SourceAuthError(RuntimeError):
    """A keyed source rejected our credentials. Raised so the run summary shows an error, not '0 jobs'."""


HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; job-hunter personal project)"}
CACHE_DIR = Path(".cache") / "http"
DEFAULT_TTL_SECONDS = 3 * 3600


def _cache_path(url: str, params: dict | None) -> Path:
    key = hashlib.sha1(f"{url}|{sorted((params or {}).items())}".encode()).hexdigest()
    return CACHE_DIR / f"{key}.json"


def get_json(url: str, params: dict | None = None, ttl: int = DEFAULT_TTL_SECONDS, timeout: float = 25):
    """GET -> parsed JSON, served from the disk cache while younger than ttl. Raises on HTTP errors."""
    path = _cache_path(url, params)
    try:
        if ttl and path.exists() and time.time() - path.stat().st_mtime < ttl:
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    resp = httpx.get(url, params=params, headers=HEADERS, timeout=timeout, follow_redirects=True)
    resp.raise_for_status()
    data = resp.json()
    if ttl:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            logger.debug("could not write http cache", exc_info=True)
    return data


def get_text(url: str, ttl: int = DEFAULT_TTL_SECONDS, timeout: float = 25) -> str:
    path = _cache_path(url, None).with_suffix(".txt")
    try:
        if ttl and path.exists() and time.time() - path.stat().st_mtime < ttl:
            return path.read_text(encoding="utf-8")
    except OSError:
        pass
    resp = httpx.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
    resp.raise_for_status()
    if ttl:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(resp.text, encoding="utf-8")
        except OSError:
            pass
    return resp.text


_KNOWN_COMPANY_NAMES = {
    "razorpaysoftwareprivatelimited": "Razorpay", "purestorage": "Pure Storage", "inmobi": "InMobi",
    "pubmatic": "PubMatic", "sumologic": "Sumo Logic", "newrelic": "New Relic", "observeai": "Observe.AI",
    "contentstack": "Contentstack", "gitlab": "GitLab", "mongodb": "MongoDB", "openai": "OpenAI",
    "clickhouse": "ClickHouse", "ema": "Ema", "zscaler": "Zscaler", "paytm": "Paytm", "meesho": "Meesho",
    "mindtickle": "Mindtickle", "cred": "CRED", "nium": "Nium", "zeta": "Zeta", "sarvam": "Sarvam AI",
}


def company_name(slug: str) -> str:
    """Board slug -> display name ('purestorage' -> 'Pure Storage'); unknown slugs are title-cased."""
    return _KNOWN_COMPANY_NAMES.get(slug.lower()) or slug.replace("-", " ").replace("_", " ").title()


def parse_dt(value) -> datetime | None:
    """ISO strings, RFC 822 (RSS), and epoch seconds/milliseconds -> aware UTC datetime. None if unparseable."""
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            n = float(value)
            if n > 1e11:  # milliseconds
                n /= 1000
            return datetime.fromtimestamp(n, tz=timezone.utc)
        text = str(value).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            dt = parsedate_to_datetime(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None
