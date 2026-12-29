"""Economic Pulse & Supply Chain Analytics Engine.

Computes Corridor Freight Momentum against matched historical baselines,
extracts route numbers and KM ranges from Thai roadwork/construction news
(`ประกาศปิดเบี่ยงจราจร / งานซ่อมบำรุง / น้ำท่วม`), cross-references traffic drops
to separate maintenance/weather disruptions from true economic slowdowns, and
prioritizes Thailand's key border and logistics corridors (Routes 212, 2, 7, 4).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import duckdb
import pandas as pd
from bs4 import BeautifulSoup

from backend.config import (
    DEFAULT_DB_PATH,
    DEFAULT_EXPANSION_THRESHOLD_PCT,
    DEFAULT_ROADWORK_KM_BUFFER,
    DEFAULT_SLOWDOWN_THRESHOLD_PCT,
    PRIORITY_CORRIDORS,
)
from backend.etl_pipeline import (
    SCHEMA_DDL,
    VIEWS_DDL,
    clean_thai_text,
    compute_record_hash,
    get_db_lock,
    normalize_route_id,
    parse_km_post,
)
from backend.scrapers.http_client import utc_now_iso

logger = logging.getLogger(__name__)

# --- Thai NLP roadwork & disruption lexicon ---

ROADWORK_LEXICON: dict[str, tuple[tuple[str, ...], str, bool, bool]] = {
    # category -> (keywords, default_severity, is_maintenance_related, is_weather_related)
    "road_closure": (
        (
            "ปิดการจราจร",
            "ปิดถนน",
            "ปิดช่องทาง",
            "ห้ามรถผ่าน",
            "งดใช้เส้นทาง",
            "road closure",
            "closed",
        ),
        "high",
        True,
        False,
    ),
    "bridge_repair": (
        (
            "ซ่อมสะพาน",
            "ปิดสะพาน",
            "สะพานชำรุด",
            "ก่อสร้างสะพาน",
            "สะพานลอย",
            "bridge repair",
        ),
        "high",
        True,
        False,
    ),
    "lane_diversion": (
        (
            "เบี่ยงการจราจร",
            "ปิดเบี่ยง",
            "เบี่ยงจราจร",
            "สลับช่องทาง",
            "เส้นทางเลี่ยง",
            "ทางเลี่ยง",
            "detour",
            "diversion",
            "contraflow",
        ),
        "high",
        True,
        False,
    ),
    "construction": (
        (
            "ก่อสร้าง",
            "ขยายช่องจราจร",
            "สร้างทางต่างระดับ",
            "โครงการก่อสร้าง",
            "งานก่อสร้าง",
            "construction",
            "widening",
        ),
        "medium",
        True,
        False,
    ),
    "maintenance": (
        (
            "ซ่อมบำรุง",
            "ซ่อมแซม",
            "ปรับปรุงผิวทาง",
            "ปูผิวทาง",
            "ลาดยาง",
            "ก่อสร้างพื้นผิว",
            "ขุดซ่อม",
            "บำรุงทาง",
            "ตีเส้นจราจร",
            "resurfacing",
            "maintenance",
            "repair",
        ),
        "medium",
        True,
        False,
    ),
    "flood": (
        (
            "น้ำท่วม",
            "อุทกภัย",
            "ดินสไลด์",
            "น้ำป่า",
            "น้ำกัดเซาะ",
            "ถนนขาด",
            "ตัดขาด",
            "flood",
            "landslide",
        ),
        "high",
        False,
        True,
    ),
    "accident": (
        (
            "อุบัติเหตุ",
            "รถชน",
            "พลิกคว่ำ",
            "กีดขวางช่องทาง",
            "รถบรรทุกคว่ำ",
            "accident",
            "crash",
        ),
        "low",
        False,
        False,
    ),
}

CATEGORY_PRECEDENCE: dict[str, int] = {
    "flood": 1,
    "road_closure": 2,
    "bridge_repair": 3,
    "lane_diversion": 4,
    "construction": 5,
    "maintenance": 6,
    "accident": 7,
}

# Route extraction patterns supporting Thai digits (already converted) & prefixes.
ROUTE_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:ทางหลวงพิเศษระหว่างเมืองหมายเลข|ทางหลวงพิเศษหมายเลข|ทล\.?\s*พ\.?|motorway)\s*0*(\d+[a-zA-Z]?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:ทางหลวงแผ่นดินหมายเลข|ทางหลวงหมายเลข|ทางหลวงสาย|สายทางหมายเลข|ทล\.?)\s*0*(\d{1,4})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:route|hwy|highway)\s*#?\s*0*(\d{1,4})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bM0?([1-9]\d?)\b",
        re.IGNORECASE,
    ),
)

# KM range patterns:
#   "ระหว่าง กม.248+145 - กม.248+165"
#   "กม.12+000 ถึง กม.15+500"
#   "ก.ม. 45+200 – 48+800"
#   "กม. 15.2 - 18.7"
_KM_TOKEN = r"(\d{1,4}(?:\s*\+\s*\d{1,3}|\.\d{1,3})?)"
KM_RANGE_RE = re.compile(
    rf"(?:ระหว่าง\s*)?(?:ก\.?ม\.?|km\.?)\s*{_KM_TOKEN}\s*(?:[-–—~]|ถึง|to)\s*(?:ก\.?ม\.?|km\.?)?\s*{_KM_TOKEN}",
    re.IGNORECASE,
)
KM_SINGLE_RE = re.compile(
    rf"(?:ก\.?ม\.?|km\.?)\s*{_KM_TOKEN}",
    re.IGNORECASE,
)

# Thai month date range hint extractor.
_THAI_MONTHS = (
    r"(?:มกราคม|กุมภาพันธ์|มีนาคม|เมษายน|พฤษภาคม|มิถุนายน|กรกฎาคม|สิงหาคม|"
    r"กันยายน|ตุลาคม|พฤศจิกายน|ธันวาคม|ม\.ค\.|ก\.พ\.|มี\.ค\.|เม\.ย\.|พ\.ค\.|"
    r"มิ\.ย\.|ก\.ค\.|ส\.ค\.|ก\.ย\.|ต\.ค\.|พ\.ย\.|ธ\.ค\.)"
)
THAI_DATE_RANGE_RE = re.compile(
    rf"(?:ระหว่างวันที่\s*)?(\d{{1,2}}(?:\s*{_THAI_MONTHS})?(?:\s*25\d{{2}})?\s*(?:[-–—]|ถึง)\s*\d{{1,2}}\s*{_THAI_MONTHS}\s*25\d{{2}})",
    re.IGNORECASE,
)


@dataclass
class ParsedRoadworkEvent:
    event_hash: str
    route_id: str | None
    route_id_raw: str | None
    km_start: float | None
    km_end: float | None
    event_category: str
    severity: str
    is_maintenance_related: bool
    is_weather_related: bool
    title: str
    body_text: str
    date_range_text: str | None
    matched_keywords: list[str] = field(default_factory=list)
    confidence: float = 0.0
    source_url: str = ""
    source_type: str = "html"
    latitude: float | None = None
    longitude: float | None = None
    scraped_at: str = field(default_factory=utc_now_iso)


def _km_token_to_float(token: str) -> float | None:
    cleaned = re.sub(r"\s+", "", token)
    if "+" in cleaned:
        left, right = cleaned.split("+", 1)
        try:
            return round(int(left) + int(right) / 1000.0, 3)
        except ValueError:
            return None
    try:
        return round(float(cleaned), 3)
    except ValueError:
        return None


def extract_routes_from_thai_text(text: str) -> list[tuple[str, str]]:
    """Return ordered unique list of (normalized_route_id, raw_match) from Thai/EN text."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    cleaned = clean_thai_text(text, convert_digits=True) or ""

    for idx, pat in enumerate(ROUTE_TEXT_PATTERNS):
        for m in pat.finditer(cleaned):
            raw = m.group(0).strip()
            if idx == 0:
                rid = f"M{int(m.group(1))}" if m.group(1).isdigit() else f"M{m.group(1).upper()}"
            elif idx == 3:
                rid = f"M{int(m.group(1))}"
            else:
                rid = str(int(m.group(1))) if m.group(1).isdigit() else normalize_route_id(raw)
            if rid and rid not in seen:
                seen.add(rid)
                found.append((rid, raw))
    return found


