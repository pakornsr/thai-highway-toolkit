"""Unit & API tests for BE 2569 live, daily, and monthly Thai logistics feeds."""

from __future__ import annotations

import io
from pathlib import Path

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.etl_pipeline import SCHEMA_DDL, VIEWS_DDL
from backend.scrapers.live_2569_feeds import (
    _upsert_df,
    parse_longdo_cameras,
    parse_longdo_traffic_index,
    parse_mot_daily_road_2569,
    parse_mukdahan_transit_trade,
    parse_nongkhai_bridge_trucks,
    parse_nongkhai_trade_monthly,
)


def test_parse_longdo_index_and_cameras() -> None:
    row = parse_longdo_traffic_index({"index": 5.7, "time": 1798186200})
    assert row is not None
    assert row["index_value"] == 5.7
    assert row["observed_at"].startswith("2026-12-25")

    cams = parse_longdo_cameras(
        [
            {
                "camid": "DOH2-TEST-1",
                "title": "ทล.2 กม.120 โคราช",
                "organization": "กรมทางหลวง",
                "latitude": "14.97",
                "longitude": "102.09",
                "imgurl": "https://camera1.iticfoundation.org/test.jpg",
            },
            {
                "camid": "BAD-COORD",
                "title": "out of bounds",
                "latitude": "99.0",
                "longitude": "200.0",
            },
        ]
    )
    assert len(cams) == 1
    assert cams[0]["is_doh"] is True
    assert cams[0]["route_id"] == "2"


def test_parse_nongkhai_and_mukdahan_csv_and_xlsx() -> None:
    nk_csv = (
        "ปี,เดือน,ประเภทการค้า,ประเภท,มูลค่า,หน่วย\n"
        "2568,ตุลาคม,การค้าชายแดน,ส่งออก,100.0,ล้านบาท\n"
        "2568,ตุลาคม,การค้าผ่านแดน,นำเข้า,50.0,ล้านบาท\n"
        "2569,ตุลาคม,การค้าชายแดน,ส่งออก,120.0,ล้านบาท\n"
        "2569,ตุลาคม,การค้าผ่านแดน,นำเข้า,90.0,ล้านบาท\n"
    ).encode("utf-8-sig")
    nk_rows = parse_nongkhai_trade_monthly(nk_csv)
    oct_69 = [r for r in nk_rows if r["year_be"] == 2569 and r["month_num"] == 10][0]
    assert oct_69["value"] == pytest.approx(210.0)
    assert oct_69["prev_year_value"] == pytest.approx(150.0)
    assert oct_69["yoy_pct"] == pytest.approx(40.0)

    mdh_csv = (
        "จังหวัด,ประเภท,ปีงบประมาณ, มูลค่า ,หน่วย,หน่วยงานเจ้าของ\n"
        'มุกดาหาร,ผ่านแดนขาเข้า,2568,"100,000.00",ล้านบาท,พณ.มุกดาหาร\n'
        'มุกดาหาร,ผ่านแดนขาออก,2568,"20,000.00",ล้านบาท,พณ.มุกดาหาร\n'
        'มุกดาหาร,ผ่านแดนขาเข้า,2569 (ม.ค.-ส.ค.69),"140,000.00",ล้านบาท,พณ.มุกดาหาร\n'
        'มุกดาหาร,ผ่านแดนขาออก,2569 (ม.ค.-ส.ค.69),"40,000.00",ล้านบาท,พณ.มุกดาหาร\n'
    ).encode("utf-8-sig")
    mdh_rows = parse_mukdahan_transit_trade(mdh_csv)
    r69 = [r for r in mdh_rows if r["year_be"] == 2569][0]
    assert r69["value"] == pytest.approx(180000.0)
    assert r69["is_ytd_partial"] is True
    assert r69["yoy_pct"] == pytest.approx(50.0)

    # Nong Khai bridge trucks XLSX
    truck_buf = io.BytesIO()
    pd.DataFrame(
        [
            {"ปี": 2568, "เดือน": "กันยายน", "ประเภท": "รถยนต์บรรทุกสินค้าเข้า", "จำนวน": 4000},
            {"ปี": 2568, "เดือน": "กันยายน", "ประเภท": "รถยนต์บรรทุกสินค้าออก", "จำนวน": 6000},
            {"ปี": 2568, "เดือน": "กันยายน", "ประเภท": "รถยนต์บรรทุกไม่มีสินค้าเข้า", "จำนวน": 9000},
            {"ปี": 2569, "เดือน": "กันยายน", "ประเภท": "รถยนต์บรรทุกสินค้าเข้า", "จำนวน": 4500},
            {"ปี": 2569, "เดือน": "กันยายน", "ประเภท": "รถยนต์บรรทุกสินค้าออก", "จำนวน": 6500},
        ]
    ).to_excel(truck_buf, index=False)
    t_rows = parse_nongkhai_bridge_trucks(truck_buf.getvalue())
    sep_69 = [r for r in t_rows if r["year_be"] == 2569][0]
    assert sep_69["value"] == pytest.approx(11000.0)
    assert sep_69["yoy_pct"] == pytest.approx(10.0)


