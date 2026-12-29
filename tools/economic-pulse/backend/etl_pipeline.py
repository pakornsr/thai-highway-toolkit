"""Unified ETL & LRS Normalization Pipeline for DuckDB.

Cleans Thai text encodings (UTF-8 / UTF-8-SIG / TIS-620 / CP874 fallback),
normalizes Thailand DOH Route IDs and KM posts (Linear Referencing System - LRS),
computes deterministic record hashes for idempotent deduplication, and loads
all harvested Open Data files, Playwright XHR captures, and parsed PDF/Excel
report tables into DuckDB with `scraped_at` timestamp and `source_url` lineage.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import threading
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
import duckdb
import pandas as pd

from backend.config import DEFAULT_DB_PATH, MANIFEST_DIR, ScraperConfig
from backend.scrapers.doh_portal_scraper import flatten_payload_to_events
from backend.scrapers.http_client import utc_now_iso
from backend.scrapers.open_data_harvester import extract_year_be
from backend.scrapers.report_pdf_extractor import (
    decode_text_bytes,
    parse_csv_bytes,
    parse_excel_file,
)

logger = logging.getLogger(__name__)

_DB_LOCKS_GUARD = threading.Lock()
_DB_LOCKS: dict[str, threading.RLock] = {}


def get_db_lock(db_path: Path | str) -> threading.RLock:
    """Return a shared re-entrant lock per DuckDB file path for safe multi-thread access."""
    key = str(Path(db_path).resolve())
    with _DB_LOCKS_GUARD:
        if key not in _DB_LOCKS:
            _DB_LOCKS[key] = threading.RLock()
        return _DB_LOCKS[key]


# Thai numeral translation map (๐-๙ -> 0-9).
THAI_DIGIT_TRANS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060]")
MULTI_SPACE_RE = re.compile(r"\s+")

# Patterns for Thailand highway Route ID normalization.
MOTORWAY_RE = re.compile(
    r"^(?:ทางหลวงพิเศษระหว่างเมืองหมายเลข|ทางหลวงพิเศษหมายเลข|ทล\.?\s*พ\.?|motorway|m)\s*\.?\s*0*(\d+[a-z]?)\b",
    re.IGNORECASE,
)
ASIAN_HWY_RE = re.compile(r"^(?:ah|ทางหลวงเอเชีย)\s*\.?\s*0*(\d+)\b", re.IGNORECASE)
DOH_PREFIX_RE = re.compile(
    r"^(?:ทางหลวงแผ่นดินหมายเลข|ทางหลวงหมายเลข|สายทางหมายเลข|ทางหลวงสาย|ทางหลวง|ทล\.?|สาย|route|hwy|highway|rt\.?|no\.?)\s*[:.]?\s*",
    re.IGNORECASE,
)
LEADING_ROUTE_NUM_RE = re.compile(r"^0*(\d{1,5})(?:\.0+)?(?:[A-Za-zก-ฮ]{0,2})?(?:\b|$)")
EMBEDDED_DOH_ROUTE_RE = re.compile(
    r"(?:ทางหลวงแผ่นดินหมายเลข|ทางหลวงหมายเลข|ทล\.?)\s*0*(\d{1,4})\b",
    re.IGNORECASE,
)
KM_PLUS_RE = re.compile(r"(?:กม\.?|km\.?)?\s*(\d{1,4})\s*\+\s*(\d{1,3})", re.IGNORECASE)
KM_DEC_RE = re.compile(r"(?:กม\.?|km\.?)\s*(\d{1,4}(?:\.\d{1,3})?)", re.IGNORECASE)
CONTROL_SECTION_RE = re.compile(r"^(\d{1,4})(?:\.0+)?$")


def thai_digits_to_arabic(text: str) -> str:
    return text.translate(THAI_DIGIT_TRANS)


def _repair_latin1_mojibake(text: str) -> str:
    """Attempt repair when UTF-8 Thai bytes were mistakenly decoded as Latin-1."""
    if text.count("à¸") + text.count("à¹") >= 2:
        try:
            repaired = text.encode("latin-1").decode("utf-8")
            if any("\u0e00" <= ch <= "\u0e7f" for ch in repaired):
                return repaired
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return text


def decode_bytes_thai(raw: bytes) -> str:
    """Decode bytes using UTF-8-SIG, UTF-8, TIS-620/CP874, then charset-normalizer fallback."""
    text, _ = decode_text_bytes(raw)
    return text


def clean_thai_text(value: Any, convert_digits: bool = False) -> str | None:
    """Clean Thai strings: repair mojibake, normalize Unicode NFC, strip zero-width chars."""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    text = str(value)
    text = _repair_latin1_mojibake(text)
    text = unicodedata.normalize("NFC", text)
    text = ZERO_WIDTH_RE.sub("", text)
    text = MULTI_SPACE_RE.sub(" ", text).strip()
    if convert_digits:
        text = thai_digits_to_arabic(text)
    return text if text != "" else None


def normalize_route_id(raw: Any) -> str | None:
    """Normalize Thai DOH Route IDs into canonical LRS identifiers.

    Examples:
        "ทล.212" -> "212"
        "ทล. 212" -> "212"
        "ทางหลวงหมายเลข 212" -> "212"
        "ทางหลวงแผ่นดินหมายเลข 0212" -> "212"
        "0212" -> "212"
        "212.0" -> "212"
        "ทล.๒๑๒" -> "212"
        "ทางหลวงพิเศษหมายเลข 7" -> "M7"
        "M09" -> "M9"
        "AH01" -> "AH1"
    """
    cleaned = clean_thai_text(raw, convert_digits=True)
    if not cleaned:
        return None

    m_mw = MOTORWAY_RE.match(cleaned)
    if m_mw:
        return f"M{m_mw.group(1).upper()}"

    m_ah = ASIAN_HWY_RE.match(cleaned)
    if m_ah:
        return f"AH{m_ah.group(1)}"

    stripped = DOH_PREFIX_RE.sub("", cleaned).strip()
    m_num = LEADING_ROUTE_NUM_RE.match(stripped)
    if m_num:
        digits = m_num.group(1)
        if digits == "0":
            return None
        # Keep pure route number (e.g., "0212" -> "212").
        return digits

    # Fallback: extract embedded "ทล.212" or "ทางหลวงหมายเลข 304" from longer text.
    m_emb = EMBEDDED_DOH_ROUTE_RE.search(cleaned)
    if m_emb:
        return m_emb.group(1)

    return None


def extract_route_from_text(text: Any) -> str | None:
    """Extract a normalized Route ID from free-text announcements or station descriptions."""
    cleaned = clean_thai_text(text, convert_digits=True)
    if not cleaned:
        return None
    m_mw = re.search(
        r"(?:ทางหลวงพิเศษ(?:ระหว่างเมือง)?หมายเลข|ทล\.?\s*พ\.?)\s*0*(\d+)",
        cleaned,
    )
    if m_mw:
        return f"M{m_mw.group(1)}"
    m_emb = EMBEDDED_DOH_ROUTE_RE.search(cleaned)
    if m_emb:
        return m_emb.group(1)
    return None


def normalize_control_section(raw: Any) -> str | None:
    """Normalize DOH control section code (e.g. '100' or '0100.0' -> '0100')."""
    cleaned = clean_thai_text(raw, convert_digits=True)
    if not cleaned:
        return None
    m = CONTROL_SECTION_RE.match(cleaned)
    if m:
        return m.group(1).zfill(4)
    return cleaned


def parse_km_post(raw: Any) -> float | None:
    """Parse Thai highway KM post notation (e.g., 'กม.248+145' -> 248.145)."""
    cleaned = clean_thai_text(raw, convert_digits=True)
    if not cleaned:
        return None
    m_plus = KM_PLUS_RE.search(cleaned)
    if m_plus:
        km = int(m_plus.group(1))
        meters = int(m_plus.group(2))
        return round(km + (meters / 1000.0), 3)
    m_dec = KM_DEC_RE.search(cleaned)
    if m_dec:
        return round(float(m_dec.group(1)), 3)
    num = parse_number(cleaned)
    if num is not None and 0.0 <= num <= 3000.0:
        return round(num, 3)
    return None


def parse_number(raw: Any) -> float | None:
    """Parse Thai/comma-formatted numeric string to float, returning None if invalid."""
    cleaned = clean_thai_text(raw, convert_digits=True)
    if not cleaned:
        return None
    if cleaned.lower() in {"-", "--", "n/a", "na", "null", "none", "nan", "."}:
        return None
    cleaned = cleaned.replace(",", "").replace("%", "").strip()
    try:
        val = float(cleaned)
        if pd.isna(val):
            return None
        return val
    except ValueError:
        return None


def parse_int(raw: Any) -> int | None:
    val = parse_number(raw)
    if val is None:
        return None
    return int(round(val))


def normalize_year_be_ce(raw: Any, fallback_text: str = "") -> tuple[int | None, int | None]:
    """Return (year_be, year_ce) handling Buddhist Era (2568) and Common Era (2025)."""
    val = parse_int(raw)
    if val is None and fallback_text:
        val = extract_year_be(fallback_text)
    if val is None:
        return None, None
    if 2400 <= val <= 2700:
        return val, val - 543
    if 1900 <= val <= 2100:
        return val + 543, val
    if 50 <= val <= 99:
        be = 2500 + val
        return be, be - 543
    return None, None


def compute_record_hash(*parts: Any) -> str:
    """Deterministic SHA-256 hash over canonical business key fields (excludes scraped_at)."""
    normalized = json.dumps(
        ["" if p is None else str(p) for p in parts],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _compact_header(header: str) -> str:
    """Lowercase and strip all whitespace/punctuation gaps for resilient Thai column matching."""
    cleaned = clean_thai_text(header) or ""
    return re.sub(r"\s+", "", cleaned).lower()


def _match_column(
    columns: list[str],
    patterns: tuple[str, ...],
    exclude_substrings: tuple[str, ...] = (),
    already_used: set[str] | None = None,
) -> str | None:
    """Find first column matching any pattern (whitespace-insensitive for Thai Excel headers)."""
    norm_cols = [(c, _compact_header(c)) for c in columns if not (already_used and c in already_used)]
    excl = tuple(re.sub(r"\s+", "", e).lower() for e in exclude_substrings)

    def _allowed(low: str) -> bool:
        return not any(e in low for e in excl)

    for pat in patterns:
        p = re.sub(r"\s+", "", pat).lower()
        for orig, low in norm_cols:
            if p == low and _allowed(low):
                return orig
    for pat in patterns:
        p = re.sub(r"\s+", "", pat).lower()
        for orig, low in norm_cols:
            if p in low and _allowed(low):
                return orig
    return None


def _build_col_map(
    columns: list[str],
    specs: dict[str, tuple[str, ...]],
    excludes: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, str | None]:
    used: set[str] = set()
    mapping: dict[str, str | None] = {}
    excl_map = excludes or {}
    for field_name, pats in specs.items():
        col = _match_column(
            columns,
            pats,
            exclude_substrings=excl_map.get(field_name, ()),
            already_used=used,
        )
        mapping[field_name] = col
        if col is not None:
            used.add(col)
    return mapping


AADT_COL_SPECS: dict[str, tuple[str, ...]] = {
    "route": ("ทางหลวงสาย", "หมายเลขทางหลวง", "สายทาง", "route_id", "route_no", "route", "ทล."),
    "control_section": ("ตอนควบคุม", "control_section", "ตอนที่", "section"),
    "route_name": ("ชื่อสายทาง", "ชื่อตอน", "สายทางชื่อ", "route_name"),
    "survey_point": ("จุดสำรวจ", "ตำแหน่งสำรวจ", "survey_point", "station", "จุดนับ"),
    "province": ("จังหวัด", "province", "changwat"),
    "highway_district": ("แขวงทางหลวง", "สำนักงานทางหลวง", "district", "doh_district"),
    "year": ("ปี", "พ.ศ.", "year", "fiscal_year"),
    "km_start": ("กม.เริ่มต้น", "km_start", "จากกม", "กม.เริ่ม"),
    "km_end": ("กม.สิ้นสุด", "km_end", "ถึงกม", "กม.จบ"),
    "car_le7": ("รถยนต์นั่ง(ไม่เกิน7คน)", "ไม่เกิน7คน", "car_le7", "pc_le7"),
    "car_gt7": ("รถยนต์นั่ง(เกิน7คน)", "เกิน7คน", "car_gt7", "pc_gt7"),
    "light_bus": ("รถโดยสารขนาดเล็ก", "light_bus"),
    "medium_bus": ("รถโดยสารขนาดกลาง", "medium_bus"),
    "heavy_bus": ("รถโดยสารขนาดใหญ่", "heavy_bus"),
    "light_truck": ("รถบรรทุกขนาดเล็ก", "4ล้อ", "light_truck"),
    "medium_truck": ("รถบรรทุกขนาด2เพลา", "2เพลา", "6ล้อ", "รถบรรทุกขนาดกลาง", "medium_truck"),
    "heavy_truck": ("รถบรรทุกขนาด3เพลา", "3เพลา", "10ล้อ", "รถบรรทุกขนาดใหญ่", "heavy_truck"),
    "semi_trailer": ("รถบรรทุกกึ่งพ่วง", "กึ่งพ่วง", "semi_trailer"),
    "full_trailer": ("รถบรรทุกพ่วง", "รถพ่วง", "full_trailer"),
    "motorcycle": ("สามล้อเครื่องและจักรยานยนต์", "รถจักรยานยนต์", "จักรยานยนต์", "motorcycle"),
    "aadt_total": ("รวมทั้งสิ้น", "ปริมาณจราจรเฉลี่ย", "รวมรถทุกชนิด", "รวม", "aadt", "adt", "total"),
    "pcu_total": ("pcu", "หน่วยรถนั่งส่วนบุคคล"),
    "heavy_truck_share": ("%ของยานยนต์หนัก", "%รถบรรทุกหนัก", "ร้อยละรถบรรทุกหนัก", "%ของรถหนัก", "heavy_truck_pct"),
}

AADT_COL_EXCLUDES: dict[str, tuple[str, ...]] = {
    "route": ("ชื่อ",),
    "heavy_truck": ("กึ่งพ่วง", "พ่วง", "มากกว่า3เพลา"),
    "full_trailer": ("กึ่งพ่วง",),
    "aadt_total": ("%", "ร้อยละ", "ไม่เกิน", "เกิน"),
}

WEIGHT_STATION_COL_SPECS: dict[str, tuple[str, ...]] = {
    "station_id": ("รหัสสถานี", "station_id", "station_code", "id"),
    "station_name": ("ชื่อสถานี", "สถานีตรวจสอบน้ำหนัก", "station_name", "name"),
    "route": ("ทางหลวงสาย", "หมายเลขทางหลวง", "route_id", "route", "ทล."),
    "km_post": ("กม.", "หลักกม", "km_post", "km"),
    "direction": ("ทิศทาง", "ขาเข้า", "direction", "side"),
    "province": ("จังหวัด", "province"),
    "district": ("อำเภอ", "district", "amphoe"),
    "highway_office": ("สำนักงานทางหลวง", "แขวงทางหลวง", "office"),
    "station_type": ("ประเภทสถานี", "type", "รูปแบบ"),
    "latitude": ("latitude", "lat", "ละติจูด", "y"),
    "longitude": ("longitude", "lon", "lng", "ลองจิจูด", "x"),
}

NETWORK_COL_SPECS: dict[str, tuple[str, ...]] = {
    "route": ("ทางหลวงสาย", "หมายเลขทางหลวง", "route_id", "route", "สายทาง"),
    "control_section": ("ตอนควบคุม", "control_section", "ตอน"),
    "route_name": ("ชื่อสายทาง", "ชื่อตอน", "route_name"),
    "province": ("จังหวัด", "province"),
    "year": ("ปี", "พ.ศ.", "year"),
    "length_km": ("ระยะทาง", "ความยาว", "length_km", "distance", "length"),
    "surface_type": ("ผิวทาง", "ลักษณะผิวทาง", "surface"),
    "lane_count": ("ช่องจราจร", "lane"),
}


SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id VARCHAR PRIMARY KEY,
    mode VARCHAR,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    status VARCHAR,
    stats_json VARCHAR
);

CREATE TABLE IF NOT EXISTS raw_ingest_catalog (
    record_hash VARCHAR PRIMARY KEY,
    source_module VARCHAR,
    dataset_id VARCHAR,
    dataset_title VARCHAR,
    category VARCHAR,
    resource_name VARCHAR,
    file_format VARCHAR,
    local_path VARCHAR,
    row_count BIGINT,
    status VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS aadt_traffic_counts (
    record_hash VARCHAR PRIMARY KEY,
    route_id VARCHAR,
    route_id_raw VARCHAR,
    control_section VARCHAR,
    route_name VARCHAR,
    survey_point VARCHAR,
    province VARCHAR,
    highway_district VARCHAR,
    year_be INTEGER,
    year_ce INTEGER,
    aadt_total DOUBLE,
    pcu_total DOUBLE,
    car_le7 DOUBLE,
    car_gt7 DOUBLE,
    light_bus DOUBLE,
    medium_bus DOUBLE,
    heavy_bus DOUBLE,
    light_truck DOUBLE,
    medium_truck DOUBLE,
    heavy_truck DOUBLE,
    semi_trailer DOUBLE,
    full_trailer DOUBLE,
    motorcycle DOUBLE,
    heavy_truck_share_pct DOUBLE,
    km_start DOUBLE,
    km_end DOUBLE,
    extra_json VARCHAR,
    source_module VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS weight_stations (
    record_hash VARCHAR PRIMARY KEY,
    station_id VARCHAR,
    station_name VARCHAR,
    route_id VARCHAR,
    route_id_raw VARCHAR,
    km_post_raw VARCHAR,
    km_post DOUBLE,
    direction VARCHAR,
    province VARCHAR,
    district VARCHAR,
    highway_office VARCHAR,
    station_type VARCHAR,
    latitude DOUBLE,
    longitude DOUBLE,
    extra_json VARCHAR,
    source_module VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS highway_network_segments (
    record_hash VARCHAR PRIMARY KEY,
    route_id VARCHAR,
    route_id_raw VARCHAR,
    control_section VARCHAR,
    route_name VARCHAR,
    province VARCHAR,
    year_be INTEGER,
    year_ce INTEGER,
    length_km DOUBLE,
    surface_type VARCHAR,
    lane_count INTEGER,
    geometry_geojson VARCHAR,
    extra_json VARCHAR,
    source_module VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS portal_incidents_events (
    record_hash VARCHAR PRIMARY KEY,
    event_type VARCHAR,
    external_id VARCHAR,
    title VARCHAR,
    description VARCHAR,
    route_id VARCHAR,
    route_id_raw VARCHAR,
    km_post DOUBLE,
    latitude DOUBLE,
    longitude DOUBLE,
    severity VARCHAR,
    event_time VARCHAR,
    image_or_stream_url VARCHAR,
    raw_json VARCHAR,
    source_module VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS extracted_report_tables (
    record_hash VARCHAR PRIMARY KEY,
    document_title VARCHAR,
    page_or_sheet VARCHAR,
    table_index INTEGER,
    row_index INTEGER,
    route_id VARCHAR,
    route_id_raw VARCHAR,
    year_be INTEGER,
    year_ce INTEGER,
    row_json VARCHAR,
    source_module VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS scrape_logs (
    log_id VARCHAR PRIMARY KEY,
    job_name VARCHAR NOT NULL,
    job_tier VARCHAR NOT NULL,
    trigger_type VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    rows_added BIGINT DEFAULT 0,
    http_status_code INTEGER,
    payload_sha256 VARCHAR,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    duration_ms DOUBLE,
    source_url VARCHAR,
    error_message VARCHAR,
    details_json VARCHAR
);

CREATE TABLE IF NOT EXISTS roadwork_events_parsed (
    event_hash VARCHAR PRIMARY KEY,
    route_id VARCHAR,
    route_id_raw VARCHAR,
    km_start DOUBLE,
    km_end DOUBLE,
    event_category VARCHAR,
    severity VARCHAR,
    is_maintenance_related BOOLEAN,
    is_weather_related BOOLEAN,
    title VARCHAR,
    body_text VARCHAR,
    date_range_text VARCHAR,
    matched_keywords_json VARCHAR,
    confidence DOUBLE,
    source_url VARCHAR,
    source_type VARCHAR,
    latitude DOUBLE,
    longitude DOUBLE,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS corridor_pulse_scores (
    corridor_key VARCHAR PRIMARY KEY,
    route_id VARCHAR NOT NULL,
    priority_rank INTEGER,
    is_priority_corridor BOOLEAN,
    corridor_name_en VARCHAR,
    corridor_name_th VARCHAR,
    hub VARCHAR,
    corridor_type VARCHAR,
    border_or_port VARCHAR,
    latest_year_be INTEGER,
    latest_year_ce INTEGER,
    baseline_years_json VARCHAR,
    matched_sections_count INTEGER,
    total_latest_sections INTEGER,
    aadt_latest_total DOUBLE,
    aadt_baseline_avg_total DOUBLE,
    aadt_change_pct DOUBLE,
    heavy_latest_total DOUBLE,
    heavy_baseline_avg_total DOUBLE,
    all_trucks_latest_total DOUBLE,
    all_trucks_baseline_avg_total DOUBLE,
    freight_momentum_pct DOUBLE,
    heavy_share_latest_pct DOUBLE,
    heavy_share_baseline_pct DOUBLE,
    heavy_share_delta_pp DOUBLE,
    momentum_score DOUBLE,
    weight_station_count INTEGER,
    active_roadwork_count INTEGER,
    active_weather_count INTEGER,
    segment_anomaly_count INTEGER,
    signal VARCHAR,
    attribution_reason VARCHAR,
    baseline_method VARCHAR,
    computed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS traffic_anomalies (
    anomaly_hash VARCHAR PRIMARY KEY,
    scope VARCHAR NOT NULL,
    route_id VARCHAR NOT NULL,
    control_section VARCHAR,
    survey_point VARCHAR,
    corridor_name_en VARCHAR,
    is_priority_corridor BOOLEAN,
    km_start DOUBLE,
    km_end DOUBLE,
    latest_year_be INTEGER,
    baseline_years_json VARCHAR,
    heavy_latest DOUBLE,
    heavy_baseline_avg DOUBLE,
    heavy_change_pct DOUBLE,
    aadt_latest DOUBLE,
    aadt_baseline_avg DOUBLE,
    aadt_change_pct DOUBLE,
    classification VARCHAR NOT NULL,
    is_maintenance_explained BOOLEAN,
    matched_event_count INTEGER,
    matched_events_json VARCHAR,
    summary_text VARCHAR,
    detected_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS live_traffic_snapshots (
    record_hash VARCHAR PRIMARY KEY,
    source_name VARCHAR NOT NULL,
    index_value DOUBLE,
    observed_at TIMESTAMPTZ,
    raw_json VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS live_cameras (
    cam_id VARCHAR PRIMARY KEY,
    title VARCHAR,
    organization VARCHAR,
    route_id VARCHAR,
    latitude DOUBLE,
    longitude DOUBLE,
    image_url VARCHAR,
    stream_url VARCHAR,
    link_url VARCHAR,
    is_doh BOOLEAN,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS daily_road_traffic_2569 (
    record_hash VARCHAR PRIMARY KEY,
    obs_date DATE NOT NULL,
    agency VARCHAR NOT NULL,
    metric_group VARCHAR NOT NULL,
    all_vehicles DOUBLE,
    four_wheel_vehicles DOUBLE,
    heavy_other_vehicles DOUBLE,
    unit VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS corridor_monthly_indicators (
    record_hash VARCHAR PRIMARY KEY,
    route_id VARCHAR NOT NULL,
    hub VARCHAR,
    indicator_code VARCHAR NOT NULL,
    indicator_name_th VARCHAR,
    year_be INTEGER NOT NULL,
    month_num INTEGER,
    period_label VARCHAR NOT NULL,
    value DOUBLE,
    prev_year_value DOUBLE,
    yoy_pct DOUBLE,
    unit_th VARCHAR,
    is_ytd_partial BOOLEAN DEFAULT FALSE,
    source_org_th VARCHAR,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS border_bridge_trucks_detail (
    record_hash VARCHAR PRIMARY KEY,
    route_id VARCHAR NOT NULL,
    bridge_name_th VARCHAR,
    year_be INTEGER NOT NULL,
    month_num INTEGER NOT NULL,
    period_label VARCHAR NOT NULL,
    loaded_in DOUBLE,
    loaded_out DOUBLE,
    empty_in DOUBLE,
    empty_out DOUBLE,
    total_loaded DOUBLE,
    total_empty DOUBLE,
    inbound_empty_pct DOUBLE,
    outbound_empty_pct DOUBLE,
    total_empty_pct DOUBLE,
    source_url VARCHAR,
    scraped_at TIMESTAMPTZ
);
"""

