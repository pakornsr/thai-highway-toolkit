"""Polite HTTP client with rate limiting, User-Agent rotation, retries, and raw caching."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

from backend.config import DEFAULT_ACCEPT_LANGUAGE, RAW_CACHE_DIR, USER_AGENTS

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def stable_url_key(method: str, url: str, params: dict[str, Any] | None = None) -> str:
    """Create a deterministic SHA-256 cache key for a request."""
    canonical = f"{method.upper()}|{url}"
    if params:
        canonical += "|" + json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class CachedResponse:
    url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    content: bytes
    fetched_at: str
    from_cache: bool
    cache_key: str

    @property
    def content_type(self) -> str:
        for k, v in self.headers.items():
            if k.lower() == "content-type":
                return v
        return ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def is_html(self) -> bool:
        ct = self.content_type.lower()
        if "text/html" in ct or "application/xhtml" in ct:
            return True
        head = self.content[:256].lstrip().lower()
        return head.startswith(b"<!doctype html") or head.startswith(b"<html")

    def json(self) -> Any:
        return json.loads(self.content.decode("utf-8-sig"))


class RawCache:
    """Disk-backed raw response cache stored under data/raw_cache/."""

    def __init__(self, cache_dir: Path = RAW_CACHE_DIR, ttl_seconds: int = 24 * 3600) -> None:
        self.cache_dir = Path(cache_dir)
        self.ttl_seconds = ttl_seconds
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.hits = 0
        self.misses = 0

    def _paths(self, namespace: str, key: str) -> tuple[Path, Path]:
        ns_dir = self.cache_dir / namespace
        ns_dir.mkdir(parents=True, exist_ok=True)
        return ns_dir / f"{key}.body", ns_dir / f"{key}.meta.json"

    def get(self, namespace: str, key: str) -> CachedResponse | None:
        body_path, meta_path = self._paths(namespace, key)
        if not body_path.exists() or not meta_path.exists():
            self.misses += 1
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            fetched_ts = datetime.fromisoformat(meta["fetched_at"]).timestamp()
            age = time.time() - fetched_ts
            if self.ttl_seconds >= 0 and age > self.ttl_seconds:
                logger.debug("Cache expired for %s/%s (age=%.0fs)", namespace, key[:10], age)
                self.misses += 1
                return None
            content = body_path.read_bytes()
            self.hits += 1
            return CachedResponse(
                url=meta["url"],
                final_url=meta.get("final_url", meta["url"]),
                status_code=int(meta["status_code"]),
                headers=dict(meta.get("headers", {})),
                content=content,
                fetched_at=meta["fetched_at"],
                from_cache=True,
                cache_key=key,
            )
        except Exception as exc:
            logger.warning("Cache read error for %s/%s: %s", namespace, key[:10], exc)
            self.misses += 1
            return None

    def put(
        self,
        namespace: str,
        key: str,
        url: str,
        final_url: str,
        status_code: int,
        headers: dict[str, str],
        content: bytes,
        extra_meta: dict[str, Any] | None = None,
    ) -> CachedResponse:
        body_path, meta_path = self._paths(namespace, key)
        fetched_at = utc_now_iso()

        tmp_body = body_path.with_suffix(".body.tmp")
        tmp_body.write_bytes(content)
        tmp_body.replace(body_path)

        meta: dict[str, Any] = {
            "url": url,
            "final_url": final_url,
            "status_code": status_code,
            "headers": {k: v for k, v in headers.items()},
            "content_length": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "fetched_at": fetched_at,
        }
        if extra_meta:
            meta["extra"] = extra_meta

        tmp_meta = meta_path.with_suffix(".meta.json.tmp")
        tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_meta.replace(meta_path)

        return CachedResponse(
            url=url,
            final_url=final_url,
            status_code=status_code,
            headers=dict(headers),
            content=content,
            fetched_at=fetched_at,
            from_cache=False,
            cache_key=key,
        )

    def stats(self) -> dict[str, int]:
        return {"hits": self.hits, "misses": self.misses}


class DomainRateLimiter:
    """Thread-safe per-domain minimum interval rate limiter with random jitter."""

    def __init__(self, min_interval_sec: float = 1.0, max_jitter_sec: float = 0.6) -> None:
        self.min_interval_sec = min_interval_sec
        self.max_jitter_sec = max_jitter_sec
        self._lock = threading.Lock()
        self._last_request_ts: dict[str, float] = {}

    def wait(self, url: str) -> None:
        host = urlparse(url).netloc.lower()
        with self._lock:
            now = time.monotonic()
            last = self._last_request_ts.get(host, 0.0)
            target_gap = self.min_interval_sec + random.uniform(0.0, self.max_jitter_sec)
            wait_for = (last + target_gap) - now
            if wait_for > 0:
                time.sleep(wait_for)
            self._last_request_ts[host] = time.monotonic()


class PoliteHTTPClient:
    """HTTP client enforcing rate limits, UA rotation, robots.txt, retries, and caching."""

    def __init__(
        self,
        cache: RawCache | None = None,
        use_cache: bool = True,
        min_interval_sec: float = 1.0,
        max_jitter_sec: float = 0.6,
        timeout_sec: int = 30,
        max_retries: int = 3,
        backoff_base_sec: float = 1.5,
        max_download_bytes: int = 40 * 1024 * 1024,
        respect_robots_txt: bool = True,
        user_agents: tuple[str, ...] = USER_AGENTS,
        session: requests.Session | None = None,
    ) -> None:
        self.cache = cache or RawCache()
        self.use_cache = use_cache
        self.rate_limiter = DomainRateLimiter(min_interval_sec, max_jitter_sec)
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.backoff_base_sec = backoff_base_sec
        self.max_download_bytes = max_download_bytes
        self.respect_robots_txt = respect_robots_txt
        self.user_agents = user_agents or USER_AGENTS
        self._session = session or requests.Session()
        self._robots_cache: dict[str, RobotFileParser | None] = {}
        self._ua_index = random.randrange(len(self.user_agents))

    def next_user_agent(self) -> str:
        ua = self.user_agents[self._ua_index % len(self.user_agents)]
        self._ua_index += 1
        return ua

    def _build_headers(self, extra_headers: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": self.next_user_agent(),
            "Accept-Language": DEFAULT_ACCEPT_LANGUAGE,
            "Accept": (
                "application/json,text/html,application/xhtml+xml,"
                "application/xml;q=0.9,*/*;q=0.8"
            ),
            "DNT": "1",
        }
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _is_allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots_txt:
            return True
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return True
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._robots_cache:
            rp = RobotFileParser()
            robots_url = f"{origin}/robots.txt"
            try:
                self.rate_limiter.wait(robots_url)
                resp = self._session.get(
                    robots_url,
                    headers={"User-Agent": self.user_agents[0]},
                    timeout=min(10, self.timeout_sec),
                )
                if resp.status_code == 200 and resp.text:
                    rp.parse(resp.text.splitlines())
                    self._robots_cache[origin] = rp
                else:
                    self._robots_cache[origin] = None
            except Exception as exc:
                logger.debug("robots.txt unavailable for %s: %s", origin, exc)
                self._robots_cache[origin] = None
        rp = self._robots_cache[origin]
        if rp is None:
            return True
        return rp.can_fetch("*", url)

    def get(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        namespace: str = "http",
        use_cache: bool | None = None,
        cache_errors: bool = False,
        stream_limit: int | None = None,
    ) -> CachedResponse:
        """Perform a polite cached GET request with exponential backoff."""
        effective_cache = self.use_cache if use_cache is None else use_cache
        cache_key = stable_url_key("GET", url, params)
        if effective_cache:
            cached = self.cache.get(namespace, cache_key)
            if cached is not None:
                logger.debug("Cache HIT [%s] %s", namespace, url)
                return cached

        if not self._is_allowed_by_robots(url):
            raise PermissionError(f"Blocked by robots.txt policy: {url}")

        limit = stream_limit if stream_limit is not None else self.max_download_bytes
        last_exc: Exception | None = None

        for attempt in range(1, self.max_retries + 2):
            self.rate_limiter.wait(url)
            req_headers = self._build_headers(headers)
            try:
                with self._session.get(
                    url,
                    params=params,
                    headers=req_headers,
                    timeout=self.timeout_sec,
                    stream=True,
                    allow_redirects=True,
                ) as resp:
                    status = resp.status_code
                    if status in RETRYABLE_STATUS_CODES and attempt <= self.max_retries:
                        retry_after = resp.headers.get("Retry-After")
                        if retry_after and retry_after.isdigit():
                            sleep_sec = min(60.0, float(retry_after))
                        else:
                            sleep_sec = (self.backoff_base_sec ** attempt) + random.uniform(0.1, 0.9)
                        logger.warning(
                            "HTTP %s for %s (attempt %d/%d); backing off %.1fs",
                            status,
                            url,
                            attempt,
                            self.max_retries,
                            sleep_sec,
                        )
                        time.sleep(sleep_sec)
                        continue

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if limit and total > limit:
                            raise ValueError(
                                f"Response exceeds safety limit ({limit} bytes) for {url}"
                            )
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    resp_headers = dict(resp.headers)
                    final_url = resp.url

                    if (200 <= status < 300) or cache_errors:
                        if effective_cache:
                            return self.cache.put(
                                namespace=namespace,
                                key=cache_key,
                                url=url,
                                final_url=final_url,
                                status_code=status,
                                headers=resp_headers,
                                content=body,
                            )
                    return CachedResponse(
                        url=url,
                        final_url=final_url,
                        status_code=status,
                        headers=resp_headers,
                        content=body,
                        fetched_at=utc_now_iso(),
                        from_cache=False,
                        cache_key=cache_key,
                    )
            except (requests.RequestException, OSError) as exc:
                last_exc = exc
                if attempt <= self.max_retries:
                    sleep_sec = (self.backoff_base_sec ** attempt) + random.uniform(0.1, 0.9)
                    logger.warning(
                        "Request error for %s (%s) attempt %d/%d; retrying in %.1fs",
                        url,
                        type(exc).__name__,
                        attempt,
                        self.max_retries,
                        sleep_sec,
                    )
                    time.sleep(sleep_sec)
                    continue
                break

        raise RuntimeError(f"Failed GET after {self.max_retries + 1} attempts: {url}") from last_exc

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        namespace: str = "api_json",
        use_cache: bool | None = None,
    ) -> tuple[Any, CachedResponse]:
        resp = self.get(
            url,
            params=params,
            headers={"Accept": "application/json"},
            namespace=namespace,
            use_cache=use_cache,
        )
        if not resp.ok:
            raise RuntimeError(f"HTTP {resp.status_code} for JSON endpoint {url}")
        return resp.json(), resp