def extract_km_range_from_thai_text(text: str) -> tuple[float | None, float | None]:
    """Extract (km_start, km_end) from Thai highway announcements."""
    cleaned = clean_thai_text(text, convert_digits=True) or ""
    if not cleaned:
        return None, None
    m_range = KM_RANGE_RE.search(cleaned)
    if m_range:
        a = _km_token_to_float(m_range.group(1))
        b = _km_token_to_float(m_range.group(2))
        if a is not None and b is not None:
            return (min(a, b), max(a, b))
    m_single = KM_SINGLE_RE.search(cleaned)
    if m_single:
        pt = _km_token_to_float(m_single.group(1))
        return (pt, pt)
    return None, None


def extract_thai_date_range(text: str) -> str | None:
    cleaned = clean_thai_text(text, convert_digits=True) or ""
    m = THAI_DATE_RANGE_RE.search(cleaned)
    return m.group(1).strip() if m else None


def parse_thai_roadwork_text(
    title: str,
    body_text: str = "",
    source_url: str = "",
    source_type: str = "text",
    scraped_at: str | None = None,
) -> list[ParsedRoadworkEvent]:
    """Parse one Thai roadwork/construction/flood notice into normalized event records."""
    clean_title = clean_thai_text(title, convert_digits=True) or ""
    clean_body = clean_thai_text(body_text, convert_digits=True) or clean_title
    combined = f"{clean_title} {clean_body}".strip()
    if not combined:
        return []
    low = combined.lower()

    matched_cats: list[tuple[str, str, bool, bool, list[str]]] = []
    all_keywords: list[str] = []
    is_maint = False
    is_weather = False

    for cat, (kws, sev, cat_maint, cat_weather) in ROADWORK_LEXICON.items():
        hits = [kw for kw in kws if kw.lower() in low]
        if hits:
            matched_cats.append((cat, sev, cat_maint, cat_weather, hits))
            all_keywords.extend(hits)
            is_maint = is_maint or cat_maint
            is_weather = is_weather or cat_weather

    if not matched_cats:
        return []

    matched_cats.sort(key=lambda item: CATEGORY_PRECEDENCE.get(item[0], 99))
    primary_cat, primary_sev, _, _, _ = matched_cats[0]
    routes = extract_routes_from_thai_text(combined)
    km_start, km_end = extract_km_range_from_thai_text(combined)
    date_range = extract_thai_date_range(combined)
    ts = scraped_at or utc_now_iso()

    # Confidence scoring based on extracted structured entities.
    conf = 0.35
    if routes:
        conf += 0.30
    if km_start is not None:
        conf += 0.20
    if date_range:
        conf += 0.10
    if len(all_keywords) >= 2:
        conf += 0.05
    conf = round(min(1.0, conf), 2)

    unique_kws = list(dict.fromkeys(all_keywords))
    if not routes:
        routes = [(None, None)]  # type: ignore[list-item]

    events: list[ParsedRoadworkEvent] = []
    for rid, raw_r in routes:
        ev_hash = compute_record_hash(
            "roadwork",
            rid,
            km_start,
            km_end,
            primary_cat,
            clean_title[:160],
            source_url,
        )
        events.append(
            ParsedRoadworkEvent(
                event_hash=ev_hash,
                route_id=rid,
                route_id_raw=raw_r,
                km_start=km_start,
                km_end=km_end,
                event_category=primary_cat,
                severity=primary_sev,
                is_maintenance_related=is_maint,
                is_weather_related=is_weather,
                title=clean_title[:300],
                body_text=clean_body[:1500],
                date_range_text=date_range,
                matched_keywords=unique_kws,
                confidence=conf,
                source_url=source_url,
                source_type=source_type,
                scraped_at=ts,
            )
        )
    return events


