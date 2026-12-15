"""Shared helpers: paths, HTTP with polite rate limits, state files, logging."""
from __future__ import annotations

import gzip
import io
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(os.environ.get("ENGINE_ROOT", Path(__file__).resolve().parent.parent))
DATA = ROOT / "data"          # committed, map-ready outputs and small state
CACHE = ROOT / ".cache"       # raw downloads, not committed (kept by the Actions cache)
STATE = DATA / "state"

log = logging.getLogger("engine")


def setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def ensure_dirs(*paths: Path) -> None:
    for p in paths:
        p.mkdir(parents=True, exist_ok=True)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- HTTP

def contact() -> str:
    """Contact string for User-Agent headers. SEC asks for a name and email."""
    return os.environ.get("CONTACT_EMAIL", "").strip() or "no-contact-set"


def user_agent() -> str:
    return f"CRE-Maturity-Wall research project ({contact()})"


class Http:
    """requests.Session with a minimum gap between calls and retries on 429/5xx."""

    def __init__(self, min_interval: float = 0.0, headers: dict | None = None, timeout: int = 120):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": user_agent(), "Accept-Encoding": "gzip, deflate"})
        if headers:
            self.s.headers.update(headers)
        self.min_interval = min_interval
        self.timeout = timeout
        self._last = 0.0

    def _wait(self) -> None:
        gap = time.monotonic() - self._last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last = time.monotonic()

    def get(self, url: str, *, ok404: bool = False, stream: bool = False, **kw) -> requests.Response | None:
        delay = 2.0
        for attempt in range(6):
            self._wait()
            try:
                r = self.s.get(url, timeout=self.timeout, stream=stream, **kw)
            except requests.RequestException as e:
                log.warning("GET %s failed (%s), retry %d", url, e, attempt + 1)
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 404 and ok404:
                return None
            if r.status_code in (403, 429) or r.status_code >= 500:
                # SEC answers 403 when rate limited too, so back off before giving up.
                log.warning("GET %s -> %d, retry %d", url, r.status_code, attempt + 1)
                time.sleep(delay)
                delay *= 2
                if r.status_code == 403 and attempt >= 2:
                    if ok404:
                        return None
                    r.raise_for_status()
                continue
            r.raise_for_status()
            return r
        raise RuntimeError(f"giving up on {url}")

    def json(self, url: str, **kw):
        r = self.get(url, **kw)
        return None if r is None else r.json()

    def cached(self, url: str, path: Path, max_age_hours: float | None = None, ok404: bool = False) -> Path | None:
        """Download url to path unless a fresh copy exists. Returns path or None on 404."""
        if path.exists() and path.stat().st_size > 0:
            age_h = (time.time() - path.stat().st_mtime) / 3600
            if max_age_hours is None or age_h < max_age_hours:
                return path
        r = self.get(url, ok404=ok404)
        if r is None:
            return None
        ensure_dirs(path.parent)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(r.content)
        tmp.replace(path)
        return path


# ---------------------------------------------------------------- state

def read_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text())
    return default


def write_json(path: Path, obj, indent: int | None = 1) -> None:
    ensure_dirs(path.parent)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(obj, indent=indent, default=str, sort_keys=False))
    tmp.replace(path)


def due(source: str, every_hours: float, force: bool = False) -> bool:
    """True if a source has not run successfully within every_hours."""
    if force:
        return True
    runs = read_json(STATE / "runs.json", {})
    last = runs.get(source, {}).get("ok_at")
    if not last:
        return True
    age = (now_utc() - datetime.fromisoformat(last)).total_seconds() / 3600
    return age >= every_hours


def mark_run(source: str, ok: bool, info: dict | None = None) -> None:
    path = STATE / "runs.json"
    runs = read_json(path, {})
    entry = runs.get(source, {})
    entry["tried_at"] = now_utc().isoformat()
    if ok:
        entry["ok_at"] = entry["tried_at"]
        entry["error"] = None
    if info:
        entry.update(info)
    runs[source] = entry
    write_json(path, runs)


def write_csv(df, path: Path) -> None:
    """Write CSV (gzip if path ends .gz) with stable formatting."""
    ensure_dirs(path.parent)
    tmp = path.with_name(path.name + ".part")
    if path.suffix == ".gz":
        with gzip.GzipFile(tmp, "wb", mtime=0) as gz:
            gz.write(df.to_csv(index=False).encode())
    else:
        df.to_csv(tmp, index=False)
    tmp.replace(path)


def read_text_any(raw: bytes) -> str:
    for enc in ("utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def bytes_io(raw: bytes) -> io.BytesIO:
    return io.BytesIO(raw)
