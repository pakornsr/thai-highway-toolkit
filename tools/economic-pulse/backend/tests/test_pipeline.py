"""Unit & integration tests for the DOH Economic Pulse scraping and ETL pipeline."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from backend.etl_pipeline import (
    EconomicPulseETL,
    clean_thai_text,
    decode_bytes_thai,
    normalize_control_section,
    normalize_route_id,
    normalize_year_be_ce,
    parse_km_post,
    transform_aadt_df,
)
from backend.scrapers.doh_portal_scraper import (
    _looks_like_json_response,
    esri_json_to_geojson,
    extract_announcements_from_html,
    parse_json_or_jsonp,
)
from backend.scrapers.http_client import PoliteHTTPClient, RawCache
from backend.scrapers.open_data_harvester import (
    classify_dataset,
    extract_year_be,
    is_doh_package,
)
from backend.scrapers.report_pdf_extractor import (
    ReportPDFExtractor,
    detect_header_row,
    parse_csv_bytes,
    parse_excel_file,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ทล.212", "212"),
        ("ทล. 212", "212"),
        ("ทางหลวงหมายเลข 212", "212"),
        ("ทางหลวงแผ่นดินหมายเลข 0212", "212"),
        ("0212", "212"),
        ("212.0", "212"),
        ("ทล.๒๑๒", "212"),
        ("สาย 0004", "4"),
        ("ทางหลวงพิเศษหมายเลข 7", "M7"),
        ("M09", "M9"),
        ("AH01", "AH1"),
        ("", None),
        ("0", None),
    ],
)
def test_normalize_route_id(raw: str, expected: str | None) -> None:
    assert normalize_route_id(raw) == expected


def test_thai_encoding_and_text_cleanup() -> None:
    sample = "ทางหลวงหมายเลข ๒๑๒\u200b  ตอนควบคุม 0100"
    tis620_bytes = sample.replace("\u200b", "").encode("tis-620")
    decoded = decode_bytes_thai(tis620_bytes)
    assert "ทางหลวงหมายเลข" in decoded
    assert clean_thai_text(sample, convert_digits=True) == "ทางหลวงหมายเลข 212 ตอนควบคุม 0100"

    # UTF-8-SIG BOM handling
    utf8_sig = ("สายทาง,ปี\nทล.1,2568").encode("utf-8-sig")
    assert decode_bytes_thai(utf8_sig).startswith("สายทาง")


def test_lrs_helpers() -> None:
    assert parse_km_post("กม.248+145") == 248.145
    assert parse_km_post("12+500") == 12.5
    assert parse_km_post("กม. 15.25") == 15.25
    assert normalize_control_section("100") == "0100"
    assert normalize_control_section("0101.0") == "0101"
    assert normalize_year_be_ce("2568") == (2568, 2025)
    assert normalize_year_be_ce("2024") == (2567, 2024)
    assert normalize_year_be_ce("65") == (2565, 2022)


def test_raw_cache_hit_and_expiry(tmp_path: Path) -> None:
    cache = RawCache(tmp_path / "cache", ttl_seconds=60)
    assert cache.get("ns", "k1") is None
    cache.put(
        "ns",
        "k1",
        "https://example.org/data.json",
        "https://example.org/data.json",
        200,
        {"content-type": "application/json"},
        b'{"ok":true}',
    )
    hit = cache.get("ns", "k1")
    assert hit is not None
    assert hit.from_cache is True
    assert hit.json() == {"ok": True}
    assert cache.stats() == {"hits": 1, "misses": 1}


def test_open_data_helpers() -> None:
    assert is_doh_package({"organization": {"name": "doh", "title": "กรมทางหลวง"}}) is True
    assert is_doh_package({"organization": {"name": "drr", "title": "กรมทางหลวงชนบท"}}) is False
    assert classify_dataset("ข้อมูลปริมาณการจราจรบนทางหลวง") == "aadt"
    assert classify_dataset("สถานีตรวจสอบน้ำหนัก ปี 2568") == "weight_station"
    assert classify_dataset("ระยะทางในความรับผิดชอบตามลักษณะผิวทาง") == "highway_network"
    assert extract_year_be("aadt-68.csv") == 2568
    assert extract_year_be("ปริมาณจราจร ปี 2565") == 2565


def test_portal_scraper_helpers() -> None:
    assert _looks_like_json_response("https://x.doh.go.th/api/traffic", "application/json") is True
    assert _looks_like_json_response("https://x.doh.go.th/static/app.js", "application/javascript") is False
    assert _looks_like_json_response("https://google-analytics.com/collect", "application/json") is False

    esri = {
        "features": [
            {"attributes": {"ROUTE": "ทล.212", "NAME": "ทดสอบ"}, "geometry": {"x": 104.1, "y": 17.4}}
        ]
    }
    geo, converted = esri_json_to_geojson(esri)
    assert converted is True
    assert geo["type"] == "FeatureCollection"
    assert geo["features"][0]["geometry"] == {"type": "Point", "coordinates": [104.1, 17.4]}

    jsonp = b'cb({"count": 3});'
    assert parse_json_or_jsonp(jsonp) == {"count": 3}

    html = '<a href="/news/1">เบี่ยงการจราจร ทางหลวงหมายเลข 304 กม.248+145</a>'
    anns = extract_announcements_from_html(html, "https://www.doh.go.th/", "doh_main")
    assert len(anns) == 1
    assert anns[0].category_hint == "roadwork_detour"

    # Telemetry / third-party noise filtered out
    assert _looks_like_json_response("https://ipinfo.io/json", "application/json") is False
    assert _looks_like_json_response("https://maps.googleapis.com/maps/api/mapsjs/gen_204", "application/json") is False


def test_real_doh_aadt_and_indexed_weight_station_mapping(tmp_path: Path) -> None:
    df = pd.DataFrame(
        [
            {
                "ทางหลวงสาย": "1",
                "ตอนควบคุม": "102",
                "ชื่อสายทาง": "แยกคปอ. - สนามกีฬาธูปะเตมีย์",
                "จุดสำรวจ": "25+556",
                "รถยนต์นั่ง (ไม่เกิน 7 คน)": "21229",
                "รถบรรทุก ขนาดเล็ก (4 ล้อ)": "11690",
                "รถบรรทุกขนาด 2 เพลา (6 ล้อ)": "475",
                "รถบรรทุกขนาด 3 เพลา (10 ล้อ)": "158",
                "รถบรรทุกพ่วง (มากกว่า 3 เพลา)": "51",
                "รถบรรทุกกึ่งพ่วง (มากกว่า 3 เพลา)": "66",
                "รวม": "47413",
                "% ของ ยานยนต์ หนัก": "5.393",
            }
        ]
    )
    aadt_rows = transform_aadt_df(df, "test", "https://example.org/adtmain68.xlsx", "2026-12-25T06:00:00+00:00", "2568")
    assert len(aadt_rows) == 1
    r = aadt_rows[0]
    assert r["route_id"] == "1"
    assert r["control_section"] == "0102"
    assert r["km_start"] == 25.556
    assert r["light_truck"] == 11690.0
    assert r["medium_truck"] == 475.0
    assert r["heavy_truck"] == 158.0
    assert r["full_trailer"] == 51.0
    assert r["semi_trailer"] == 66.0
    assert r["aadt_total"] == 47413.0
    assert r["heavy_truck_share_pct"] == 5.393

    # Indexed map JSON from highwayweigh.go.th/api/api/map-all/37
    ws_json = tmp_path / "map37.json"
    ws_json.write_text(
        json.dumps(
            {
                "0": {
                    "id": 42,
                    "region": "north",
                    "name": "สถานีตรวจสอบน้ำหนัก แม่ใจ (ขาเข้า)",
                    "description": "<p>ที่ตั้ง บนทางหลวงหมายเลข 1 ที่ ก.ม. 89+275 จ.พะเยา</p>",
                    "latitude": "19.413833",
                    "longitude": "99.769600",
                },
                "1": {
                    "id": 43,
                    "region": "northeast",
                    "name": "สถานีตรวจสอบน้ำหนัก ทดสอบ (ขาออก)",
                    "description": "<p>บนทางหลวงหมายเลข 212 กม.12+500</p>",
                    "latitude": "17.4",
                    "longitude": "104.7",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    etl = EconomicPulseETL(db_path=tmp_path / "ws.duckdb")
    etl.load_portal_manifest(
        {
            "captures": [
                {
                    "target_name": "weight_stations_map",
                    "page_url": "https://www.highwayweigh.go.th/stations/weight_stations_map/map",
                    "response_url": "https://www.highwayweigh.go.th/api/api/map-all/37",
                    "category_hint": "weight_station_map",
                    "is_geojson": False,
                    "from_cache": False,
                    "local_path": str(ws_json),
                    "captured_at": "2026-12-25T06:00:00+00:00",
                }
            ],
            "announcements": [],
        }
    )
    with etl.connect() as conn:
        ws_rows = conn.execute(
            "SELECT station_id, route_id, km_post, direction, province, latitude, longitude "
            "FROM weight_stations ORDER BY station_id"
        ).fetchall()
        assert len(ws_rows) == 2
        assert ws_rows[0] == ("42", "1", 89.275, "ขาเข้า", "พะเยา", 19.413833, 99.7696)
        assert ws_rows[1] == ("43", "212", 12.5, "ขาออก", None, 17.4, 104.7)


def test_report_extractor_parsing(tmp_path: Path) -> None:
    # TIS-620 CSV parsing
    csv_raw = "ทางหลวงสาย,ตอนควบคุม,ชื่อสายทาง,รวมทั้งสิ้น\nทล.212,0100,หนองคาย-อุบล,12500\n".encode(
        "tis-620"
    )
    tables = parse_csv_bytes(csv_raw)
    assert len(tables) == 1
    _, df = tables[0]
    assert len(df) == 1
    assert df.iloc[0]["ทางหลวงสาย"] == "ทล.212"

    # Multi-row title banner Excel header detection
    xlsx_path = tmp_path / "sample_aadt.xlsx"
    rows = [
        ["รายงานปริมาณจราจรประจำปี 2568", "", "", ""],
        ["สำนักอำนวยความปลอดภัย กรมทางหลวง", "", "", ""],
        ["ทางหลวงสาย", "ตอนควบคุม", "ชื่อสายทาง", "รวมทั้งสิ้น"],
        ["ทางหลวงหมายเลข 212", "100", "สายหลัก", "18400"],
    ]
    pd.DataFrame(rows).to_excel(xlsx_path, index=False, header=False)
    assert detect_header_row(rows) == 2
    sheets = parse_excel_file(xlsx_path)
    assert len(sheets) == 1
    assert list(sheets[0][1].columns) == ["ทางหลวงสาย", "ตอนควบคุม", "ชื่อสายทาง", "รวมทั้งสิ้น"]
    assert sheets[0][1].iloc[0]["รวมทั้งสิ้น"] == "18400"

    # HTML link discovery
    extractor = ReportPDFExtractor()
    html = (
        '<a href="uploads/adtmain68.xlsx">ปี 2568</a>'
        '<a href="uploads/prb4pdf.pdf">พรบ</a>'
    )
    links = extractor.discover_links_from_html(
        html,
        {
            "name": "bhs_test",
            "url": "https://bhs.doh.go.th/test/",
            "priority_keywords": ("adt",),
            "exclude_keywords": ("prb",),
        },
    )
    assert len(links) == 1
    assert links[0].file_ext == ".xlsx"
    assert links[0].year_be == 2568


def test_duckdb_etl_idempotent_dedup_and_lineage(tmp_path: Path) -> None:
    db_path = tmp_path / "test_pulse.duckdb"
    csv_path = tmp_path / "aadt65.csv"
    csv_path.write_bytes(
        (
            "ทางหลวงสาย,ตอนควบคุม,ชื่อสายทาง,จุดสำรวจ,รถยนต์นั่ง (ไม่เกิน 7 คน),รถบรรทุกขนาดใหญ่,รถพ่วง,รวมทั้งสิ้น\n"
            "ทล.212,100,นครพนม-อุบล,กม.10+200,5000,1200,300,6500\n"
            "ทางหลวงหมายเลข 212,100,นครพนม-อุบล,กม.10+200,5000,1200,300,6500\n"
            "0212,0200,นครพนม-อุบล,กม.20+000,4000,800,200,5000\n"
        ).encode("utf-8-sig")
    )
    manifest = {
        "finished_at": "2026-12-25T06:00:00+00:00",
        "datasets": [],
        "arcgis_items": [],
        "resources": [
            {
                "catalog": "data_go_th",
                "dataset_id": "ds-1",
                "dataset_title": "ปริมาณจราจรบนทางหลวง ปี 2565",
                "category": "aadt",
                "resource_id": "res-1",
                "resource_name": "65.csv",
                "format": "CSV",
                "url": "https://data.go.th/dataset/ds-1/resource/res-1/download/65.csv",
                "year_be": 2565,
                "status": "downloaded",
                "local_path": str(csv_path),
                "scraped_at": "2026-12-25T06:00:00+00:00",
            }
        ],
    }

    etl = EconomicPulseETL(db_path=db_path)
    r1 = etl.run_from_manifests(manifest_dir=tmp_path, mode="test", open_data_manifest=manifest)
    r2 = etl.run_from_manifests(manifest_dir=tmp_path, mode="test", open_data_manifest=manifest)

    # First run inserts 2 unique rows (duplicate row 1 & 2 collapsed); second run inserts 0!
    assert r1["table_counts"]["aadt_traffic_counts"] == 2
    assert r2["table_counts"]["aadt_traffic_counts"] == 2
    assert r2["inserted"]["open_data"]["aadt_inserted"] == 0

    # Cross-source duplicate (same observation published in BHS Excel & data.go.th CSV) also dedupes.
    dup_manifest = {
        **manifest,
        "resources": [
            {
                **manifest["resources"][0],
                "resource_id": "res-other",
                "url": "https://bhs.doh.go.th/wp-content/uploads/2026/05/adtmain65.xlsx",
            }
        ],
    }
    r3 = etl.run_from_manifests(manifest_dir=tmp_path, mode="test", open_data_manifest=dup_manifest)
    assert r3["table_counts"]["aadt_traffic_counts"] == 2
    assert r3["inserted"]["open_data"]["aadt_inserted"] == 0

    with etl.connect() as conn:
        rows = conn.execute(
            "SELECT route_id, control_section, year_be, year_ce, aadt_total, heavy_truck_share_pct, source_url, scraped_at "
            "FROM aadt_traffic_counts ORDER BY control_section"
        ).fetchall()
        assert rows[0][0] == "212"
        assert rows[0][1] == "0100"
        assert rows[0][2] == 2565
        assert rows[0][3] == 2022
        assert rows[0][4] == 6500.0
        assert rows[0][5] == pytest.approx(23.08, abs=0.01)
        assert rows[0][6].startswith("https://data.go.th/")
        assert rows[0][7] is not None
        assert rows[1][0] == "212"
        assert rows[1][1] == "0200"

        summary = conn.execute("SELECT route_id, total_segment_aadt, total_heavy_freight FROM v_route_freight_summary").fetchall()
        assert summary == [("212", 11500.0, 2500.0)]