def extract_roadwork_events_from_html(
    html: str,
    page_url: str = "",
    scraped_at: str | None = None,
) -> list[ParsedRoadworkEvent]:
    """Extract and parse DOH roadwork/detour announcements from raw HTML markup."""
    soup = BeautifulSoup(html, "lxml")
    candidates: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    handled_links: set[str] = set()

    # Check structured cards/articles/list items first, then standalone anchors.
    for elem in soup.find_all(["article", "li", "div"], class_=re.compile(r"(news|announce|detour|alert|item|card|post)", re.I)):
        a = elem.find("a", href=True)
        link = urljoin(page_url, a["href"]) if a else page_url
        title_el = elem.find(["h1", "h2", "h3", "h4", "strong"]) or a
        title = title_el.get_text(" ") if title_el else elem.get_text(" ")
        body = elem.get_text(" ")
        key = clean_thai_text(body)[:180] or ""
        if key and key not in seen and len(key) >= 12:
            seen.add(key)
            candidates.append((title, body, link))
            if link and link != page_url:
                handled_links.add(link)

    for a in soup.find_all("a", href=True):
        txt = a.get_text(" ")
        link = urljoin(page_url, a["href"])
        if link in handled_links:
            continue
        key = clean_thai_text(txt)[:180] or ""
        if key and key not in seen and len(key) >= 10:
            seen.add(key)
            candidates.append((txt, txt, link))

    if not candidates:
        full_text = soup.get_text(" ")
        if full_text.strip():
            candidates.append((full_text[:200], full_text, page_url))

    events: list[ParsedRoadworkEvent] = []
    seen_hashes: set[str] = set()
    for title, body, link in candidates:
        for ev in parse_thai_roadwork_text(
            title=title,
            body_text=body,
            source_url=link,
            source_type="html",
            scraped_at=scraped_at,
        ):
            if ev.event_hash not in seen_hashes:
                seen_hashes.add(ev.event_hash)
                events.append(ev)
    return events


def extract_roadwork_events_from_json(
    payload: Any,
    source_url: str = "",
    scraped_at: str | None = None,
) -> list[ParsedRoadworkEvent]:
    """Extract and parse roadwork/incident events from JSON/GeoJSON DOH portal payloads."""
    items: list[dict[str, Any]] = []
    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection":
        for feat in payload.get("features") or []:
            if isinstance(feat, dict):
                items.append(dict(feat.get("properties") or {}))
    elif isinstance(payload, list):
        items = [x for x in payload if isinstance(x, dict)]
    elif isinstance(payload, dict):
        for k in ("data", "events", "incidents", "announcements", "items", "results", "features"):
            if isinstance(payload.get(k), list):
                items = [x for x in payload[k] if isinstance(x, dict)]
                break
        if not items:
            items = [payload]

    events: list[ParsedRoadworkEvent] = []
    seen_hashes: set[str] = set()
    for obj in items:
        title = str(obj.get("title") or obj.get("name") or obj.get("headline") or obj.get("subject") or "")
        desc = str(obj.get("detail") or obj.get("description") or obj.get("message") or obj.get("body") or "")
        route_hint = str(obj.get("route") or obj.get("route_id") or obj.get("highway") or "")
        km_hint = str(obj.get("km") or obj.get("km_range") or obj.get("km_post") or "")
        if route_hint:
            title = f"{route_hint} {title}".strip()
        if km_hint:
            desc = f"กม.{km_hint} {desc}".strip()
        url = str(obj.get("url") or obj.get("link") or source_url)
        raw_lat = obj.get("latitude") if obj.get("latitude") is not None else obj.get("lat")
        raw_lon = obj.get("longitude") if obj.get("longitude") is not None else obj.get("lon")
        try:
            ev_lat = float(raw_lat) if raw_lat not in (None, "") else None
            ev_lon = float(raw_lon) if raw_lon not in (None, "") else None
        except (TypeError, ValueError):
            ev_lat = ev_lon = None
        for ev in parse_thai_roadwork_text(
            title=title or desc[:160],
            body_text=f"{title} {desc}".strip(),
            source_url=url,
            source_type="json",
            scraped_at=scraped_at,
        ):
            ev.latitude = ev_lat
            ev.longitude = ev_lon
            # Apply explicit structured route/km hints if text parsing left them empty.
            if ev.route_id is None and route_hint:
                ev.route_id = normalize_route_id(route_hint)
                ev.route_id_raw = route_hint
            if ev.km_start is None and km_hint:
                ks, ke = extract_km_range_from_thai_text(f"กม.{km_hint}")
                if ks is None:
                    pt = parse_km_post(km_hint)
                    ks, ke = pt, pt
                ev.km_start, ev.km_end = ks, ke
            if ev.event_hash not in seen_hashes:
                seen_hashes.add(ev.event_hash)
                events.append(ev)
    return events


def _ranges_overlap(
    a_start: float | None,
    a_end: float | None,
    b_start: float | None,
    b_end: float | None,
    buffer_km: float = DEFAULT_ROADWORK_KM_BUFFER,
) -> bool:
    """Return True if event KM range overlaps segment KM range (within buffer_km)."""
    if a_start is None or b_start is None:
        return True  # Missing KM bounds -> fall back to route-level match
    a_lo = a_start
    a_hi = a_end if a_end is not None else a_start
    b_lo = b_start - buffer_km
    b_hi = (b_end if b_end is not None else b_start) + buffer_km
    return a_lo <= b_hi and b_lo <= a_hi


def _pct_change(latest: float | None, baseline: float | None) -> float | None:
    if latest is None or baseline is None or baseline <= 0:
        return None
    return round(100.0 * (latest - baseline) / baseline, 2)


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return round(max(lo, min(hi, val)), 2)


