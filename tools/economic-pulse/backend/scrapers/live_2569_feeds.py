"""Live & BE 2569 (2026) daily/monthly Thai transport, border-trade, and port feeds.

All endpoints below were verified live on 2026-12-25 with `robots.txt` explicitly checked
(never hits disallowed `/api/` routes on CKAN portals; downloads public `/download/` assets
and allows per-host crawl delays via `PoliteHTTPClient`).
"""

from __future__ import annotations

import io
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from backend.config import (
    DEFAULT_DB_PATH,
    LCB_PORT_MONTHLY_XLS_URL,
    LONGDO_CAMERAS_FEED_URL,
    LONGDO_TRAFFIC_INDEX_URL,
    MOT_PASSENGERS_2569_URL,
    MUKDAHAN_TRANSIT_CSV_URL,
    NONGKHAI_TRADE_CSV_URL,
    NONGKHAI_TRUCKS_XLSX_URL,
    ScraperConfig,
)
from backend.etl_pipeline import (
    SCHEMA_DDL,
    VIEWS_DDL,
    clean_thai_text,
    compute_record_hash,
    extract_route_from_text,
    get_db_lock,
    parse_number,
)
from backend.scrapers.http_client import PoliteHTTPClient, RawCache, utc_now_iso

logger = logging.getLogger(__name__)

THAI_MONTHS: dict[str, int] = {
    "มกราคม": 1,
    "กุมภาพันธ์": 2,
    "มีนาคม": 3,
    "เมษายน": 4,
    "พฤษภาคม": 5,
    "มิถุนายน": 6,
    "กรกฎาคม": 7,
    "สิงหาคม": 8,
    "กันยายน": 9,
    "ตุลาคม": 10,
    "พฤศจิกายน": 11,
    "ธันวาคม": 12,
}

THAI_MONTH_ABBR: dict[int, str] = {
    1: "ม.ค.",
    2: "ก.พ.",
    3: "มี.ค.",
    4: "เม.ย.",
    5: "พ.ค.",
    6: "มิ.ย.",
    7: "ก.ค.",
    8: "ส.ค.",
    9: "ก.ย.",
    10: "ต.ค.",
    11: "พ.ย.",
    12: "ธ.ค.",
}


def _decode_csv_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp874", "tis-620"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _safe_yoy(curr: float | None, prev: float | None) -> float | None:
    if curr is None or prev is None or prev <= 0:
        return None
    return round(((curr - prev) / prev) * 100.0, 2)


# --- Pure parsers (unit-testable offline) ---


def parse_longdo_traffic_index(
    payload: dict[str, Any],
    source_url: str = LONGDO_TRAFFIC_INDEX_URL,
    scraped_at: str | None = None,
) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or payload.get("index") is None:
        return None
    idx = parse_number(payload.get("index"))
    if idx is None:
        return None
    epoch = parse_number(payload.get("time"))
    if epoch is not None and epoch > 1_000_000_000:
        obs_iso = datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
    else:
        obs_iso = scraped_at or utc_now_iso()
    ts = scraped_at or utc_now_iso()
    return {
        "record_hash": compute_record_hash("traffic_index", "longdo_th", obs_iso, round(idx, 2)),
        "source_name": "longdo_thailand_index",
        "index_value": round(idx, 2),
        "observed_at": obs_iso,
        "raw_json": json.dumps(payload, ensure_ascii=False),
        "source_url": source_url,
        "scraped_at": ts,
    }