VIEWS_DDL = """
CREATE OR REPLACE VIEW v_latest_aadt_by_route AS
WITH ranked AS (
    SELECT
        route_id,
        year_be,
        year_ce,
        control_section,
        route_name,
        survey_point,
        aadt_total,
        COALESCE(heavy_truck, 0) + COALESCE(semi_trailer, 0) + COALESCE(full_trailer, 0) AS freight_heavy_vehicles,
        heavy_truck_share_pct,
        source_url,
        scraped_at,
        MAX(COALESCE(year_be, 0)) OVER (PARTITION BY route_id) AS max_year_be
    FROM aadt_traffic_counts
    WHERE route_id IS NOT NULL
)
SELECT
    route_id,
    year_be,
    year_ce,
    control_section,
    route_name,
    survey_point,
    aadt_total,
    freight_heavy_vehicles,
    heavy_truck_share_pct,
    source_url,
    scraped_at
FROM ranked
WHERE COALESCE(year_be, 0) = max_year_be;

CREATE OR REPLACE VIEW v_route_freight_summary AS
SELECT
    route_id,
    MAX(year_be) AS latest_year_be,
    COUNT(*) AS survey_points,
    ROUND(AVG(aadt_total), 1) AS avg_aadt,
    ROUND(SUM(aadt_total), 1) AS total_segment_aadt,
    ROUND(SUM(freight_heavy_vehicles), 1) AS total_heavy_freight,
    ROUND(
        100.0 * SUM(freight_heavy_vehicles)
        / NULLIF(SUM(aadt_total), 0),
        2
    ) AS freight_share_pct
FROM v_latest_aadt_by_route
GROUP BY route_id
ORDER BY total_heavy_freight DESC NULLS LAST;
"""