class EconomicPulseAnalytics:
    """Computes Corridor Freight Momentum, Thai roadwork NLP tagging, and anomalies."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        slowdown_threshold_pct: float = DEFAULT_SLOWDOWN_THRESHOLD_PCT,
        expansion_threshold_pct: float = DEFAULT_EXPANSION_THRESHOLD_PCT,
        roadwork_km_buffer: float = DEFAULT_ROADWORK_KM_BUFFER,
        priority_corridors: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = get_db_lock(self.db_path)
        self.slowdown_threshold_pct = slowdown_threshold_pct
        self.expansion_threshold_pct = expansion_threshold_pct
        self.roadwork_km_buffer = roadwork_km_buffer
        self.priority_corridors = priority_corridors or PRIORITY_CORRIDORS
        self._ensure_schema()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(SCHEMA_DDL)
            conn.execute(VIEWS_DDL)
            # Safe additive migrations for existing Phase 1/2 DuckDB files.
            for col in ("latitude", "longitude"):
                conn.execute(
                    f"ALTER TABLE roadwork_events_parsed ADD COLUMN IF NOT EXISTS {col} DOUBLE"
                ).fetchall()

    def save_roadwork_events(self, events: list[ParsedRoadworkEvent]) -> int:
        """Persist parsed roadwork events into DuckDB (idempotent dedup)."""
        if not events:
            return 0
        rows = []
        for ev in events:
            rows.append(
                {
                    "event_hash": ev.event_hash,
                    "route_id": ev.route_id,
                    "route_id_raw": ev.route_id_raw,
                    "km_start": ev.km_start,
                    "km_end": ev.km_end,
                    "event_category": ev.event_category,
                    "severity": ev.severity,
                    "is_maintenance_related": ev.is_maintenance_related,
                    "is_weather_related": ev.is_weather_related,
                    "title": ev.title,
                    "body_text": ev.body_text,
                    "date_range_text": ev.date_range_text,
                    "matched_keywords_json": json.dumps(ev.matched_keywords, ensure_ascii=False),
                    "confidence": ev.confidence,
                    "source_url": ev.source_url,
                    "source_type": ev.source_type,
                    "latitude": ev.latitude,
                    "longitude": ev.longitude,
                    "scraped_at": pd.to_datetime(ev.scraped_at, utc=True),
                }
            )
        df = pd.DataFrame(rows).drop_duplicates(subset=["event_hash"])
        with self._lock, self._connect() as conn:
            before = conn.execute("SELECT COUNT(*) FROM roadwork_events_parsed").fetchall()[0][0]
            conn.register("_stg_rw", df)
            try:
                conn.execute(
                    "INSERT INTO roadwork_events_parsed "
                    "(event_hash, route_id, route_id_raw, km_start, km_end, event_category, "
                    "severity, is_maintenance_related, is_weather_related, title, body_text, "
                    "date_range_text, matched_keywords_json, confidence, source_url, source_type, "
                    "latitude, longitude, scraped_at) "
                    "SELECT event_hash, route_id, route_id_raw, km_start, km_end, event_category, "
                    "severity, is_maintenance_related, is_weather_related, title, body_text, "
                    "date_range_text, matched_keywords_json, confidence, source_url, source_type, "
                    "latitude, longitude, scraped_at "
                    "FROM _stg_rw ON CONFLICT (event_hash) DO NOTHING"
                ).fetchall()
            finally:
                conn.unregister("_stg_rw")
            after = conn.execute("SELECT COUNT(*) FROM roadwork_events_parsed").fetchall()[0][0]
            return int(after - before)

    def ingest_roadwork_html(self, html: str, page_url: str = "") -> dict[str, Any]:
        events = extract_roadwork_events_from_html(html, page_url=page_url)
        added = self.save_roadwork_events(events)
        return {"parsed_count": len(events), "rows_added": added, "events": [asdict(e) for e in events]}

    def ingest_roadwork_json(self, payload: Any, source_url: str = "") -> dict[str, Any]:
        events = extract_roadwork_events_from_json(payload, source_url=source_url)
        added = self.save_roadwork_events(events)
        return {"parsed_count": len(events), "rows_added": added, "events": [asdict(e) for e in events]}

    def sync_roadwork_from_portal_events(self) -> int:
        """Parse any existing rows in portal_incidents_events into roadwork_events_parsed."""
        with self._lock, self._connect() as conn:
            raw_rows = conn.execute(
                "SELECT title, description, route_id, km_post, source_url, scraped_at "
                "FROM portal_incidents_events"
            ).fetchall()
        events: list[ParsedRoadworkEvent] = []
        for title, desc, route_id, km_post, src_url, scraped_at in raw_rows:
            ts = scraped_at.isoformat() if hasattr(scraped_at, "isoformat") else utc_now_iso()
            parsed = parse_thai_roadwork_text(
                title=title or "",
                body_text=f"{title or ''} {desc or ''}",
                source_url=src_url or "",
                source_type="portal_event",
                scraped_at=ts,
            )
            for ev in parsed:
                if ev.route_id is None and route_id:
                    ev.route_id = route_id
                if ev.km_start is None and km_post is not None:
                    ev.km_start = float(km_post)
                    ev.km_end = float(km_post)
                events.append(ev)
        return self.save_roadwork_events(events)

    def _load_source_frames(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        with self._lock, self._connect() as conn:
            aadt_df = conn.execute(
                "SELECT route_id, control_section, route_name, survey_point, province, "
                "year_be, year_ce, aadt_total, light_truck, medium_truck, heavy_truck, "
                "semi_trailer, full_trailer, heavy_truck_share_pct, km_start, km_end "
                "FROM aadt_traffic_counts WHERE route_id IS NOT NULL"
            ).df()
            ws_df = conn.execute(
                "SELECT route_id, COUNT(*) AS ws_count FROM weight_stations "
                "WHERE route_id IS NOT NULL GROUP BY route_id"
            ).df()
            rw_df = conn.execute(
                "SELECT event_hash, route_id, km_start, km_end, event_category, severity, "
                "is_maintenance_related, is_weather_related, title, date_range_text, "
                "matched_keywords_json, confidence, source_url, scraped_at "
                "FROM roadwork_events_parsed"
            ).df()
        return aadt_df, ws_df, rw_df

    @staticmethod
    def _classify_drop(
        route_events: list[dict[str, Any]],
        seg_km_start: float | None,
        seg_km_end: float | None,
        km_buffer: float,
    ) -> tuple[str, bool, list[dict[str, Any]]]:
        matched = [
            ev
            for ev in route_events
            if _ranges_overlap(ev.get("km_start"), ev.get("km_end"), seg_km_start, seg_km_end, km_buffer)
        ]
        if any(ev.get("is_maintenance_related") for ev in matched):
            return "MAINTENANCE_DISRUPTION", True, matched
        if any(ev.get("is_weather_related") for ev in matched):
            return "WEATHER_DISRUPTION", False, matched
        return "TRUE_ECONOMIC_SLOWDOWN", False, matched

    def compute_corridor_pulse(self, persist: bool = True) -> dict[str, Any]:
        """Compute Corridor Freight Momentum and anomalies for all routes (prioritizing 212, 2, 7, 4)."""
        self.sync_roadwork_from_portal_events()
        aadt_df, ws_df, rw_df = self._load_source_frames()
        computed_at = utc_now_iso()

        ws_counts: dict[str, int] = {}
        if not ws_df.empty:
            for r in ws_df.to_dict(orient="records"):
                raw_rid = str(r["route_id"])
                cnt = int(r["ws_count"])
                ws_counts[raw_rid] = ws_counts.get(raw_rid, 0) + cnt
                # Link Motorway M7 <-> Route 7 (and M9 <-> Route 9) for unified corridor counts.
                if raw_rid.upper().startswith("M") and raw_rid[1:].isdigit():
                    bare = raw_rid[1:]
                    ws_counts[bare] = ws_counts.get(bare, 0) + cnt
        rw_by_route: dict[str, list[dict[str, Any]]] = {}
        if not rw_df.empty:
            for rec in rw_df.to_dict(orient="records"):
                rid = rec.get("route_id")
                if rid is None or (isinstance(rid, float) and pd.isna(rid)):
                    continue
                ev_dict = {
                    "event_hash": rec["event_hash"],
                    "route_id": str(rid),
                    "km_start": None if pd.isna(rec["km_start"]) else float(rec["km_start"]),
                    "km_end": None if pd.isna(rec["km_end"]) else float(rec["km_end"]),
                    "event_category": rec["event_category"],
                    "severity": rec["severity"],
                    "is_maintenance_related": bool(rec["is_maintenance_related"]),
                    "is_weather_related": bool(rec["is_weather_related"]),
                    "title": rec["title"],
                    "date_range_text": rec["date_range_text"],
                    "matched_keywords": json.loads(rec["matched_keywords_json"] or "[]"),
                    "confidence": float(rec["confidence"] or 0.0),
                    "source_url": rec["source_url"],
                }
                rw_by_route.setdefault(str(rid), []).append(ev_dict)

        if not aadt_df.empty:
            aadt_df["route_id"] = aadt_df["route_id"].astype(str)
            for col in ("aadt_total", "light_truck", "medium_truck", "heavy_truck", "semi_trailer", "full_trailer", "heavy_truck_share_pct"):
                aadt_df[col] = pd.to_numeric(aadt_df[col], errors="coerce")
            aadt_df["heavy_vehicles"] = (
                aadt_df["heavy_truck"].fillna(0.0)
                + aadt_df["semi_trailer"].fillna(0.0)
                + aadt_df["full_trailer"].fillna(0.0)
            )
            aadt_df["all_trucks"] = (
                aadt_df["light_truck"].fillna(0.0)
                + aadt_df["medium_truck"].fillna(0.0)
                + aadt_df["heavy_vehicles"]
            )
            aadt_df["sec_key"] = aadt_df["control_section"].fillna("__ALL__").astype(str)

        all_routes = set(self.priority_corridors.keys())
        if not aadt_df.empty:
            all_routes.update(aadt_df["route_id"].unique().tolist())

        corridor_rows: list[dict[str, Any]] = []
        anomaly_rows: list[dict[str, Any]] = []

        for rid in all_routes:
            pmeta = self.priority_corridors.get(rid)
            is_priority = pmeta is not None
            priority_rank = int(pmeta["priority_rank"]) if pmeta else None
            name_en = pmeta["name_en"] if pmeta else f"Highway Route {rid}"
            name_th = pmeta["name_th"] if pmeta else f"ทล.{rid}"
            hub = pmeta["hub"] if pmeta else None
            ctype = pmeta["corridor_type"] if pmeta else "national_highway"
            border_or_port = pmeta["border_or_port"] if pmeta else None
            route_events = rw_by_route.get(rid, [])
            active_maint = sum(1 for e in route_events if e["is_maintenance_related"])
            active_weather = sum(1 for e in route_events if e["is_weather_related"])
            ws_cnt = ws_counts.get(rid, 0)

            sub = aadt_df[aadt_df["route_id"] == rid] if not aadt_df.empty else pd.DataFrame()
            if sub.empty:
                corridor_rows.append(
                    {
                        "corridor_key": f"route_{rid}",
                        "route_id": rid,
                        "priority_rank": priority_rank,
                        "is_priority_corridor": is_priority,
                        "corridor_name_en": name_en,
                        "corridor_name_th": name_th,
                        "hub": hub,
                        "corridor_type": ctype,
                        "border_or_port": border_or_port,
                        "latest_year_be": None,
                        "latest_year_ce": None,
                        "baseline_years_json": "[]",
                        "matched_sections_count": 0,
                        "total_latest_sections": 0,
                        "aadt_latest_total": None,
                        "aadt_baseline_avg_total": None,
                        "aadt_change_pct": None,
                        "heavy_latest_total": None,
                        "heavy_baseline_avg_total": None,
                        "all_trucks_latest_total": None,
                        "all_trucks_baseline_avg_total": None,
                        "freight_momentum_pct": None,
                        "heavy_share_latest_pct": None,
                        "heavy_share_baseline_pct": None,
                        "heavy_share_delta_pp": None,
                        "momentum_score": None,
                        "weight_station_count": ws_cnt,
                        "active_roadwork_count": active_maint,
                        "active_weather_count": active_weather,
                        "segment_anomaly_count": 0,
                        "signal": "NO_DATA",
                        "attribution_reason": "No AADT records loaded for route",
                        "baseline_method": "none",
                        "computed_at": computed_at,
                    }
                )
                continue

            years = sorted(int(y) for y in sub["year_be"].dropna().unique().tolist())
            latest_year = years[-1]
            prior_years = years[:-1]
            latest_df = sub[sub["year_be"] == latest_year].copy()
            total_latest_sections = int(latest_df["sec_key"].nunique())

            # Collapse duplicate observations per section-year (average if multiple survey points).
            latest_sec = (
                latest_df.groupby("sec_key", as_index=False)
                .agg(
                    aadt_total=("aadt_total", "sum"),
                    heavy_vehicles=("heavy_vehicles", "sum"),
                    all_trucks=("all_trucks", "sum"),
                    km_start=("km_start", "min"),
                    km_end=("km_end", "max"),
                    survey_point=("survey_point", "first"),
                )
            )

            matched_sections_count = 0
            baseline_method = "single_year_only"
            aadt_base_total: float | None = None
            heavy_base_total: float | None = None
            all_trucks_base_total: float | None = None
            aadt_latest_total = float(latest_sec["aadt_total"].sum())
            heavy_latest_total = float(latest_sec["heavy_vehicles"].sum())
            all_trucks_latest_total = float(latest_sec["all_trucks"].sum())
            seg_anomaly_count = 0

            if prior_years:
                prior_df = sub[sub["year_be"].isin(prior_years)].copy()
                prior_sec_yr = (
                    prior_df.groupby(["sec_key", "year_be"], as_index=False)
                    .agg(
                        aadt_total=("aadt_total", "sum"),
                        heavy_vehicles=("heavy_vehicles", "sum"),
                        all_trucks=("all_trucks", "sum"),
                    )
                )
                prior_sec_avg = (
                    prior_sec_yr.groupby("sec_key", as_index=False)
                    .agg(
                        aadt_base=("aadt_total", "mean"),
                        heavy_base=("heavy_vehicles", "mean"),
                        all_trucks_base=("all_trucks", "mean"),
                        base_years_cnt=("year_be", "nunique"),
                    )
                )
                merged = latest_sec.merge(prior_sec_avg, on="sec_key", how="inner")

                if not merged.empty:
                    baseline_method = "matched_control_sections"
                    matched_sections_count = int(len(merged))
                    aadt_latest_total = float(merged["aadt_total"].sum())
                    heavy_latest_total = float(merged["heavy_vehicles"].sum())
                    all_trucks_latest_total = float(merged["all_trucks"].sum())
                    aadt_base_total = float(merged["aadt_base"].sum())
                    heavy_base_total = float(merged["heavy_base"].sum())
                    all_trucks_base_total = float(merged["all_trucks_base"].sum())

                    # Segment-level anomaly detection on matched sections.
                    for seg in merged.to_dict(orient="records"):
                        s_heavy_chg = _pct_change(seg["heavy_vehicles"], seg["heavy_base"])
                        s_aadt_chg = _pct_change(seg["aadt_total"], seg["aadt_base"])
                        drop_metric = s_heavy_chg if s_heavy_chg is not None else s_aadt_chg
                        if drop_metric is not None and drop_metric <= self.slowdown_threshold_pct:
                            # Require non-trivial baseline (>=50 heavy vehicles or >=500 AADT) to skip noise.
                            if seg["heavy_base"] < 50 and seg["aadt_base"] < 500:
                                continue
                            km_lo = None if pd.isna(seg["km_start"]) else float(seg["km_start"])
                            km_hi = None if pd.isna(seg["km_end"]) else float(seg["km_end"])
                            cls, is_maint_exp, matched_evs = self._classify_drop(
                                route_events, km_lo, km_hi, self.roadwork_km_buffer
                            )
                            seg_anomaly_count += 1
                            summary = (
                                f"Route {rid} sec {seg['sec_key']}: heavy {s_heavy_chg:+.1f}% "
                                f"vs baseline ({latest_year} vs {prior_years}) -> {cls}"
                                if s_heavy_chg is not None
                                else f"Route {rid} sec {seg['sec_key']}: AADT {s_aadt_chg:+.1f}% -> {cls}"
                            )
                            anomaly_rows.append(
                                {
                                    "anomaly_hash": compute_record_hash(
                                        "anomaly", "segment", rid, seg["sec_key"], latest_year, cls
                                    ),
                                    "scope": "segment",
                                    "route_id": rid,
                                    "control_section": seg["sec_key"] if seg["sec_key"] != "__ALL__" else None,
                                    "survey_point": seg["survey_point"],
                                    "corridor_name_en": name_en,
                                    "is_priority_corridor": is_priority,
                                    "km_start": km_lo,
                                    "km_end": km_hi,
                                    "latest_year_be": latest_year,
                                    "baseline_years_json": json.dumps(prior_years),
                                    "heavy_latest": round(float(seg["heavy_vehicles"]), 1),
                                    "heavy_baseline_avg": round(float(seg["heavy_base"]), 1),
                                    "heavy_change_pct": s_heavy_chg,
                                    "aadt_latest": round(float(seg["aadt_total"]), 1),
                                    "aadt_baseline_avg": round(float(seg["aadt_base"]), 1),
                                    "aadt_change_pct": s_aadt_chg,
                                    "classification": cls,
                                    "is_maintenance_explained": is_maint_exp,
                                    "matched_event_count": len(matched_evs),
                                    "matched_events_json": json.dumps(matched_evs[:5], ensure_ascii=False),
                                    "summary_text": summary,
                                    "detected_at": computed_at,
                                }
                            )
                else:
                    baseline_method = "route_aggregate_fallback"
                    prior_yr_tot = prior_df.groupby("year_be", as_index=False).agg(
                        aadt_total=("aadt_total", "sum"),
                        heavy_vehicles=("heavy_vehicles", "sum"),
                        all_trucks=("all_trucks", "sum"),
                    )
                    aadt_base_total = float(prior_yr_tot["aadt_total"].mean())
                    heavy_base_total = float(prior_yr_tot["heavy_vehicles"].mean())
                    all_trucks_base_total = float(prior_yr_tot["all_trucks"].mean())

            aadt_chg = _pct_change(aadt_latest_total, aadt_base_total)
            heavy_chg = _pct_change(heavy_latest_total, heavy_base_total)
            heavy_share_latest = (
                round(100.0 * heavy_latest_total / aadt_latest_total, 2)
                if aadt_latest_total > 0
                else None
            )
            heavy_share_base = (
                round(100.0 * heavy_base_total / aadt_base_total, 2)
                if aadt_base_total and aadt_base_total > 0 and heavy_base_total is not None
                else None
            )
            heavy_share_delta = (
                round(heavy_share_latest - heavy_share_base, 2)
                if heavy_share_latest is not None and heavy_share_base is not None
                else None
            )

            momentum_pct = heavy_chg if heavy_chg is not None else aadt_chg
            momentum_score = _clamp(50.0 + momentum_pct * 1.5) if momentum_pct is not None else 50.0

            if momentum_pct is None:
                signal = "BASELINE_ONLY"
                reason = "Single year of AADT data available; awaiting next incremental update"
            elif momentum_pct <= self.slowdown_threshold_pct:
                skip_noise = (
                    not is_priority
                    and (heavy_base_total is None or heavy_base_total < 50)
                    and (aadt_base_total is None or aadt_base_total < 500)
                )
                if skip_noise:
                    signal = "LOW_VOLUME_NOISE"
                    reason = (
                        f"Low-volume route change ({momentum_pct:+.1f}%) below anomaly "
                        f"materiality floor (baseline heavy={heavy_base_total or 0:.0f}, AADT={aadt_base_total or 0:.0f})"
                    )
                else:
                    cls, is_maint_exp, matched_evs = self._classify_drop(
                        route_events, None, None, self.roadwork_km_buffer
                    )
                    if cls == "MAINTENANCE_DISRUPTION":
                        signal = "MAINTENANCE_MASKED"
                        reason = (
                            f"Freight drop ({momentum_pct:+.1f}%) coincides with {len(matched_evs)} "
                            f"roadwork/detour notice(s) on Route {rid}"
                        )
                    elif cls == "WEATHER_DISRUPTION":
                        signal = "WEATHER_DISRUPTION"
                        reason = (
                            f"Freight drop ({momentum_pct:+.1f}%) coincides with flood/weather "
                            f"disruption notice(s) on Route {rid}"
                        )
                    else:
                        signal = "SLOWDOWN"
                        reason = (
                            f"Freight drop ({momentum_pct:+.1f}%) with no matching roadwork or "
                            f"flood notices — flagged as true economic slowdown"
                        )
                    anomaly_rows.append(
                        {
                            "anomaly_hash": compute_record_hash("anomaly", "corridor", rid, latest_year, cls),
                            "scope": "corridor",
                            "route_id": rid,
                            "control_section": None,
                            "survey_point": None,
                            "corridor_name_en": name_en,
                            "is_priority_corridor": is_priority,
                            "km_start": None,
                            "km_end": None,
                            "latest_year_be": latest_year,
                            "baseline_years_json": json.dumps(prior_years),
                            "heavy_latest": round(heavy_latest_total, 1),
                            "heavy_baseline_avg": round(heavy_base_total, 1) if heavy_base_total is not None else None,
                            "heavy_change_pct": heavy_chg,
                            "aadt_latest": round(aadt_latest_total, 1),
                            "aadt_baseline_avg": round(aadt_base_total, 1) if aadt_base_total is not None else None,
                            "aadt_change_pct": aadt_chg,
                            "classification": cls,
                            "is_maintenance_explained": is_maint_exp,
                            "matched_event_count": len(matched_evs),
                            "matched_events_json": json.dumps(matched_evs[:5], ensure_ascii=False),
                            "summary_text": reason,
                            "detected_at": computed_at,
                        }
                    )
            elif momentum_pct >= self.expansion_threshold_pct:
                signal = "EXPANSION"
                reason = (
                    f"Heavy freight volume +{momentum_pct:.1f}% vs {prior_years} baseline"
                    + (f" ({active_maint} active roadwork notice(s))" if active_maint else "")
                )
            else:
                signal = "STABLE"
                reason = (
                    f"Heavy freight volume {momentum_pct:+.1f}% within normal band vs {prior_years}"
                )

            corridor_rows.append(
                {
                    "corridor_key": f"route_{rid}",
                    "route_id": rid,
                    "priority_rank": priority_rank,
                    "is_priority_corridor": is_priority,
                    "corridor_name_en": name_en,
                    "corridor_name_th": name_th,
                    "hub": hub,
                    "corridor_type": ctype,
                    "border_or_port": border_or_port,
                    "latest_year_be": latest_year,
                    "latest_year_ce": latest_year - 543,
                    "baseline_years_json": json.dumps(prior_years),
                    "matched_sections_count": matched_sections_count,
                    "total_latest_sections": total_latest_sections,
                    "aadt_latest_total": round(aadt_latest_total, 1),
                    "aadt_baseline_avg_total": round(aadt_base_total, 1) if aadt_base_total is not None else None,
                    "aadt_change_pct": aadt_chg,
                    "heavy_latest_total": round(heavy_latest_total, 1),
                    "heavy_baseline_avg_total": round(heavy_base_total, 1) if heavy_base_total is not None else None,
                    "all_trucks_latest_total": round(all_trucks_latest_total, 1),
                    "all_trucks_baseline_avg_total": round(all_trucks_base_total, 1) if all_trucks_base_total is not None else None,
                    "freight_momentum_pct": momentum_pct,
                    "heavy_share_latest_pct": heavy_share_latest,
                    "heavy_share_baseline_pct": heavy_share_base,
                    "heavy_share_delta_pp": heavy_share_delta,
                    "momentum_score": momentum_score,
                    "weight_station_count": ws_cnt,
                    "active_roadwork_count": active_maint,
                    "active_weather_count": active_weather,
                    "segment_anomaly_count": seg_anomaly_count,
                    "signal": signal,
                    "attribution_reason": reason,
                    "baseline_method": baseline_method,
                    "computed_at": computed_at,
                }
            )

        # Sort: priority border/logistics corridors first (212, 2, 7, 4), then heavy volume desc.
        corridor_rows.sort(
            key=lambda c: (
                0 if c["is_priority_corridor"] else 1,
                c["priority_rank"] or 999,
                -(c["heavy_latest_total"] or 0.0),
            )
        )
        anomaly_rows.sort(
            key=lambda a: (
                0 if a["scope"] == "corridor" else 1,
                0 if a["is_priority_corridor"] else 1,
                a["heavy_change_pct"] if a["heavy_change_pct"] is not None else (a["aadt_change_pct"] or 0.0),
            )
        )

        if persist:
            self._persist_snapshots(corridor_rows, anomaly_rows)

        return {
            "computed_at": computed_at,
            "corridor_count": len(corridor_rows),
            "priority_corridor_count": sum(1 for c in corridor_rows if c["is_priority_corridor"]),
            "anomaly_count": len(anomaly_rows),
            "roadwork_events_count": int(len(rw_df)),
            "corridors": corridor_rows,
            "anomalies": anomaly_rows,
        }

    def _persist_snapshots(
        self,
        corridor_rows: list[dict[str, Any]],
        anomaly_rows: list[dict[str, Any]],
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM corridor_pulse_scores").fetchall()
            if corridor_rows:
                cdf = pd.DataFrame(corridor_rows).drop_duplicates(subset=["corridor_key"])
                cdf["computed_at"] = pd.to_datetime(cdf["computed_at"], utc=True)
                cols = list(cdf.columns)
                col_list = ", ".join(cols)
                conn.register("_stg_corridors", cdf)
                try:
                    conn.execute(
                        f"INSERT INTO corridor_pulse_scores ({col_list}) SELECT {col_list} FROM _stg_corridors"
                    ).fetchall()
                finally:
                    conn.unregister("_stg_corridors")

            conn.execute("DELETE FROM traffic_anomalies").fetchall()
            if anomaly_rows:
                adf = pd.DataFrame(anomaly_rows).drop_duplicates(subset=["anomaly_hash"])
                adf["detected_at"] = pd.to_datetime(adf["detected_at"], utc=True)
                cols = list(adf.columns)
                col_list = ", ".join(cols)
                conn.register("_stg_anomalies", adf)
                try:
                    conn.execute(
                        f"INSERT INTO traffic_anomalies ({col_list}) SELECT {col_list} FROM _stg_anomalies"
                    ).fetchall()
                finally:
                    conn.unregister("_stg_anomalies")

    def get_corridors(
        self,
        priority_only: bool = False,
        route_id: str | None = None,
        refresh_if_empty: bool = True,
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM corridor_pulse_scores").fetchall()[0][0]
        if cnt == 0 and refresh_if_empty:
            self.compute_corridor_pulse(persist=True)

        clauses: list[str] = []
        params: list[Any] = []
        if priority_only:
            clauses.append("is_priority_corridor = TRUE")
        if route_id:
            norm = normalize_route_id(route_id) or str(route_id)
            clauses.append("route_id = ?")
            params.append(norm)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM corridor_pulse_scores {where} "
            "ORDER BY CASE WHEN is_priority_corridor THEN 0 ELSE 1 END, "
            "COALESCE(priority_rank, 999), COALESCE(heavy_latest_total, 0) DESC"
        )
        with self._lock, self._connect() as conn:
            df = conn.execute(sql, params).df()
        return self._df_to_clean_records(df)

    def get_anomalies(
        self,
        classification: str | None = None,
        route_id: str | None = None,
        scope: str | None = None,
        min_drop_pct: float | None = None,
        refresh_if_empty: bool = True,
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM corridor_pulse_scores").fetchall()[0][0]
        if cnt == 0 and refresh_if_empty:
            self.compute_corridor_pulse(persist=True)

        clauses: list[str] = []
        params: list[Any] = []
        if classification:
            clauses.append("classification = ?")
            params.append(classification.upper())
        if route_id:
            norm = normalize_route_id(route_id) or str(route_id)
            clauses.append("route_id = ?")
            params.append(norm)
        if scope:
            clauses.append("scope = ?")
            params.append(scope.lower())
        if min_drop_pct is not None:
            cutoff = -abs(float(min_drop_pct))
            clauses.append("COALESCE(heavy_change_pct, aadt_change_pct) <= ?")
            params.append(cutoff)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM traffic_anomalies {where} "
            "ORDER BY CASE WHEN scope = 'corridor' THEN 0 ELSE 1 END, "
            "CASE WHEN is_priority_corridor THEN 0 ELSE 1 END, "
            "COALESCE(heavy_change_pct, aadt_change_pct, 0) ASC"
        )
        with self._lock, self._connect() as conn:
            df = conn.execute(sql, params).df()
        return self._df_to_clean_records(df)

    def get_roadwork_events(self, route_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if route_id:
            norm = normalize_route_id(route_id) or str(route_id)
            clauses.append("route_id = ?")
            params.append(norm)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM roadwork_events_parsed {where} ORDER BY scraped_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock, self._connect() as conn:
            df = conn.execute(sql, params).df()
        return self._df_to_clean_records(df)

    @staticmethod
    def _df_to_clean_records(df: pd.DataFrame) -> list[dict[str, Any]]:
        if df.empty:
            return []
        records: list[dict[str, Any]] = []
        for row in df.to_dict(orient="records"):
            cleaned: dict[str, Any] = {}
            for k, v in row.items():
                if v is None or (isinstance(v, float) and pd.isna(v)):
                    cleaned[k] = None
                elif hasattr(v, "isoformat"):
                    cleaned[k] = v.isoformat()
                elif k.endswith("_json") and isinstance(v, str):
                    try:
                        cleaned[k[:-5]] = json.loads(v)
                    except json.JSONDecodeError:
                        cleaned[k] = v
                else:
                    cleaned[k] = v
            records.append(cleaned)
        return records


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = EconomicPulseAnalytics()
    result = engine.compute_corridor_pulse(persist=True)
    summary = {
        "computed_at": result["computed_at"],
        "corridor_count": result["corridor_count"],
        "anomaly_count": result["anomaly_count"],
        "roadwork_events_count": result["roadwork_events_count"],
        "priority_corridors": [
            {
                "route_id": c["route_id"],
                "name": c["corridor_name_en"],
                "latest_year_be": c["latest_year_be"],
                "matched_sections": c["matched_sections_count"],
                "heavy_latest": c["heavy_latest_total"],
                "heavy_baseline": c["heavy_baseline_avg_total"],
                "momentum_pct": c["freight_momentum_pct"],
                "momentum_score": c["momentum_score"],
                "weight_stations": c["weight_station_count"],
                "signal": c["signal"],
            }
            for c in result["corridors"]
            if c["is_priority_corridor"]
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