def parse_longdo_cameras(
    payload: list[dict[str, Any]],
    source_url: str = LONGDO_CAMERAS_FEED_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    ts = scraped_at or utc_now_iso()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    if not isinstance(payload, list):
        return rows
    for c in payload:
        if not isinstance(c, dict):
            continue
        cam_id = clean_thai_text(c.get("camid"))
        if not cam_id or cam_id in seen:
            continue
        lat = parse_number(c.get("latitude"))
        lon = parse_number(c.get("longitude"))
        if lat is None or lon is None or not (5.0 <= lat <= 21.0 and 97.0 <= lon <= 106.0):
            continue
        title = clean_thai_text(c.get("title")) or cam_id
        org = clean_thai_text(c.get("organization") or c.get("sponsertext")) or ""
        is_doh = "กรมทางหลวง" in org or cam_id.upper().startswith("DOH")
        # Extract highway route only if explicitly mentioned in title/camid.
        route_id = extract_route_from_text(title)
        seen.add(cam_id)
        rows.append(
            {
                "cam_id": cam_id,
                "title": title,
                "organization": org,
                "route_id": route_id,
                "latitude": round(lat, 6),
                "longitude": round(lon, 6),
                "image_url": clean_thai_text(c.get("imgurl_specific") or c.get("imgurl")),
                "stream_url": clean_thai_text(c.get("hls_url") or c.get("vdourl")),
                "link_url": clean_thai_text(c.get("link")),
                "is_doh": is_doh,
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
    return rows


def parse_mot_daily_road_2569(
    excel_bytes: bytes,
    source_url: str = MOT_PASSENGERS_2569_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    """Extract daily ทล. (10 survey points) and กทพ. (expressways) vehicle counts from MOT xlsx."""
    ts = scraped_at or utc_now_iso()
    df = pd.read_excel(io.BytesIO(excel_bytes), sheet_name="Data69")
    df.columns = [clean_thai_text(c) or str(c) for c in df.columns]
    if "หน่วยงาน" not in df.columns or "วันที่" not in df.columns or "ปริมาณ" not in df.columns:
        return []

    df["วันที่"] = pd.to_datetime(df["วันที่"], errors="coerce")
    df["ปริมาณ"] = pd.to_numeric(df["ปริมาณ"], errors="coerce")
    df = df.dropna(subset=["วันที่", "ปริมาณ"])

    targets = [
        ("ทล.", "doh_10_points", "รถยนต์ทุกประเภท (10 จุดสำรวจ)", "รถยนต์เฉพาะ 4 ล้อ (10 จุดสำรวจ)"),
        ("กทพ.", "exat_expressways", "รถยนต์ทุกประเภท (ทางด่วน)", "รถยนต์เฉพาะ 4 ล้อ (ทางด่วน)"),
    ]
    rows: list[dict[str, Any]] = []
    for agency_th, group_key, all_label, four_label in targets:
        sub = df[df["หน่วยงาน"].astype(str).str.strip() == agency_th]
        if sub.empty:
            continue
        piv = sub.pivot_table(index="วันที่", columns="ยานพาหนะ/ท่า", values="ปริมาณ", aggfunc="sum")
        for dt, rec in piv.iterrows():
            all_v = parse_number(rec.get(all_label)) if all_label in piv.columns else None
            four_v = parse_number(rec.get(four_label)) if four_label in piv.columns else None
            if (all_v is None or all_v <= 0) and (four_v is None or four_v <= 0):
                continue
            heavy_v = (
                max(0.0, all_v - four_v)
                if (all_v is not None and four_v is not None and all_v > 0 and four_v > 0)
                else None
            )
            obs_date = dt.strftime("%Y-%m-%d")
            rows.append(
                {
                    "record_hash": compute_record_hash("mot_daily", group_key, obs_date),
                    "obs_date": obs_date,
                    "agency": agency_th,
                    "metric_group": group_key,
                    "all_vehicles": all_v,
                    "four_wheel_vehicles": four_v,
                    "heavy_other_vehicles": heavy_v,
                    "unit": "คัน",
                    "source_url": source_url,
                    "scraped_at": ts,
                }
            )
    return rows


def parse_lcb_port_monthly(
    xls_bytes: bytes,
    source_url: str = LCB_PORT_MONTHLY_XLS_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    """Parse PAT Laem Chabang Port monthly containers (TEU) & cargo tonnage (Route 7)."""
    ts = scraped_at or utc_now_iso()
    df = pd.read_excel(io.BytesIO(xls_bytes), sheet_name="STAT")
    df["YEAR"] = pd.to_numeric(df["YEAR"], errors="coerce")
    df["MONTH"] = pd.to_numeric(df["MONTH"], errors="coerce")
    df = df.dropna(subset=["YEAR", "MONTH"]).copy()
    df["YEAR"] = df["YEAR"].astype(int)
    df["MONTH"] = df["MONTH"].astype(int)

    teu_cols = [
        "IMPORT_GENERAL_CONTAINER",
        "IMPORT_TRANSHIPMENT_CONTAINER",
        "EXPORT_GENERAL_CONTAINER",
        "EXPORT_TRANSHIPMENT_CONTAINER",
    ]
    cargo_cols = [
        "IMPORT_GENERAL_CARGO",
        "IMPORT_CONTAINERIZED_CARGO",
        "EXPORT_GENERAL_CARGO",
        "EXPORT_CONTAINERIZED_CARGO",
        "IMPORT_TRANSHIPMENT_CARGO",
        "EXPORT_TRANSHIPMENT_CARGO",
    ]
    for c in teu_cols + cargo_cols:
        if c not in df.columns:
            df[c] = 0.0
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)

    df["TOTAL_TEU"] = df[teu_cols].sum(axis=1)
    df["TOTAL_CARGO_TONS"] = df[cargo_cols].sum(axis=1)

    lookup_teu = {(int(r.YEAR), int(r.MONTH)): float(r.TOTAL_TEU) for r in df.itertuples()}
    lookup_cargo = {(int(r.YEAR), int(r.MONTH)): float(r.TOTAL_CARGO_TONS) for r in df.itertuples()}

    rows: list[dict[str, Any]] = []
    # Keep full recent history (latest 3 years) so 24-36 month charts & YoY have full context.
    max_yr = int(df["YEAR"].max())
    for r in df[df["YEAR"] >= max_yr - 2].itertuples():
        yr, mo = int(r.YEAR), int(r.MONTH)
        teu = round(float(r.TOTAL_TEU), 2)
        prev_teu = lookup_teu.get((yr - 1, mo))
        label = f"{THAI_MONTH_ABBR.get(mo, str(mo))} {yr}"
        rows.append(
            {
                "record_hash": compute_record_hash("ind", "7", "lcb_teu_monthly", yr, mo),
                "route_id": "7",
                "hub": "Laem Chabang",
                "indicator_code": "lcb_teu_monthly",
                "indicator_name_th": "ปริมาณตู้สินค้าผ่านท่าเรือแหลมฉบัง",
                "year_be": yr,
                "month_num": mo,
                "period_label": label,
                "value": teu,
                "prev_year_value": round(prev_teu, 2) if prev_teu is not None else None,
                "yoy_pct": _safe_yoy(teu, prev_teu),
                "unit_th": "TEU",
                "is_ytd_partial": False,
                "source_org_th": "การท่าเรือแห่งประเทศไทย",
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
        cargo = round(float(r.TOTAL_CARGO_TONS), 2)
        prev_cargo = lookup_cargo.get((yr - 1, mo))
        rows.append(
            {
                "record_hash": compute_record_hash("ind", "7", "lcb_cargo_tons_monthly", yr, mo),
                "route_id": "7",
                "hub": "Laem Chabang",
                "indicator_code": "lcb_cargo_tons_monthly",
                "indicator_name_th": "ปริมาณสินค้าผ่านท่าเรือแหลมฉบัง",
                "year_be": yr,
                "month_num": mo,
                "period_label": label,
                "value": cargo,
                "prev_year_value": round(prev_cargo, 2) if prev_cargo is not None else None,
                "yoy_pct": _safe_yoy(cargo, prev_cargo),
                "unit_th": "ตัน",
                "is_ytd_partial": False,
                "source_org_th": "การท่าเรือแห่งประเทศไทย",
                "source_url": source_url,
                "scraped_at": ts,
            }
        )

    # Also compute exact YTD TEU comparison for latest year.
    latest_months = sorted(int(m) for m in df[df["YEAR"] == max_yr]["MONTH"].unique())
    if latest_months:
        max_mo = latest_months[-1]
        ytd_curr = float(df[(df["YEAR"] == max_yr) & (df["MONTH"] <= max_mo)]["TOTAL_TEU"].sum())
        ytd_prev_df = df[(df["YEAR"] == max_yr - 1) & (df["MONTH"] <= max_mo)]
        ytd_prev = float(ytd_prev_df["TOTAL_TEU"].sum()) if len(ytd_prev_df) == max_mo else None
        rows.append(
            {
                "record_hash": compute_record_hash("ind", "7", "lcb_teu_ytd", max_yr, max_mo),
                "route_id": "7",
                "hub": "Laem Chabang",
                "indicator_code": "lcb_teu_ytd",
                "indicator_name_th": "ตู้สินค้าแหลมฉบังสะสม",
                "year_be": max_yr,
                "month_num": max_mo,
                "period_label": f"ม.ค.–{THAI_MONTH_ABBR.get(max_mo, str(max_mo))} {max_yr}",
                "value": round(ytd_curr, 2),
                "prev_year_value": round(ytd_prev, 2) if ytd_prev is not None else None,
                "yoy_pct": _safe_yoy(ytd_curr, ytd_prev),
                "unit_th": "TEU",
                "is_ytd_partial": max_mo < 12,
                "source_org_th": "การท่าเรือแห่งประเทศไทย",
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
    return rows


def parse_nongkhai_trade_monthly(
    csv_bytes: bytes,
    source_url: str = NONGKHAI_TRADE_CSV_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    """Parse Nong Khai border & transit trade monthly CSV (Route 2)."""
    ts = scraped_at or utc_now_iso()
    df = pd.read_csv(io.StringIO(_decode_csv_bytes(csv_bytes)))
    df.columns = [clean_thai_text(c) or str(c) for c in df.columns]
    if not {"ปี", "เดือน", "มูลค่า"}.issubset(df.columns):
        return []
    df["year_be"] = pd.to_numeric(df["ปี"], errors="coerce")
    df["month_num"] = df["เดือน"].map(lambda x: THAI_MONTHS.get(clean_thai_text(x) or ""))
    df["val"] = df["มูลค่า"].map(parse_number)
    df = df.dropna(subset=["year_be", "month_num", "val"]).copy()
    df["year_be"] = df["year_be"].astype(int)
    df["month_num"] = df["month_num"].astype(int)

    monthly = df.groupby(["year_be", "month_num"], as_index=False)["val"].sum()
    lookup = {(int(r.year_be), int(r.month_num)): float(r.val) for r in monthly.itertuples()}
    max_yr = int(monthly["year_be"].max())

    rows: list[dict[str, Any]] = []
    for r in monthly[monthly["year_be"] >= max_yr - 4].itertuples():
        yr, mo = int(r.year_be), int(r.month_num)
        curr = round(float(r.val), 2)
        prev = lookup.get((yr - 1, mo))
        rows.append(
            {
                "record_hash": compute_record_hash("ind", "2", "nongkhai_trade_monthly", yr, mo),
                "route_id": "2",
                "hub": "Nong Khai",
                "indicator_code": "nongkhai_trade_monthly",
                "indicator_name_th": "มูลค่าการค้าชายแดนและผ่านแดนหนองคาย",
                "year_be": yr,
                "month_num": mo,
                "period_label": f"{THAI_MONTH_ABBR.get(mo, str(mo))} {yr}",
                "value": curr,
                "prev_year_value": round(prev, 2) if prev is not None else None,
                "yoy_pct": _safe_yoy(curr, prev),
                "unit_th": "ล้านบาท",
                "is_ytd_partial": False,
                "source_org_th": "สำนักงานจังหวัดหนองคาย",
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
    return rows


def parse_nongkhai_bridge_trucks(
    xlsx_bytes: bytes,
    source_url: str = NONGKHAI_TRUCKS_XLSX_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    """Parse First Thai-Lao Friendship Bridge loaded freight trucks monthly XLSX (Route 2)."""
    ts = scraped_at or utc_now_iso()
    df = pd.read_excel(io.BytesIO(xlsx_bytes), sheet_name=0)
    df.columns = [clean_thai_text(c) or str(c) for c in df.columns]
    if not {"ปี", "เดือน", "ประเภท", "จำนวน"}.issubset(df.columns):
        return []
    df["year_be"] = pd.to_numeric(df["ปี"], errors="coerce")
    df["month_num"] = df["เดือน"].map(lambda x: THAI_MONTHS.get(clean_thai_text(x) or ""))
    df["cnt"] = df["จำนวน"].map(parse_number)
    df["ptype"] = df["ประเภท"].map(lambda x: clean_thai_text(x) or "")
    df = df.dropna(subset=["year_be", "month_num", "cnt"]).copy()
    df["year_be"] = df["year_be"].astype(int)
    df["month_num"] = df["month_num"].astype(int)

    loaded = df[df["ptype"].isin(["รถยนต์บรรทุกสินค้าเข้า", "รถยนต์บรรทุกสินค้าออก"])]
    monthly = loaded.groupby(["year_be", "month_num"], as_index=False)["cnt"].sum()
    lookup = {(int(r.year_be), int(r.month_num)): float(r.cnt) for r in monthly.itertuples()}
    max_yr = int(monthly["year_be"].max())

    rows: list[dict[str, Any]] = []
    for r in monthly[monthly["year_be"] >= max_yr - 4].itertuples():
        yr, mo = int(r.year_be), int(r.month_num)
        curr = round(float(r.cnt), 0)
        prev = lookup.get((yr - 1, mo))
        rows.append(
            {
                "record_hash": compute_record_hash("ind", "2", "nongkhai_loaded_trucks_monthly", yr, mo),
                "route_id": "2",
                "hub": "Nong Khai",
                "indicator_code": "nongkhai_loaded_trucks_monthly",
                "indicator_name_th": "รถบรรทุกมีสินค้าข้ามสะพานฯ แห่งที่ 1",
                "year_be": yr,
                "month_num": mo,
                "period_label": f"{THAI_MONTH_ABBR.get(mo, str(mo))} {yr}",
                "value": curr,
                "prev_year_value": round(prev, 0) if prev is not None else None,
                "yoy_pct": _safe_yoy(curr, prev),
                "unit_th": "คัน",
                "is_ytd_partial": False,
                "source_org_th": "สำนักงานจังหวัดหนองคาย",
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
    return rows


def parse_nongkhai_bridge_trucks_detail(
    xlsx_bytes: bytes,
    source_url: str = NONGKHAI_TRUCKS_XLSX_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    """Parse all 4 truck categories (loaded/empty x in/out) for Empty Backhaul analysis."""
    ts = scraped_at or utc_now_iso()
    df = pd.read_excel(io.BytesIO(xlsx_bytes), sheet_name=0)
    df.columns = [clean_thai_text(c) or str(c) for c in df.columns]
    if not {"ปี", "เดือน", "ประเภท", "จำนวน"}.issubset(df.columns):
        return []
    df["year_be"] = pd.to_numeric(df["ปี"], errors="coerce")
    df["month_num"] = df["เดือน"].map(lambda x: THAI_MONTHS.get(clean_thai_text(x) or ""))
    df["cnt"] = df["จำนวน"].map(parse_number)
    df["ptype"] = df["ประเภท"].map(lambda x: clean_thai_text(x) or "")
    df = df.dropna(subset=["year_be", "month_num", "cnt"]).copy()
    df["year_be"] = df["year_be"].astype(int)
    df["month_num"] = df["month_num"].astype(int)

    piv = df.pivot_table(index=["year_be", "month_num"], columns="ptype", values="cnt", aggfunc="sum").fillna(0.0)
    rows: list[dict[str, Any]] = []
    for (yr, mo), rec in piv.sort_index().iterrows():
        li = float(rec.get("รถยนต์บรรทุกสินค้าเข้า", 0.0))
        lo = float(rec.get("รถยนต์บรรทุกสินค้าออก", 0.0))
        ei = float(rec.get("รถยนต์บรรทุกไม่มีสินค้าเข้า", 0.0))
        eo = float(rec.get("รถยนต์บรรทุกไม่มีสินค้าออก", 0.0))
        tot_l = li + lo
        tot_e = ei + eo
        tot_in = li + ei
        tot_out = lo + eo
        tot_all = tot_l + tot_e
        if tot_all <= 0:
            continue
        rows.append(
            {
                "record_hash": compute_record_hash("bridge_trucks", "2", int(yr), int(mo)),
                "route_id": "2",
                "bridge_name_th": "สะพานมิตรภาพไทย-ลาว แห่งที่ 1 (หนองคาย)",
                "year_be": int(yr),
                "month_num": int(mo),
                "period_label": f"{THAI_MONTH_ABBR.get(int(mo), str(mo))} {int(yr)}",
                "loaded_in": round(li, 0),
                "loaded_out": round(lo, 0),
                "empty_in": round(ei, 0),
                "empty_out": round(eo, 0),
                "total_loaded": round(tot_l, 0),
                "total_empty": round(tot_e, 0),
                "inbound_empty_pct": round((ei / tot_in) * 100.0, 2) if tot_in > 0 else None,
                "outbound_empty_pct": round((eo / tot_out) * 100.0, 2) if tot_out > 0 else None,
                "total_empty_pct": round((tot_e / tot_all) * 100.0, 2) if tot_all > 0 else None,
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
    return rows


def parse_mukdahan_transit_trade(
    csv_bytes: bytes,
    source_url: str = MUKDAHAN_TRANSIT_CSV_URL,
    scraped_at: str | None = None,
) -> list[dict[str, Any]]:
    """Parse Mukdahan transit trade (in + out) CSV (Route 212)."""
    ts = scraped_at or utc_now_iso()
    df = pd.read_csv(io.StringIO(_decode_csv_bytes(csv_bytes)))
    df.columns = [clean_thai_text(c) or str(c) for c in df.columns]
    if "ปีงบประมาณ" not in df.columns or "มูลค่า" not in df.columns:
        return []
    df["val"] = df["มูลค่า"].map(parse_number)
    df["period_raw"] = df["ปีงบประมาณ"].map(lambda x: clean_thai_text(x) or "")
    df = df.dropna(subset=["val"])

    grouped = df.groupby("period_raw", as_index=False)["val"].sum()
    parsed: list[tuple[int, int | None, str, float, bool]] = []
    for r in grouped.itertuples():
        p = r.period_raw
        m_yr = re.search(r"(25\d{2})", p)
        if not m_yr:
            continue
        yr = int(m_yr.group(1))
        is_partial = "(" in p or "ม.ค." in p or "ส.ค." in p
        mo = None
        if "ส.ค." in p:
            mo = 8
        label = p if is_partial else f"ทั้งปี {yr}"
        parsed.append((yr, mo, label, round(float(r.val), 2), is_partial))

    by_yr = {yr: val for yr, _mo, _lbl, val, partial in parsed if not partial}
    rows: list[dict[str, Any]] = []
    for yr, mo, label, val, is_partial in sorted(parsed, key=lambda x: (x[0], x[1] or 12)):
        prev = by_yr.get(yr - 1)
        rows.append(
            {
                "record_hash": compute_record_hash("ind", "212", "mukdahan_transit_trade", yr, label),
                "route_id": "212",
                "hub": "Mukdahan",
                "indicator_code": "mukdahan_transit_trade",
                "indicator_name_th": "มูลค่าสินค้าผ่านแดนมุกดาหาร (ขาเข้า+ขาออก)",
                "year_be": yr,
                "month_num": mo,
                "period_label": label,
                "value": val,
                "prev_year_value": prev,
                "yoy_pct": _safe_yoy(val, prev),
                "unit_th": "ล้านบาท",
                "is_ytd_partial": is_partial,
                "source_org_th": "สำนักงานพาณิชย์จังหวัดมุกดาหาร",
                "source_url": source_url,
                "scraped_at": ts,
            }
        )
    return rows


# --- Persistence & Runner ---


def _upsert_df(conn: duckdb.DuckDBPyConnection, table: str, rows: list[dict[str, Any]], mode: str = "ignore") -> int:
    if not rows:
        return 0
    df = pd.DataFrame(rows)
    pk = "cam_id" if table == "live_cameras" else "record_hash"
    df = df.drop_duplicates(subset=[pk])
    for ts_col in ("scraped_at", "observed_at"):
        if ts_col in df.columns:
            df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
    if "obs_date" in df.columns:
        df["obs_date"] = pd.to_datetime(df["obs_date"]).dt.date

    before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchall()[0][0]
    tmp_name = f"_tmp_{table}"
    conn.register(tmp_name, df)
    try:
        cols = ", ".join(df.columns)
        if mode == "replace":
            conn.execute(f"INSERT OR REPLACE INTO {table} ({cols}) SELECT {cols} FROM {tmp_name}").fetchall()
        else:
            conn.execute(
                f"INSERT INTO {table} ({cols}) SELECT {cols} FROM {tmp_name} "
                f"ON CONFLICT ({pk}) DO NOTHING"
            ).fetchall()
    finally:
        conn.unregister(tmp_name)
    after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchall()[0][0]
    return int(after - before)


def _refresh_indicator_row(conn: duckdb.DuckDBPyConnection, rows: list[dict[str, Any]]) -> int:
    return _upsert_df(conn, "corridor_monthly_indicators", rows, mode="replace")


def collect_and_load_live_2569(
    db_path: Path = DEFAULT_DB_PATH,
    config: ScraperConfig | None = None,
    use_cache_monthly: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fetch all verified live/daily/monthly BE 2569 feeds politely and load into DuckDB."""
    cfg = config or ScraperConfig(db_path=db_path)
    cfg.ensure_dirs()
    lock = get_db_lock(db_path)
    live_cache = RawCache(cfg.cache_dir, ttl_seconds=300)
    monthly_cache = RawCache(cfg.cache_dir, ttl_seconds=6 * 3600)
    http_live = PoliteHTTPClient(cache=live_cache, use_cache=False)
    http_monthly = PoliteHTTPClient(
        cache=monthly_cache,
        use_cache=use_cache_monthly,
        min_interval_sec=10.5,
    )

    stats: dict[str, Any] = {
        "traffic_index": None,
        "cameras_fetched": 0,
        "doh_cameras": 0,
        "daily_road_rows": 0,
        "indicator_rows": 0,
        "rows_added": 0,
        "sources_ok": [],
        "sources_failed": [],
        "http_status_code": 200,
    }

    idx_row: dict[str, Any] | None = None
    cam_rows: list[dict[str, Any]] = []
    daily_rows: list[dict[str, Any]] = []
    ind_rows: list[dict[str, Any]] = []
    bridge_detail_rows: list[dict[str, Any]] = []

    def _fetch_bytes(url: str, namespace: str) -> bytes:
        resp = http_monthly.get(url, namespace=namespace)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code} for {url}")
        return resp.content

    # 1. Live Thailand traffic index
    try:
        payload, _ = http_live.get_json(LONGDO_TRAFFIC_INDEX_URL, namespace="live_traffic_index", use_cache=False)
        idx_row = parse_longdo_traffic_index(payload)
        stats["traffic_index"] = idx_row["index_value"] if idx_row else None
        stats["sources_ok"].append("longdo_traffic_index")
    except Exception as exc:
        logger.warning("Longdo traffic index failed: %s", exc)
        stats["sources_failed"].append(f"longdo_traffic_index: {exc}")

    # 2. Live CCTV cameras (188 DOH + others)
    try:
        cams_payload, _ = http_live.get_json(LONGDO_CAMERAS_FEED_URL, namespace="live_cameras", use_cache=False)
        cam_rows = parse_longdo_cameras(cams_payload)
        stats["cameras_fetched"] = len(cam_rows)
        stats["doh_cameras"] = sum(1 for c in cam_rows if c["is_doh"])
        stats["sources_ok"].append("longdo_cameras")
    except Exception as exc:
        logger.warning("Longdo cameras failed: %s", exc)
        stats["sources_failed"].append(f"longdo_cameras: {exc}")

    # 3. MOT daily road traffic 2569 (up to Dec 24, 2026)
    try:
        b = _fetch_bytes(MOT_PASSENGERS_2569_URL, namespace="mot_daily_2569")
        daily_rows = parse_mot_daily_road_2569(b)
        stats["daily_road_rows"] = len(daily_rows)
        stats["sources_ok"].append("mot_passengers69")
    except Exception as exc:
        logger.warning("MOT passengers69 failed: %s", exc)
        stats["sources_failed"].append(f"mot_passengers69: {exc}")

    # 4. PAT Laem Chabang Port monthly TEU/cargo (up to Oct 2569)
    try:
        b = _fetch_bytes(LCB_PORT_MONTHLY_XLS_URL, namespace="lcb_port_2569")
        ind_rows.extend(parse_lcb_port_monthly(b))
        stats["sources_ok"].append("lcb_port_monthly")
    except Exception as exc:
        logger.warning("LCB port xls failed: %s", exc)
        stats["sources_failed"].append(f"lcb_port_monthly: {exc}")

    # 5. Nong Khai border/transit trade monthly CSV (up to Oct 2569)
    try:
        b = _fetch_bytes(NONGKHAI_TRADE_CSV_URL, namespace="nongkhai_trade_2569")
        ind_rows.extend(parse_nongkhai_trade_monthly(b))
        stats["sources_ok"].append("nongkhai_trade_monthly")
    except Exception as exc:
        logger.warning("Nong Khai trade failed: %s", exc)
        stats["sources_failed"].append(f"nongkhai_trade_monthly: {exc}")

    # 6. Nong Khai Friendship Bridge 1 freight trucks XLSX (up to Sep 2569)
    try:
        b = _fetch_bytes(NONGKHAI_TRUCKS_XLSX_URL, namespace="nongkhai_trucks_2569")
        ind_rows.extend(parse_nongkhai_bridge_trucks(b))
        bridge_detail_rows = parse_nongkhai_bridge_trucks_detail(b)
        stats["sources_ok"].append("nongkhai_bridge_trucks")
    except Exception as exc:
        logger.warning("Nong Khai trucks failed: %s", exc)
        stats["sources_failed"].append(f"nongkhai_bridge_trucks: {exc}")

    # 7. Mukdahan transit trade CSV (2561..2569 Jan-Aug)
    try:
        b = _fetch_bytes(MUKDAHAN_TRANSIT_CSV_URL, namespace="mukdahan_transit_2569")
        ind_rows.extend(parse_mukdahan_transit_trade(b))
        stats["sources_ok"].append("mukdahan_transit_trade")
    except Exception as exc:
        logger.warning("Mukdahan transit failed: %s", exc)
        stats["sources_failed"].append(f"mukdahan_transit_trade: {exc}")

    stats["indicator_rows"] = len(ind_rows)
    if not stats["sources_ok"]:
        stats["http_status_code"] = 502

    if not dry_run:
        with lock, duckdb.connect(str(db_path)) as conn:
            conn.execute(SCHEMA_DDL)
            conn.execute(VIEWS_DDL)
            added = 0
            if idx_row:
                added += _upsert_df(conn, "live_traffic_snapshots", [idx_row], mode="ignore")
            if cam_rows:
                added += _upsert_df(conn, "live_cameras", cam_rows, mode="replace")
            if daily_rows:
                added += _upsert_df(conn, "daily_road_traffic_2569", daily_rows, mode="replace")
            if ind_rows:
                added += _refresh_indicator_row(conn, ind_rows)
            if bridge_detail_rows:
                added += _upsert_df(conn, "border_bridge_trucks_detail", bridge_detail_rows, mode="replace")
            stats["rows_added"] = added

    return stats


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    res = collect_and_load_live_2569(use_cache_monthly=False)
    print(json.dumps(res, ensure_ascii=False, indent=2))
