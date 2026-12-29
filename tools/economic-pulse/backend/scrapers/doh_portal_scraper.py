"""Dynamic Portal & XHR Scraper using Playwright (headless Chromium).

Intercepts underlying JSON/GeoJSON XHR and fetch responses (`page.on("response")`)
from Thailand DOH public traffic/GIS web maps, highway camera/incident feeds,
weight station maps, and roadwork/detour announcement portals, with polite rate
limiting, rotating User-Agents, exponential backoff retries, and raw response caching.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from backend.config import (
    DEFAULT_ACCEPT_LANGUAGE,
    PORTAL_CAPTURES_DIR,
    PORTAL_TARGETS,
    USER_AGENTS,
    ScraperConfig,
)
from backend.scrapers.http_client import DomainRateLimiter, RawCache, stable_url_key, utc_now_iso

logger = logging.getLogger(__name__)

# Domains/patterns to ignore during XHR capture (analytics, fonts, ads, telemetry).
IGNORED_URL_PATTERNS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "facebook.com/tr",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "hotjar.com",
    "clarity.ms",
    "sentry.io",
    "youtube.com",
    "gstatic.com",
    "ipinfo.io",
    "maps.googleapis.com",
    "gen_204",
    "gen_24",
    "addloggis",
    "/$rpc/",
    "/favicon",
    ".css",
    ".js",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".woff",
    ".woff2",
    ".ico",
    "manifest.json",
    "locales/",
)

JSON_URL_HINTS = (
    "/api/",
    "/rest/",
    "/services/",
    ".geojson",
    ".json",
    "featureserver",
    "mapserver",
    "camera",
    "cctv",
    "incident",
    "event",
    "traffic",
    "station",
    "detour",
    "roadwork",
)

DETOUR_KEYWORDS = (
    "เบี่ยงการจราจร",
    "ปิดการจราจร",
    "เส้นทางเลี่ยง",
    "ก่อสร้าง",
    "ซ่อมบำรุง",
    "น้ำท่วม",
    "อุทกภัย",
    "ทางหลวงหมายเลข",
    "ทล.",
    "กม.",
    "detour",
    "closure",
    "roadwork",
)

JSONP_RE = re.compile(r"^\s*[a-zA-Z0-9_.$]+\s*\((.*)\)\s*;?\s*$", re.S)


@dataclass
class CapturedXHR:
    target_name: str
    page_url: str
    response_url: str
    status_code: int
    content_type: str
    category_hint: str
    record_count: int
    is_geojson: bool
    converted_from_esri: bool
    local_path: str
    bytes_size: int
    sha256: str
    from_cache: bool
    captured_at: str = field(default_factory=utc_now_iso)


@dataclass
class PortalAnnouncement:
    target_name: str
    page_url: str
    title: str
    link_url: str
    category_hint: str
    captured_at: str = field(default_factory=utc_now_iso)


def _should_ignore_url(url: str) -> bool:
    low = url.lower()
    return any(pat in low for pat in IGNORED_URL_PATTERNS)


def _looks_like_json_response(url: str, content_type: str) -> bool:
    if _should_ignore_url(url):
        return False
    ct = (content_type or "").lower()
    if any(
        tok in ct
        for tok in (
            "application/json",
            "application/geo+json",
            "application/vnd.geo+json",
            "text/json",
        )
    ):
        return True
    low_url = url.lower()
    if "text/plain" in ct and any(h in low_url for h in JSON_URL_HINTS):
        return True
    if any(h in low_url for h in (".geojson", "featureserver", "mapserver", "/api/")) and (
        "html" not in ct and "javascript" not in ct and "css" not in ct
    ):
        return True
    return False


def parse_json_or_jsonp(raw_bytes: bytes) -> Any | None:
    """Decode UTF-8/TIS-620 bytes and parse JSON or JSONP safely."""
    if not raw_bytes:
        return None
    text: str | None = None
    for enc in ("utf-8-sig", "utf-8", "cp874", "tis-620"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    if stripped[0] in "{[":
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return None
    m = JSONP_RE.match(stripped)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return None
    return None


def esri_json_to_geojson(payload: Any) -> tuple[Any, bool]:
    """Convert ArcGIS Esri Feature JSON (features + x/y or paths) to GeoJSON if applicable."""
    if not isinstance(payload, dict):
        return payload, False
    if payload.get("type") == "FeatureCollection":
        return payload, False
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        return payload, False
    first = features[0]
    if not isinstance(first, dict) or "attributes" not in first:
        return payload, False

    geo_features: list[dict[str, Any]] = []
    for feat in features:
        if not isinstance(feat, dict):
            continue
        attrs = feat.get("attributes") or {}
        geom = feat.get("geometry") or {}
        geojson_geom: dict[str, Any] | None = None
        if "x" in geom and "y" in geom and geom["x"] is not None and geom["y"] is not None:
            geojson_geom = {"type": "Point", "coordinates": [geom["x"], geom["y"]]}
        elif "paths" in geom and geom["paths"]:
            paths = geom["paths"]
            if len(paths) == 1:
                geojson_geom = {"type": "LineString", "coordinates": paths[0]}
            else:
                geojson_geom = {"type": "MultiLineString", "coordinates": paths}
        elif "rings" in geom and geom["rings"]:
            geojson_geom = {"type": "Polygon", "coordinates": geom["rings"]}
        geo_features.append(
            {
                "type": "Feature",
                "properties": attrs,
                "geometry": geojson_geom,
            }
        )
    return {"type": "FeatureCollection", "features": geo_features}, True


def _is_indexed_record_map(payload: Any) -> bool:
    """Detect dict-of-dicts JSON arrays serialized as {'0': {...}, '1': {...}, ...}."""
    if not isinstance(payload, dict) or len(payload) < 2:
        return False
    sample_keys = list(payload.keys())[:10]
    if not all(str(k).isdigit() for k in sample_keys):
        return False
    sample_vals = [payload[k] for k in sample_keys]
    return all(isinstance(v, dict) for v in sample_vals)


def estimate_record_count(payload: Any) -> int:
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        if payload.get("type") == "FeatureCollection" and isinstance(payload.get("features"), list):
            return len(payload["features"])
        if _is_indexed_record_map(payload):
            return len(payload)
        for key in ("features", "data", "results", "items", "records", "rows", "stations", "cameras", "events"):
            val = payload.get(key)
            if isinstance(val, list):
                return len(val)
        return 1
    return 0


def classify_xhr_payload(url: str, fallback_category: str, payload: Any) -> str:
    """Infer domain hint from intercepted XHR URL and keys."""
    blob = url.lower()
    if isinstance(payload, dict):
        blob += " " + " ".join(str(k).lower() for k in list(payload.keys())[:25])
    if any(k in blob for k in ("camera", "cctv", "snapshot", "stream")):
        return "camera_feed"
    if any(k in blob for k in ("incident", "accident", "event", "alert", "hazard")):
        return "incident_feed"
    if any(k in blob for k in ("detour", "roadwork", "closure", "construct", "flood")):
        return "roadwork_detour"
    if any(k in blob for k in ("weigh", "weight", "station", "wim")):
        return "weight_station_map"
    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection":
        return "traffic_gis"
    if any(k in blob for k in ("featureserver", "mapserver", "geojson", "traffic", "route", "highway")):
        return "traffic_gis"
    return fallback_category or "generic_json"


def extract_announcements_from_html(
    html: str,
    page_url: str,
    target_name: str,
    limit: int = 50,
) -> list[PortalAnnouncement]:
    """Extract roadwork/detour/construction announcements from rendered portal HTML."""
    soup = BeautifulSoup(html, "lxml")
    results: list[PortalAnnouncement] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        title = " ".join(a.get_text(" ").split())
        if len(title) < 8 or len(title) > 280:
            continue
        if not any(kw.lower() in title.lower() for kw in DETOUR_KEYWORDS):
            continue
        link_url = urljoin(page_url, a["href"])
        dedup_key = f"{title}|{link_url}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        cat = "roadwork_detour"
        if any(w in title for w in ("น้ำท่วม", "อุทกภัย")):
            cat = "flood_alert"
        elif any(w in title for w in ("กล้อง", "CCTV")):
            cat = "camera_feed"
        results.append(
            PortalAnnouncement(
                target_name=target_name,
                page_url=page_url,
                title=title,
                link_url=link_url,
                category_hint=cat,
            )
        )
        if len(results) >= limit:
            break
    return results


def flatten_payload_to_events(
    payload: Any,
    category_hint: str,
    source_url: str,
    captured_at: str,
    max_records: int = 250,
) -> list[dict[str, Any]]:
    """Extract candidate records (incidents/cameras/stations/GIS features) from JSON/GeoJSON."""
    items: list[dict[str, Any]] = []

    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection":
        for feat in (payload.get("features") or [])[:max_records]:
            if not isinstance(feat, dict):
                continue
            props = dict(feat.get("properties") or {})
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates")
            lat = lon = None
            if geom.get("type") == "Point" and isinstance(coords, list) and len(coords) >= 2:
                lon, lat = coords[0], coords[1]
            items.append(
                {
                    "category_hint": category_hint,
                    "properties": props,
                    "latitude": lat,
                    "longitude": lon,
                    "source_url": source_url,
                    "captured_at": captured_at,
                }
            )
        return items

    rows: list[Any] = []
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        if _is_indexed_record_map(payload):
            rows = list(payload.values())
        else:
            for key in ("data", "results", "items", "records", "rows", "stations", "cameras", "events", "features"):
                if isinstance(payload.get(key), list):
                    rows = payload[key]
                    break
            if not rows:
                rows = [payload]

    for row in rows[:max_records]:
        if isinstance(row, dict):
            lat = row.get("lat") or row.get("latitude") or row.get("LAT") or row.get("y")
            lon = row.get("lon") or row.get("lng") or row.get("longitude") or row.get("LON") or row.get("x")
            items.append(
                {
                    "category_hint": category_hint,
                    "properties": row,
                    "latitude": lat,
                    "longitude": lon,
                    "source_url": source_url,
                    "captured_at": captured_at,
                }
            )
    return items


class DOHPortalScraper:
    """Playwright-based scraper intercepting XHR JSON/GeoJSON responses from DOH portals."""

    def __init__(
        self,
        config: ScraperConfig | None = None,
        targets: list[dict[str, str]] | None = None,
        cache: RawCache | None = None,
    ) -> None:
        self.config = config or ScraperConfig()
        self.config.ensure_dirs()
        self.targets = targets if targets is not None else list(PORTAL_TARGETS)
        self.cache = cache or RawCache(
            self.config.cache_dir, ttl_seconds=self.config.cache_ttl_seconds
        )
        self.rate_limiter = DomainRateLimiter(
            min_interval_sec=max(1.5, self.config.min_request_interval_sec),
            max_jitter_sec=max(0.5, self.config.max_jitter_sec),
        )
        self.captures_dir: Path = self.config.portal_captures_dir

    def _next_user_agent(self) -> str:
        pool = self.config.extra_user_agents or USER_AGENTS
        return random.choice(pool)

    def _save_capture(
        self,
        target_name: str,
        response_url: str,
        payload_bytes: bytes,
    ) -> tuple[Path, str]:
        target_dir = self.captures_dir / target_name
        target_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(response_url.encode("utf-8")).hexdigest()[:12]
        url_path = urlparse(response_url).path.rstrip("/").split("/")[-1]
        safe_leaf = re.sub(r"[^a-zA-Z0-9._-]+", "_", url_path)[:40] or "xhr"
        if not safe_leaf.lower().endswith((".json", ".geojson")):
            safe_leaf += ".json"
        out_path = target_dir / f"{digest}_{safe_leaf}"
        tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp_path.write_bytes(payload_bytes)
        tmp_path.replace(out_path)
        return out_path, hashlib.sha256(payload_bytes).hexdigest()

    def _scrape_single_target_cached_or_live(
        self,
        browser: Any,
        target: dict[str, str],
        wait_after_load_ms: int = 3500,
        navigation_timeout_ms: int = 30000,
        max_xhr_per_page: int = 25,
    ) -> tuple[list[CapturedXHR], list[PortalAnnouncement], dict[str, Any]]:
        name = target["name"]
        url = target["url"]
        fallback_cat = target.get("category", "traffic_gis")
        page_cache_key = stable_url_key("PORTAL_BUNDLE", url)

        # Check bundle-level cache first so we don't hammer live gov servers on repeat runs.
        if self.config.use_cache:
            cached = self.cache.get("portal_bundle", page_cache_key)
            if cached is not None:
                try:
                    bundle = cached.json()
                    logger.info("Portal cache HIT for [%s] %s", name, url)
                    captures = [
                        CapturedXHR(**{**c, "from_cache": True})
                        for c in bundle.get("captures", [])
                    ]
                    announcements = [
                        PortalAnnouncement(**a) for a in bundle.get("announcements", [])
                    ]
                    meta = {
                        **bundle.get("meta", {}),
                        "from_cache": True,
                        "status": bundle.get("meta", {}).get("status", "ok_cached"),
                    }
                    return captures, announcements, meta
                except Exception as exc:
                    logger.debug("Ignoring corrupted portal bundle cache for %s: %s", name, exc)

        captures: list[CapturedXHR] = []
        announcements: list[PortalAnnouncement] = []
        meta: dict[str, Any] = {
            "name": name,
            "url": url,
            "category": fallback_cat,
            "status": "pending",
            "from_cache": False,
            "http_status": None,
            "page_title": None,
            "error": None,
        }

        last_exc: Exception | None = None
        for attempt in range(1, self.config.max_retries + 1):
            self.rate_limiter.wait(url)
            context = None
            raw_intercepts: list[tuple[str, int, str, bytes]] = []
            try:
                ua = self._next_user_agent()
                context = browser.new_context(
                    user_agent=ua,
                    locale="th-TH",
                    timezone_id="Asia/Bangkok",
                    viewport={"width": 1366, "height": 860},
                    extra_http_headers={"Accept-Language": DEFAULT_ACCEPT_LANGUAGE},
                    ignore_https_errors=False,
                )
                page = context.new_page()

                # Block heavy media/font/analytics assets; keep XHR/fetch/scripts/styles intact.
                def route_filter(route: Any) -> None:
                    req = route.request
                    if req.resource_type in ("media", "font") or _should_ignore_url(req.url) and any(
                        d in req.url.lower()
                        for d in ("google-analytics", "googletagmanager", "doubleclick", "hotjar")
                    ):
                        route.abort()
                    else:
                        route.continue_()

                page.route("**/*", route_filter)

                def on_response(response: Any) -> None:
                    if len(raw_intercepts) >= max_xhr_per_page:
                        return
                    try:
                        r_url = response.url
                        status = response.status
                        if status < 200 or status >= 300:
                            return
                        ct = response.headers.get("content-type", "")
                        if not _looks_like_json_response(r_url, ct):
                            return
                        body = response.body()
                        if body and len(body) <= 8 * 1024 * 1024:
                            raw_intercepts.append((r_url, status, ct, body))
                    except Exception as inner_exc:
                        logger.debug("Response capture skipped for %s: %s", response.url, inner_exc)

                page.on("response", on_response)

                logger.info(
                    "Navigating Playwright [%s] (attempt %d/%d): %s",
                    name,
                    attempt,
                    self.config.max_retries,
                    url,
                )
                nav_resp = page.goto(url, wait_until="domcontentloaded", timeout=navigation_timeout_ms)
                meta["http_status"] = nav_resp.status if nav_resp else None
                try:
                    page.wait_for_load_state("networkidle", timeout=min(12000, navigation_timeout_ms))
                except Exception:
                    # Streaming CCTV/map tiles frequently keep connections open past networkidle.
                    logger.debug("networkidle timed out for %s; proceeding after settle wait", name)
                page.wait_for_timeout(wait_after_load_ms)

                meta["page_title"] = page.title()
                html = page.content()

                # Process intercepted XHR payloads & cache individually.
                seen_resp_urls: set[str] = set()
                for r_url, r_status, r_ct, r_body in raw_intercepts:
                    if r_url in seen_resp_urls:
                        continue
                    seen_resp_urls.add(r_url)

                    parsed = parse_json_or_jsonp(r_body)
                    if parsed is None:
                        continue

                    normalized_payload, converted_esri = esri_json_to_geojson(parsed)
                    is_geo = isinstance(normalized_payload, dict) and (
                        normalized_payload.get("type") == "FeatureCollection"
                    )
                    cat_hint = classify_xhr_payload(r_url, fallback_cat, normalized_payload)
                    rec_count = estimate_record_count(normalized_payload)

                    serialized = (
                        json.dumps(normalized_payload, ensure_ascii=False).encode("utf-8")
                        if converted_esri
                        else r_body
                    )
                    out_path, sha256 = self._save_capture(name, r_url, serialized)

                    # Cache raw XHR payload independently under data/raw_cache/portal_xhr/
                    xhr_key = stable_url_key("XHR", r_url)
                    self.cache.put(
                        namespace="portal_xhr",
                        key=xhr_key,
                        url=r_url,
                        final_url=r_url,
                        status_code=r_status,
                        headers={"content-type": r_ct},
                        content=serialized,
                        extra_meta={"target_name": name, "category_hint": cat_hint},
                    )

                    captures.append(
                        CapturedXHR(
                            target_name=name,
                            page_url=url,
                            response_url=r_url,
                            status_code=r_status,
                            content_type=r_ct,
                            category_hint=cat_hint,
                            record_count=rec_count,
                            is_geojson=is_geo,
                            converted_from_esri=converted_esri,
                            local_path=str(out_path),
                            bytes_size=len(serialized),
                            sha256=sha256,
                            from_cache=False,
                        )
                    )

                announcements = extract_announcements_from_html(html, page.url, name)
                meta["status"] = "ok"
                meta["xhr_count"] = len(captures)
                meta["announcement_count"] = len(announcements)
                meta["user_agent"] = ua
                meta["scraped_at"] = utc_now_iso()

                # Persist bundle cache.
                bundle_bytes = json.dumps(
                    {
                        "meta": meta,
                        "captures": [asdict(c) for c in captures],
                        "announcements": [asdict(a) for a in announcements],
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.cache.put(
                    namespace="portal_bundle",
                    key=page_cache_key,
                    url=url,
                    final_url=page.url,
                    status_code=meta["http_status"] or 200,
                    headers={"content-type": "application/json"},
                    content=bundle_bytes,
                )
                return captures, announcements, meta

            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Playwright scrape failed for [%s] attempt %d/%d: %s",
                    name,
                    attempt,
                    self.config.max_retries,
                    exc,
                )
                if attempt < self.config.max_retries:
                    sleep_sec = (self.config.backoff_base_sec ** attempt) + random.uniform(0.2, 0.8)
                    time.sleep(sleep_sec)
            finally:
                if context is not None:
                    try:
                        context.close()
                    except Exception:
                        pass

        meta["status"] = "error"
        meta["error"] = f"{type(last_exc).__name__}: {last_exc}" if last_exc else "unknown error"
        meta["scraped_at"] = utc_now_iso()
        return captures, announcements, meta

    def scrape(
        self,
        dry_run: bool = False,
        target_names: list[str] | None = None,
        custom_urls: list[str] | None = None,
        wait_after_load_ms: int = 3500,
        navigation_timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        """Run Playwright XHR interception across configured or custom target URLs."""
        started_at = utc_now_iso()
        selected: list[dict[str, str]] = []
        if custom_urls:
            for idx, u in enumerate(custom_urls, 1):
                host = re.sub(r"[^a-zA-Z0-9]+", "_", urlparse(u).netloc).strip("_") or f"custom_{idx}"
                selected.append(
                    {
                        "name": f"{host}_{idx}",
                        "url": u,
                        "category": "custom_target",
                        "agency": "custom",
                        "description": f"Custom portal target: {u}",
                    }
                )
        else:
            allowed = set(target_names) if target_names else None
            selected = [t for t in self.targets if not allowed or t["name"] in allowed]

        if dry_run:
            return {
                "module": "doh_portal_scraper",
                "started_at": started_at,
                "finished_at": utc_now_iso(),
                "dry_run": True,
                "targets": selected,
                "captures": [],
                "announcements": [],
                "target_results": [],
                "cache_stats": self.cache.stats(),
            }

        # Lazy import so offline unit tests don't spin up Playwright unless scraping.
        from playwright.sync_api import sync_playwright

        all_captures: list[CapturedXHR] = []
        all_announcements: list[PortalAnnouncement] = []
        target_results: list[dict[str, Any]] = []

        # Avoid launching Chromium if every target is already served from cache.
        uncached_exists = not self.config.use_cache
        if not uncached_exists:
            for t in selected:
                ck = stable_url_key("PORTAL_BUNDLE", t["url"])
                if self.cache.get("portal_bundle", ck) is None:
                    uncached_exists = True
                    break

        if uncached_exists:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    for target in selected:
                        caps, anns, meta = self._scrape_single_target_cached_or_live(
                            browser,
                            target,
                            wait_after_load_ms=wait_after_load_ms,
                            navigation_timeout_ms=navigation_timeout_ms,
                        )
                        all_captures.extend(caps)
                        all_announcements.extend(anns)
                        target_results.append(meta)
                finally:
                    browser.close()
        else:
            for target in selected:
                caps, anns, meta = self._scrape_single_target_cached_or_live(
                    None,
                    target,
                    wait_after_load_ms=wait_after_load_ms,
                    navigation_timeout_ms=navigation_timeout_ms,
                )
                all_captures.extend(caps)
                all_announcements.extend(anns)
                target_results.append(meta)

        manifest = {
            "module": "doh_portal_scraper",
            "started_at": started_at,
            "finished_at": utc_now_iso(),
            "dry_run": False,
            "targets": selected,
            "target_results": target_results,
            "captures": [asdict(c) for c in all_captures],
            "announcements": [asdict(a) for a in all_announcements],
            "total_xhr_captures": len(all_captures),
            "total_announcements": len(all_announcements),
            "cache_stats": self.cache.stats(),
        }
        manifest_path = self.config.manifest_dir / "portal_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        manifest["manifest_path"] = str(manifest_path)
        return manifest