def _read_tabular_file(path: Path) -> list[tuple[str, pd.DataFrame]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return parse_csv_bytes(path.read_bytes())
    if suffix in (".xlsx", ".xls"):
        return parse_excel_file(path)
    return []


def transform_aadt_df(
    df: pd.DataFrame,
    source_module: str,
    source_url: str,
    scraped_at: str,
    year_hint_text: str = "",
) -> list[dict[str, Any]]:
    """Map raw DOH AADT/traffic DataFrame into normalized DuckDB rows."""
    cols = list(df.columns)
    cmap = _build_col_map(cols, AADT_COL_SPECS, excludes=AADT_COL_EXCLUDES)
    mapped_cols = {v for v in cmap.values() if v is not None}
    records: list[dict[str, Any]] = []

    fallback_year_be, fallback_year_ce = normalize_year_be_ce(None, fallback_text=year_hint_text)

    for row in df.to_dict(orient="records"):
        route_raw = clean_thai_text(row.get(cmap["route"])) if cmap["route"] else None
        route_name = clean_thai_text(row.get(cmap["route_name"])) if cmap["route_name"] else None
        survey_point = clean_thai_text(row.get(cmap["survey_point"])) if cmap["survey_point"] else None

        route_id = normalize_route_id(route_raw) or extract_route_from_text(route_name)
        control_section = (
            normalize_control_section(row.get(cmap["control_section"]))
            if cmap["control_section"]
            else None
        )
        province = clean_thai_text(row.get(cmap["province"])) if cmap["province"] else None
        highway_district = (
            clean_thai_text(row.get(cmap["highway_district"])) if cmap["highway_district"] else None
        )
        year_be, year_ce = (
            normalize_year_be_ce(row.get(cmap["year"]), fallback_text=year_hint_text)
            if cmap["year"]
            else (fallback_year_be, fallback_year_ce)
        )

        # Skip summary/header noise rows with neither route_id nor numeric traffic total.
        aadt_total = parse_number(row.get(cmap["aadt_total"])) if cmap["aadt_total"] else None
        pcu_total = parse_number(row.get(cmap["pcu_total"])) if cmap["pcu_total"] else None
        car_le7 = parse_number(row.get(cmap["car_le7"])) if cmap["car_le7"] else None
        car_gt7 = parse_number(row.get(cmap["car_gt7"])) if cmap["car_gt7"] else None
        light_bus = parse_number(row.get(cmap["light_bus"])) if cmap["light_bus"] else None
        medium_bus = parse_number(row.get(cmap["medium_bus"])) if cmap["medium_bus"] else None
        heavy_bus = parse_number(row.get(cmap["heavy_bus"])) if cmap["heavy_bus"] else None
        light_truck = parse_number(row.get(cmap["light_truck"])) if cmap["light_truck"] else None
        medium_truck = parse_number(row.get(cmap["medium_truck"])) if cmap["medium_truck"] else None
        heavy_truck = parse_number(row.get(cmap["heavy_truck"])) if cmap["heavy_truck"] else None
        semi_trailer = parse_number(row.get(cmap["semi_trailer"])) if cmap["semi_trailer"] else None
        full_trailer = parse_number(row.get(cmap["full_trailer"])) if cmap["full_trailer"] else None
        motorcycle = parse_number(row.get(cmap["motorcycle"])) if cmap["motorcycle"] else None
        heavy_share = (
            parse_number(row.get(cmap["heavy_truck_share"])) if cmap["heavy_truck_share"] else None
        )
        km_start = parse_km_post(row.get(cmap["km_start"])) if cmap["km_start"] else None
        km_end = parse_km_post(row.get(cmap["km_end"])) if cmap["km_end"] else None
        if km_start is None and survey_point and "+" in survey_point:
            km_start = parse_km_post(survey_point)

        if route_id is None and aadt_total is None:
            continue

        # Infer total AADT from vehicle classes if explicit total column is absent.
        if aadt_total is None:
            parts = [
                v
                for v in (
                    car_le7,
                    car_gt7,
                    light_bus,
                    medium_bus,
                    heavy_bus,
                    light_truck,
                    medium_truck,
                    heavy_truck,
                    semi_trailer,
                    full_trailer,
                    motorcycle,
                )
                if v is not None
            ]
            if parts:
                aadt_total = round(sum(parts), 2)

        # Compute heavy freight share percentage when missing.
        if heavy_share is None and aadt_total and aadt_total > 0:
            heavy_parts = [v for v in (heavy_truck, semi_trailer, full_trailer) if v is not None]
            if heavy_parts:
                heavy_share = round(100.0 * sum(heavy_parts) / aadt_total, 2)

        extra = {
            k: clean_thai_text(v)
            for k, v in row.items()
            if k not in mapped_cols and clean_thai_text(v) is not None
        }
        rec_hash = compute_record_hash(
            "aadt",
            route_id,
            control_section,
            survey_point,
            year_be,
            aadt_total,
        )
        records.append(
            {
                "record_hash": rec_hash,
                "route_id": route_id,
                "route_id_raw": route_raw,
                "control_section": control_section,
                "route_name": route_name,
                "survey_point": survey_point,
                "province": province,
                "highway_district": highway_district,
                "year_be": year_be,
                "year_ce": year_ce,
                "aadt_total": aadt_total,
                "pcu_total": pcu_total,
                "car_le7": car_le7,
                "car_gt7": car_gt7,
                "light_bus": light_bus,
                "medium_bus": medium_bus,
                "heavy_bus": heavy_bus,
                "light_truck": light_truck,
                "medium_truck": medium_truck,
                "heavy_truck": heavy_truck,
                "semi_trailer": semi_trailer,
                "full_trailer": full_trailer,
                "motorcycle": motorcycle,
                "heavy_truck_share_pct": heavy_share,
                "km_start": km_start,
                "km_end": km_end,
                "extra_json": json.dumps(extra, ensure_ascii=False) if extra else None,
                "source_module": source_module,
                "source_url": source_url,
                "scraped_at": scraped_at,
            }
        )
    return records


def transform_weight_stations_df(
    df: pd.DataFrame,
    source_module: str,
    source_url: str,
    scraped_at: str,
) -> list[dict[str, Any]]:
    cols = list(df.columns)
    cmap = _build_col_map(cols, WEIGHT_STATION_COL_SPECS)
    mapped_cols = {v for v in cmap.values() if v is not None}
    records: list[dict[str, Any]] = []

    for row in df.to_dict(orient="records"):
        station_name = clean_thai_text(row.get(cmap["station_name"])) if cmap["station_name"] else None
        route_raw = clean_thai_text(row.get(cmap["route"])) if cmap["route"] else None
        route_id = normalize_route_id(route_raw) or extract_route_from_text(station_name)
        station_id = clean_thai_text(row.get(cmap["station_id"])) if cmap["station_id"] else None
        km_raw = clean_thai_text(row.get(cmap["km_post"])) if cmap["km_post"] else None
        km_post = parse_km_post(km_raw)
        direction = clean_thai_text(row.get(cmap["direction"])) if cmap["direction"] else None
        province = clean_thai_text(row.get(cmap["province"])) if cmap["province"] else None
        district = clean_thai_text(row.get(cmap["district"])) if cmap["district"] else None
        office = clean_thai_text(row.get(cmap["highway_office"])) if cmap["highway_office"] else None
        stype = clean_thai_text(row.get(cmap["station_type"])) if cmap["station_type"] else None
        lat = parse_number(row.get(cmap["latitude"])) if cmap["latitude"] else None
        lon = parse_number(row.get(cmap["longitude"])) if cmap["longitude"] else None

        if not station_name and not station_id and not route_id:
            continue

        extra = {
            k: clean_thai_text(v)
            for k, v in row.items()
            if k not in mapped_cols and clean_thai_text(v) is not None
        }
        rec_hash = compute_record_hash(
            "weight_station",
            station_id,
            station_name,
            route_id,
            km_post,
            direction,
            province,
        )
        records.append(
            {
                "record_hash": rec_hash,
                "station_id": station_id,
                "station_name": station_name,
                "route_id": route_id,
                "route_id_raw": route_raw,
                "km_post_raw": km_raw,
                "km_post": km_post,
                "direction": direction,
                "province": province,
                "district": district,
                "highway_office": office,
                "station_type": stype,
                "latitude": lat,
                "longitude": lon,
                "extra_json": json.dumps(extra, ensure_ascii=False) if extra else None,
                "source_module": source_module,
                "source_url": source_url,
                "scraped_at": scraped_at,
            }
        )
    return records


def transform_network_df(
    df: pd.DataFrame,
    source_module: str,
    source_url: str,
    scraped_at: str,
    year_hint_text: str = "",
) -> list[dict[str, Any]]:
    cols = list(df.columns)
    cmap = _build_col_map(cols, NETWORK_COL_SPECS)
    mapped_cols = {v for v in cmap.values() if v is not None}
    fb_be, fb_ce = normalize_year_be_ce(None, fallback_text=year_hint_text)
    records: list[dict[str, Any]] = []

    for row in df.to_dict(orient="records"):
        route_raw = clean_thai_text(row.get(cmap["route"])) if cmap["route"] else None
        route_name = clean_thai_text(row.get(cmap["route_name"])) if cmap["route_name"] else None
        route_id = normalize_route_id(route_raw) or extract_route_from_text(route_name)
        control_section = (
            normalize_control_section(row.get(cmap["control_section"]))
            if cmap["control_section"]
            else None
        )
        province = clean_thai_text(row.get(cmap["province"])) if cmap["province"] else None
        year_be, year_ce = (
            normalize_year_be_ce(row.get(cmap["year"]), fallback_text=year_hint_text)
            if cmap["year"]
            else (fb_be, fb_ce)
        )
        length_km = parse_number(row.get(cmap["length_km"])) if cmap["length_km"] else None
        surface = clean_thai_text(row.get(cmap["surface_type"])) if cmap["surface_type"] else None
        lanes = parse_int(row.get(cmap["lane_count"])) if cmap["lane_count"] else None
        extra = {
            k: clean_thai_text(v)
            for k, v in row.items()
            if k not in mapped_cols and clean_thai_text(v) is not None
        }
        if not route_id and not province and length_km is None:
            continue
        rec_hash = compute_record_hash(
            "network",
            route_id,
            control_section,
            province,
            year_be,
            surface,
            length_km,
            source_url,
        )
        records.append(
            {
                "record_hash": rec_hash,
                "route_id": route_id,
                "route_id_raw": route_raw,
                "control_section": control_section,
                "route_name": route_name,
                "province": province,
                "year_be": year_be,
                "year_ce": year_ce,
                "length_km": length_km,
                "surface_type": surface,
                "lane_count": lanes,
                "geometry_geojson": None,
                "extra_json": json.dumps(extra, ensure_ascii=False) if extra else None,
                "source_module": source_module,
                "source_url": source_url,
                "scraped_at": scraped_at,
            }
        )
    return records


def transform_generic_report_rows(
    df: pd.DataFrame,
    document_title: str,
    page_or_sheet: str,
    table_index: int,
    source_module: str,
    source_url: str,
    scraped_at: str,
    year_be_hint: int | None = None,
) -> list[dict[str, Any]]:
    yr_be, yr_ce = normalize_year_be_ce(year_be_hint, fallback_text=document_title)
    records: list[dict[str, Any]] = []
    for idx, row in enumerate(df.to_dict(orient="records")):
        cleaned_row = {
            (clean_thai_text(k) or str(k)): clean_thai_text(v)
            for k, v in row.items()
        }
        if not any(v for v in cleaned_row.values()):
            continue
        row_blob = " ".join(v for v in cleaned_row.values() if v)
        route_raw = None
        route_id = None
        for k, v in cleaned_row.items():
            if v and any(tok in k.lower() for tok in ("สายทาง", "ทางหลวง", "route", "ทล")):
                cand = normalize_route_id(v)
                if cand:
                    route_raw = v
                    route_id = cand
                    break
        if route_id is None:
            route_id = extract_route_from_text(row_blob)
        row_json = json.dumps(cleaned_row, ensure_ascii=False)
        rec_hash = compute_record_hash(
            "report_row",
            source_url,
            page_or_sheet,
            table_index,
            idx,
            row_json,
        )
        records.append(
            {
                "record_hash": rec_hash,
                "document_title": clean_thai_text(document_title),
                "page_or_sheet": page_or_sheet,
                "table_index": table_index,
                "row_index": idx,
                "route_id": route_id,
                "route_id_raw": route_raw,
                "year_be": yr_be,
                "year_ce": yr_ce,
                "row_json": row_json,
                "source_module": source_module,
                "source_url": source_url,
                "scraped_at": scraped_at,
            }
        )
    return records


class EconomicPulseETL:
    """Loads, normalizes, deduplicates, and catalogs DOH data into DuckDB."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.execute(SCHEMA_DDL)
            conn.execute(VIEWS_DDL)

    def _insert_dedup(
        self,
        conn: duckdb.DuckDBPyConnection,
        table: str,
        records: list[dict[str, Any]],
    ) -> int:
        if not records:
            return 0
        df = pd.DataFrame(records).drop_duplicates(subset=["record_hash"])
        # Convert scraped_at ISO strings to UTC timestamps for TIMESTAMPTZ column.
        if "scraped_at" in df.columns:
            df["scraped_at"] = pd.to_datetime(df["scraped_at"], utc=True)

        before_res = conn.execute(f"SELECT COUNT(*) FROM {table}")
        before = before_res.fetchall()[0][0]
        view_name = f"_stg_{table}_{uuid.uuid4().hex[:8]}"
        cols = list(df.columns)
        col_list = ", ".join(cols)
        conn.register(view_name, df)
        try:
            conn.execute(
                f"INSERT INTO {table} ({col_list}) SELECT {col_list} FROM {view_name} "
                f"ON CONFLICT (record_hash) DO NOTHING"
            ).fetchall()
        finally:
            conn.unregister(view_name)
        after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchall()[0][0]
        return int(after - before)

    def load_open_data_manifest(self, manifest: dict[str, Any]) -> dict[str, int]:
        """Ingest downloaded CKAN resources & catalog metadata into DuckDB."""
        stats = {
            "catalog_inserted": 0,
            "aadt_inserted": 0,
            "weight_stations_inserted": 0,
            "network_inserted": 0,
            "report_rows_inserted": 0,
        }
        with self.connect() as conn:
            catalog_rows: list[dict[str, Any]] = []

            for ds in manifest.get("datasets", []):
                scraped_at = manifest.get("finished_at") or utc_now_iso()
                ds_url = f"https://data.go.th/dataset/{ds.get('name') or ds.get('id')}"
                catalog_rows.append(
                    {
                        "record_hash": compute_record_hash("ckan_ds", ds.get("catalog"), ds.get("id")),
                        "source_module": "open_data_harvester",
                        "dataset_id": ds.get("id"),
                        "dataset_title": clean_thai_text(ds.get("title")),
                        "category": ds.get("category"),
                        "resource_name": f"[{ds.get('catalog')}] {ds.get('num_resources', 0)} resources",
                        "file_format": "CKAN_METADATA",
                        "local_path": None,
                        "row_count": int(ds.get("num_resources") or 0),
                        "status": "cataloged",
                        "source_url": ds_url,
                        "scraped_at": scraped_at,
                    }
                )

            for item in manifest.get("arcgis_items", []):
                scraped_at = manifest.get("finished_at") or utc_now_iso()
                src_url = item.get("url") or item.get("source_url") or ""
                catalog_rows.append(
                    {
                        "record_hash": compute_record_hash("arcgis_item", item.get("id")),
                        "source_module": "open_data_harvester",
                        "dataset_id": item.get("id"),
                        "dataset_title": clean_thai_text(item.get("title")),
                        "category": "highway_network_gis",
                        "resource_name": item.get("type"),
                        "file_format": "ARCGIS_ITEM",
                        "local_path": None,
                        "row_count": 1,
                        "status": "cataloged",
                        "source_url": src_url,
                        "scraped_at": scraped_at,
                    }
                )

            for res in manifest.get("resources", []):
                local_path_str = res.get("local_path")
                status = res.get("status") or "discovered"
                cat = res.get("category") or "other"
                src_url = res.get("url") or ""
                scraped_at = res.get("scraped_at") or utc_now_iso()
                row_count = 0

                if status == "downloaded" and local_path_str:
                    path = Path(local_path_str)
                    if path.exists():
                        if path.suffix.lower() in (".geojson", ".json"):
                            payload = json.loads(decode_bytes_thai(path.read_bytes()))
                            events = flatten_payload_to_events(payload, cat, src_url, scraped_at)
                            ev_rows = self._events_to_portal_rows(
                                events, "open_data_harvester", src_url, scraped_at
                            )
                            row_count = len(ev_rows)
                            self._insert_dedup(conn, "portal_incidents_events", ev_rows)
                        else:
                            for sheet_name, df in _read_tabular_file(path):
                                hint = f"{res.get('dataset_title', '')} {res.get('resource_name', '')} {res.get('year_be') or ''}"
                                if cat in ("aadt", "motorway_traffic", "border_traffic"):
                                    rows = transform_aadt_df(df, "open_data_harvester", src_url, scraped_at, hint)
                                    if rows:
                                        stats["aadt_inserted"] += self._insert_dedup(conn, "aadt_traffic_counts", rows)
                                        row_count += len(rows)
                                    else:
                                        gen = transform_generic_report_rows(
                                            df, res.get("dataset_title", ""), sheet_name, 1,
                                            "open_data_harvester", src_url, scraped_at, res.get("year_be"),
                                        )
                                        stats["report_rows_inserted"] += self._insert_dedup(conn, "extracted_report_tables", gen)
                                        row_count += len(gen)
                                elif cat == "weight_station":
                                    rows = transform_weight_stations_df(df, "open_data_harvester", src_url, scraped_at)
                                    stats["weight_stations_inserted"] += self._insert_dedup(conn, "weight_stations", rows)
                                    row_count += len(rows)
                                elif cat == "highway_network":
                                    rows = transform_network_df(df, "open_data_harvester", src_url, scraped_at, hint)
                                    stats["network_inserted"] += self._insert_dedup(conn, "highway_network_segments", rows)
                                    row_count += len(rows)
                                else:
                                    gen = transform_generic_report_rows(
                                        df, res.get("dataset_title", ""), sheet_name, 1,
                                        "open_data_harvester", src_url, scraped_at, res.get("year_be"),
                                    )
                                    stats["report_rows_inserted"] += self._insert_dedup(conn, "extracted_report_tables", gen)
                                    row_count += len(gen)

                catalog_rows.append(
                    {
                        "record_hash": compute_record_hash("ckan_res", res.get("catalog"), res.get("resource_id"), src_url),
                        "source_module": "open_data_harvester",
                        "dataset_id": res.get("dataset_id"),
                        "dataset_title": clean_thai_text(res.get("dataset_title")),
                        "category": cat,
                        "resource_name": clean_thai_text(res.get("resource_name")),
                        "file_format": res.get("format"),
                        "local_path": local_path_str,
                        "row_count": row_count,
                        "status": status,
                        "source_url": src_url,
                        "scraped_at": scraped_at,
                    }
                )

            stats["catalog_inserted"] = self._insert_dedup(conn, "raw_ingest_catalog", catalog_rows)
        return stats

    def _events_to_portal_rows(
        self,
        events: list[dict[str, Any]],
        source_module: str,
        default_source_url: str,
        default_scraped_at: str,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for ev in events:
            props = ev.get("properties") or {}
            src_url = ev.get("source_url") or default_source_url
            scraped_at = ev.get("captured_at") or default_scraped_at
            title = clean_thai_text(
                props.get("title")
                or props.get("name")
                or props.get("station_name")
                or props.get("cam_name")
                or props.get("OBJECTID")
                or props.get("id")
            )
            desc = clean_thai_text(props.get("detail") or props.get("description") or props.get("address"))
            route_raw = clean_thai_text(
                props.get("route") or props.get("route_no") or props.get("highway") or props.get("road")
            )
            route_id = normalize_route_id(route_raw) or extract_route_from_text(f"{title or ''} {desc or ''}")
            km_post = parse_km_post(props.get("km") or props.get("km_post"))
            ext_id = clean_thai_text(props.get("id") or props.get("camid") or props.get("OBJECTID"))
            lat = parse_number(ev.get("latitude"))
            lon = parse_number(ev.get("longitude"))
            raw_json = json.dumps(props, ensure_ascii=False, default=str)[:4000]
            rec_hash = compute_record_hash(
                "portal_ev",
                ev.get("category_hint"),
                ext_id,
                title,
                route_id,
                lat,
                lon,
                src_url,
            )
            rows.append(
                {
                    "record_hash": rec_hash,
                    "event_type": ev.get("category_hint") or "generic_json",
                    "external_id": ext_id,
                    "title": title,
                    "description": desc,
                    "route_id": route_id,
                    "route_id_raw": route_raw,
                    "km_post": km_post,
                    "latitude": lat,
                    "longitude": lon,
                    "severity": clean_thai_text(props.get("severity")),
                    "event_time": clean_thai_text(props.get("start") or props.get("timestamp") or props.get("updated_at")),
                    "image_or_stream_url": clean_thai_text(props.get("image_url") or props.get("stream_url") or props.get("url")),
                    "raw_json": raw_json,
                    "source_module": source_module,
                    "source_url": src_url,
                    "scraped_at": scraped_at,
                }
            )
        return rows

    @staticmethod
    def _strip_html(raw: Any) -> str | None:
        if not raw:
            return None
        txt = BeautifulSoup(str(raw), "lxml").get_text(" ")
        return clean_thai_text(txt, convert_digits=True)

    def _weight_events_to_station_rows(
        self,
        events: list[dict[str, Any]],
        source_module: str,
        default_source_url: str,
        default_scraped_at: str,
    ) -> list[dict[str, Any]]:
        """Normalize DOH Office of Highway Weight Control map API JSON into weight_stations."""
        rows: list[dict[str, Any]] = []
        for ev in events:
            props = ev.get("properties") or {}
            src_url = ev.get("source_url") or default_source_url
            scraped_at = ev.get("captured_at") or default_scraped_at
            station_id = clean_thai_text(props.get("id") or props.get("station_id"))
            station_name = clean_thai_text(props.get("name") or props.get("station_name"))
            desc_text = self._strip_html(props.get("description"))
            combined = f"{station_name or ''} {desc_text or ''}"
            route_id = (
                normalize_route_id(props.get("route") or props.get("route_no"))
                or extract_route_from_text(combined)
            )
            m_km = re.search(r"ก\.?ม\.?\s*\d+\s*\+\s*\d+", combined)
            km_raw = m_km.group(0) if m_km else None
            km_post = parse_km_post(km_raw)
            direction = None
            if station_name:
                if "ขาเข้า" in station_name:
                    direction = "ขาเข้า"
                elif "ขาออก" in station_name:
                    direction = "ขาออก"
            province = clean_thai_text(props.get("province"))
            if not province and desc_text:
                m_prov = re.search(r"จ(?:ังหวัด|\.)\s*([ก-๙]+)", desc_text)
                if m_prov:
                    province = m_prov.group(1)
            office = clean_thai_text(props.get("region") or props.get("highway_office"))
            stype = clean_thai_text(props.get("type_name") or props.get("station_type"))
            lat = parse_number(ev.get("latitude") or props.get("latitude"))
            lon = parse_number(ev.get("longitude") or props.get("longitude"))
            if not station_name and not station_id:
                continue
            extra = {
                "region": props.get("region"),
                "description_text": (desc_text or "")[:600] if desc_text else None,
            }
            rec_hash = compute_record_hash(
                "weight_station",
                station_id,
                station_name,
                route_id,
                km_post,
                direction,
                province,
            )
            rows.append(
                {
                    "record_hash": rec_hash,
                    "station_id": station_id,
                    "station_name": station_name,
                    "route_id": route_id,
                    "route_id_raw": route_id,
                    "km_post_raw": km_raw,
                    "km_post": km_post,
                    "direction": direction,
                    "province": province,
                    "district": clean_thai_text(props.get("district")),
                    "highway_office": office,
                    "station_type": stype,
                    "latitude": lat,
                    "longitude": lon,
                    "extra_json": json.dumps(extra, ensure_ascii=False),
                    "source_module": source_module,
                    "source_url": src_url,
                    "scraped_at": scraped_at,
                }
            )
        return rows

    def load_portal_manifest(self, manifest: dict[str, Any]) -> dict[str, int]:
        stats = {
            "catalog_inserted": 0,
            "portal_events_inserted": 0,
            "weight_stations_inserted": 0,
        }
        with self.connect() as conn:
            cat_rows: list[dict[str, Any]] = []
            ev_rows: list[dict[str, Any]] = []
            ws_rows: list[dict[str, Any]] = []

            for cap in manifest.get("captures", []):
                local_path = Path(cap["local_path"])
                src_url = cap.get("response_url") or cap.get("page_url") or ""
                captured_at = cap.get("captured_at") or utc_now_iso()
                cat_hint = cap.get("category_hint") or "traffic_gis"
                parsed_count = 0
                if local_path.exists():
                    try:
                        payload = json.loads(decode_bytes_thai(local_path.read_bytes()))
                        events = flatten_payload_to_events(payload, cat_hint, src_url, captured_at)
                        if cat_hint == "weight_station_map" and len(events) > 1:
                            stations = self._weight_events_to_station_rows(
                                events, "doh_portal_scraper", src_url, captured_at
                            )
                            parsed_count = len(stations)
                            ws_rows.extend(stations)
                        else:
                            converted = self._events_to_portal_rows(
                                events, "doh_portal_scraper", src_url, captured_at
                            )
                            parsed_count = len(converted)
                            ev_rows.extend(converted)
                    except Exception as exc:
                        logger.warning("Failed parsing portal XHR capture %s: %s", local_path, exc)

                cat_rows.append(
                    {
                        "record_hash": compute_record_hash("xhr_cap", cap.get("target_name"), src_url),
                        "source_module": "doh_portal_scraper",
                        "dataset_id": cap.get("target_name"),
                        "dataset_title": f"XHR capture from {cap.get('page_url')}",
                        "category": cat_hint,
                        "resource_name": Path(src_url).name[:80],
                        "file_format": "GEOJSON" if cap.get("is_geojson") else "JSON",
                        "local_path": str(local_path),
                        "row_count": parsed_count,
                        "status": "captured_cached" if cap.get("from_cache") else "captured_live",
                        "source_url": src_url,
                        "scraped_at": captured_at,
                    }
                )

            for ann in manifest.get("announcements", []):
                title = clean_thai_text(ann.get("title"))
                link_url = ann.get("link_url") or ann.get("page_url") or ""
                captured_at = ann.get("captured_at") or utc_now_iso()
                route_id = extract_route_from_text(title)
                km_post = parse_km_post(title)
                rec_hash = compute_record_hash("portal_ann", ann.get("target_name"), title, link_url)
                ev_rows.append(
                    {
                        "record_hash": rec_hash,
                        "event_type": ann.get("category_hint") or "roadwork_detour",
                        "external_id": None,
                        "title": title,
                        "description": None,
                        "route_id": route_id,
                        "route_id_raw": route_id,
                        "km_post": km_post,
                        "latitude": None,
                        "longitude": None,
                        "severity": None,
                        "event_time": None,
                        "image_or_stream_url": link_url,
                        "raw_json": json.dumps(ann, ensure_ascii=False),
                        "source_module": "doh_portal_scraper",
                        "source_url": link_url,
                        "scraped_at": captured_at,
                    }
                )

            stats["weight_stations_inserted"] = self._insert_dedup(
                conn, "weight_stations", ws_rows
            )
            stats["portal_events_inserted"] = self._insert_dedup(
                conn, "portal_incidents_events", ev_rows
            )
            stats["catalog_inserted"] = self._insert_dedup(conn, "raw_ingest_catalog", cat_rows)
        return stats

    def load_reports_manifest(self, manifest: dict[str, Any]) -> dict[str, int]:
        stats = {
            "catalog_inserted": 0,
            "aadt_inserted": 0,
            "report_rows_inserted": 0,
        }
        with self.connect() as conn:
            cat_rows: list[dict[str, Any]] = []
            for link in manifest.get("links", []):
                cat_rows.append(
                    {
                        "record_hash": compute_record_hash("report_file", link.get("file_url")),
                        "source_module": "report_pdf_extractor",
                        "dataset_id": link.get("source_name"),
                        "dataset_title": clean_thai_text(link.get("link_text")),
                        "category": link.get("category"),
                        "resource_name": link.get("series_key"),
                        "file_format": (link.get("file_ext") or "").lstrip(".").upper(),
                        "local_path": link.get("local_path"),
                        "row_count": int(link.get("rows_extracted") or 0),
                        "status": link.get("status"),
                        "source_url": link.get("file_url"),
                        "scraped_at": link.get("scraped_at") or utc_now_iso(),
                    }
                )

            for tbl in manifest.get("extracted_tables", []):
                csv_path_str = tbl.get("extracted_csv_path")
                if not csv_path_str:
                    continue
                csv_path = Path(csv_path_str)
                if not csv_path.exists():
                    continue
                text = decode_bytes_thai(csv_path.read_bytes())
                df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
                if df.empty:
                    continue
                src_url = tbl.get("source_url") or ""
                scraped_at = manifest.get("finished_at") or utc_now_iso()
                cat = tbl.get("category") or "report"
                hint = f"{tbl.get('document_title', '')} {tbl.get('year_be') or ''} {tbl.get('page_or_sheet', '')}"

                if cat == "aadt":
                    aadt_rows = transform_aadt_df(
                        df, "report_pdf_extractor", src_url, scraped_at, hint
                    )
                    if aadt_rows:
                        stats["aadt_inserted"] += self._insert_dedup(
                            conn, "aadt_traffic_counts", aadt_rows
                        )
                        continue

                gen_rows = transform_generic_report_rows(
                    df=df,
                    document_title=tbl.get("document_title") or "",
                    page_or_sheet=tbl.get("page_or_sheet") or "",
                    table_index=int(tbl.get("table_index") or 1),
                    source_module="report_pdf_extractor",
                    source_url=src_url,
                    scraped_at=scraped_at,
                    year_be_hint=tbl.get("year_be"),
                )
                stats["report_rows_inserted"] += self._insert_dedup(
                    conn, "extracted_report_tables", gen_rows
                )

            stats["catalog_inserted"] = self._insert_dedup(conn, "raw_ingest_catalog", cat_rows)
        return stats

    def run_from_manifests(
        self,
        manifest_dir: Path = MANIFEST_DIR,
        mode: str = "live",
        open_data_manifest: dict[str, Any] | None = None,
        portal_manifest: dict[str, Any] | None = None,
        reports_manifest: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Load available manifests into DuckDB and log the run."""
        run_id = uuid.uuid4().hex[:12]
        started_at = utc_now_iso()
        stats: dict[str, Any] = {}

        def _load_json(name: str) -> dict[str, Any] | None:
            p = Path(manifest_dir) / name
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8"))
            return None

        od = open_data_manifest if open_data_manifest is not None else _load_json("open_data_manifest.json")
        pt = portal_manifest if portal_manifest is not None else _load_json("portal_manifest.json")
        rp = reports_manifest if reports_manifest is not None else _load_json("reports_manifest.json")

        if od:
            stats["open_data"] = self.load_open_data_manifest(od)
        if pt:
            stats["portal"] = self.load_portal_manifest(pt)
        if rp:
            stats["reports"] = self.load_reports_manifest(rp)

        finished_at = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO pipeline_runs (run_id, mode, started_at, finished_at, status, stats_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    run_id,
                    mode,
                    pd.to_datetime(started_at, utc=True).to_pydatetime(),
                    pd.to_datetime(finished_at, utc=True).to_pydatetime(),
                    "success",
                    json.dumps(stats, ensure_ascii=False),
                ],
            )
            table_counts = self.get_table_counts(conn)

        return {
            "run_id": run_id,
            "db_path": str(self.db_path),
            "started_at": started_at,
            "finished_at": finished_at,
            "inserted": stats,
            "table_counts": table_counts,
        }

    def get_table_counts(self, conn: duckdb.DuckDBPyConnection | None = None) -> dict[str, int]:
        tables = (
            "pipeline_runs",
            "raw_ingest_catalog",
            "aadt_traffic_counts",
            "weight_stations",
            "highway_network_segments",
            "portal_incidents_events",
            "extracted_report_tables",
        )
        if conn is not None:
            return {
                t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchall()[0][0])
                for t in tables
            }
        with self.connect() as own_conn:
            return {
                t: int(own_conn.execute(f"SELECT COUNT(*) FROM {t}").fetchall()[0][0])
                for t in tables
            }


def run_etl_cli() -> None:
    cfg = ScraperConfig()
    cfg.ensure_dirs()
    etl = EconomicPulseETL(db_path=cfg.db_path)
    summary = etl.run_from_manifests(manifest_dir=cfg.manifest_dir, mode="etl_only")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run_etl_cli()