def test_parse_mot_daily_road_and_api_endpoint(tmp_path: Path) -> None:
    mot_buf = io.BytesIO()
    pd.DataFrame(
        [
            {"หน่วยงาน": "กทพ.", "ยานพาหนะ/ท่า": "รถยนต์ทุกประเภท (ทางด่วน)", "วันที่": "2026-12-24", "ปริมาณ": 1600000},
            {"หน่วยงาน": "กทพ.", "ยานพาหนะ/ท่า": "รถยนต์เฉพาะ 4 ล้อ (ทางด่วน)", "วันที่": "2026-12-24", "ปริมาณ": 1540000},
            {"หน่วยงาน": "ทล.", "ยานพาหนะ/ท่า": "รถยนต์ทุกประเภท (10 จุดสำรวจ)", "วันที่": "2026-11-03", "ปริมาณ": 880000},
            {"หน่วยงาน": "ทล.", "ยานพาหนะ/ท่า": "รถยนต์เฉพาะ 4 ล้อ (10 จุดสำรวจ)", "วันที่": "2026-11-03", "ปริมาณ": 730000},
        ]
    ).to_excel(mot_buf, sheet_name="Data69", index=False)
    daily_rows = parse_mot_daily_road_2569(mot_buf.getvalue())
    assert len(daily_rows) == 2
    exat = [r for r in daily_rows if r["metric_group"] == "exat_expressways"][0]
    assert exat["obs_date"] == "2026-12-24"
    assert exat["heavy_other_vehicles"] == pytest.approx(60000.0)

    db_path = tmp_path / "live2569.duckdb"
    with duckdb.connect(str(db_path)) as conn:
        conn.execute(SCHEMA_DDL)
        conn.execute(VIEWS_DDL)
        _upsert_df(conn, "live_traffic_snapshots", [parse_longdo_traffic_index({"index": 5.4, "time": 1798186200})], mode="ignore")
        _upsert_df(
            conn,
            "live_cameras",
            parse_longdo_cameras(
                [{"camid": "DOH-1", "title": "ทล.7 แหลมฉบัง", "organization": "กรมทางหลวง", "latitude": "13.1", "longitude": "100.9"}]
            ),
            mode="replace",
        )
        _upsert_df(conn, "daily_road_traffic_2569", daily_rows, mode="replace")

    app = create_app(db_path=db_path, start_scheduler=False)
    with TestClient(app) as client:
        res = client.get("/api/pulse/live2569")
        assert res.status_code == 200
        body = res.json()
        assert body["traffic_index"]["index_value"] == 5.4
        assert body["cameras_summary"]["doh_count"] == 1
        assert len(body["daily_road_latest"]) == 2
        assert "4" in body["corridors_missing_2569_open_data"]

        mres = client.get("/api/map/layers")
        assert mres.status_code == 200
        assert len(mres.json()["cameras"]) == 1

        sres = client.get("/api/scrapers/status")
        assert sres.status_code == 200
        src_ids = [s["id"] for s in sres.json()["sources"]]
        assert "live_2569" in src_ids

        eres = client.get("/api/pulse/economics")
        assert eres.status_code == 200
        ebody = eres.json()
        assert "nongkhai_divergence" in ebody
        assert "nongkhai_empty_backhaul" in ebody
        assert "high_freq_pulse" in ebody
        assert "fleet_composition" in ebody
        assert "weigh_station_check" in ebody
