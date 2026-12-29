"""Phase 2 pytest suite: Thai roadwork NLP, Analytics Engine, APScheduler, and FastAPI."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi.testclient import TestClient

from backend.analytics import (
    EconomicPulseAnalytics,
    extract_km_range_from_thai_text,
    extract_roadwork_events_from_html,
    extract_roadwork_events_from_json,
    extract_routes_from_thai_text,
    parse_thai_roadwork_text,
)
from backend.api import create_app
from backend.etl_pipeline import EconomicPulseETL, compute_record_hash
from backend.scheduler import JobResult, ScrapeScheduler


def _seed_aadt_rows(db_path: Path, rows: list[dict]) -> None:
    etl = EconomicPulseETL(db_path=db_path)
    records = []
    for r in rows:
        rec = {
            "record_hash": compute_record_hash(
                "aadt",
                r["route_id"],
                r["control_section"],
                r.get("survey_point", "10+000"),
                r["year_be"],
                r["aadt_total"],
            ),
            "route_id": r["route_id"],
            "route_id_raw": r["route_id"],
            "control_section": r["control_section"],
            "route_name": r.get("route_name", f"Route {r['route_id']}"),
            "survey_point": r.get("survey_point", "10+000"),
            "province": r.get("province", "ทดสอบ"),
            "highway_district": "ขท.ทดสอบ",
            "year_be": r["year_be"],
            "year_ce": r["year_be"] - 543,
            "aadt_total": float(r["aadt_total"]),
            "pcu_total": None,
            "car_le7": float(r.get("car_le7", 5000)),
            "car_gt7": None,
            "light_bus": None,
            "medium_bus": None,
            "heavy_bus": None,
            "light_truck": float(r.get("light_truck", 1000)),
            "medium_truck": float(r.get("medium_truck", 400)),
            "heavy_truck": float(r["heavy_truck"]),
            "semi_trailer": float(r.get("semi_trailer", 0)),
            "full_trailer": float(r.get("full_trailer", 0)),
            "motorcycle": None,
            "heavy_truck_share_pct": None,
            "km_start": r.get("km_start"),
            "km_end": r.get("km_end"),
            "extra_json": None,
            "source_module": "pytest_seed",
            "source_url": f"https://data.go.th/test/{r['year_be']}.csv",
            "scraped_at": "2026-12-25T06:00:00+00:00",
        }
        records.append(rec)

    with etl.connect() as conn:
        df = pd.DataFrame(records).drop_duplicates(subset=["record_hash"])
        df["scraped_at"] = pd.to_datetime(df["scraped_at"], utc=True)
        conn.register("_seed_aadt", df)
        try:
            cols = ", ".join(df.columns)
            conn.execute(
                f"INSERT INTO aadt_traffic_counts ({cols}) SELECT {cols} FROM _seed_aadt "
                "ON CONFLICT (record_hash) DO NOTHING"
            ).fetchall()
        finally:
            conn.unregister("_seed_aadt")


def _seed_weight_station(db_path: Path, station_id: str, route_id: str, name: str) -> None:
    etl = EconomicPulseETL(db_path=db_path)
    with etl.connect() as conn:
        conn.execute(
            "INSERT INTO weight_stations "
            "(record_hash, station_id, station_name, route_id, route_id_raw, latitude, longitude, source_module, source_url, scraped_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                compute_record_hash("ws", station_id),
                station_id,
                name,
                route_id,
                route_id,
                16.5,
                104.7,
                "pytest_seed",
                "https://www.highwayweigh.go.th/api/api/map-all/37",
                pd.to_datetime("2026-12-25T06:00:00+00:00", utc=True).to_pydatetime(),
            ],
        ).fetchall()


def test_thai_roadwork_nlp_html_and_json_extraction() -> None:
    # Route + KM range + Thai digits + date range extraction
    assert extract_routes_from_thai_text("ประกาศปิดเบี่ยงจราจร ทล.๒๑๒ และทางหลวงพิเศษหมายเลข 7") == [
        ("M7", "ทางหลวงพิเศษหมายเลข 7"),
        ("212", "ทล.212"),
    ]
    assert extract_km_range_from_thai_text("ระหว่าง กม.248+145 - กม.248+165") == (248.145, 248.165)
    assert extract_km_range_from_thai_text("ก.ม. 48+800 ถึง 45+200") == (45.2, 48.8)
    assert extract_km_range_from_thai_text("ที่ กม.89+275") == (89.275, 89.275)

    sample_html = """
    <html><body>
      <div class="news-card">
        <h3><a href="/news/304-detour">ประกาศปิดเบี่ยงจราจร เพื่อดำเนินการก่อสร้างพื้นผิวถนน</a></h3>
        <p>แขวงทางหลวงนครราชสีมาที่ 3 แจ้งปิดเบี่ยงจราจร ทางหลวงหมายเลข 304
        ระหว่าง กม.248+145 - กม.248+165 ระหว่างวันที่ 1 – 31 พฤษภาคม 2569</p>
      </div>
      <li class="alert-item">
        <a href="/news/2-flood">เตือนอุทกภัย น้ำท่วมผิวจราจร ทล.2 กม.110+000 - กม.115+500</a>
      </li>
      <li class="alert-item">
        <a href="/news/meeting">ประชาสัมพันธ์ประชุมประจำเดือนกรมทางหลวง</a>
      </li>
    </body></html>
    """
    events = extract_roadwork_events_from_html(sample_html, page_url="https://www.doh.go.th/")
    by_route = {e.route_id: e for e in events}
    assert "304" in by_route
    assert by_route["304"].event_category == "lane_diversion"
    assert by_route["304"].is_maintenance_related is True
    assert by_route["304"].is_weather_related is False
    assert by_route["304"].km_start == 248.145
    assert by_route["304"].km_end == 248.165
    assert by_route["304"].date_range_text == "1 – 31 พฤษภาคม 2569"

    assert "2" in by_route
    assert by_route["2"].event_category == "flood"
    assert by_route["2"].is_weather_related is True
    assert by_route["2"].km_start == 110.0
    assert by_route["2"].km_end == 115.5
    # Non-disruption news must be ignored.
    assert len(events) == 2

    # Simulated GeoJSON portal payload
    geojson_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "title": "งานซ่อมบำรุงและปรับปรุงผิวทาง",
                    "route": "ทล.212",
                    "km_range": "22+000 - 25+500",
                    "detail": "ปิดช่องทางขวาชั่วคราว",
                },
                "geometry": {"type": "Point", "coordinates": [104.72, 16.54]},
            }
        ],
    }
    json_events = extract_roadwork_events_from_json(
        geojson_payload, source_url="https://highwaytraffic.go.th/api/events"
    )
    assert len(json_events) == 1
    assert json_events[0].route_id == "212"
    assert json_events[0].km_start == 22.0
    assert json_events[0].km_end == 25.5
    assert json_events[0].is_maintenance_related is True


def test_corridor_momentum_and_maintenance_vs_economic_attribution(tmp_path: Path) -> None:
    db_path = tmp_path / "pulse_test.duckdb"
    # Baseline BE 2565 across priority corridors (212, 2, 7, 4)
    _seed_aadt_rows(
        db_path,
        [
            # Route 212 Mukdahan: two sections
            {"route_id": "212", "control_section": "0200", "year_be": 2565, "aadt_total": 10000, "heavy_truck": 1000, "km_start": 20.0, "km_end": 30.0},
            {"route_id": "212", "control_section": "0300", "year_be": 2565, "aadt_total": 8000, "heavy_truck": 1000, "km_start": 150.0, "km_end": 160.0},
            # Route 2 Nong Khai
            {"route_id": "2", "control_section": "0100", "year_be": 2565, "aadt_total": 30000, "heavy_truck": 4000, "km_start": 110.0, "km_end": 120.0},
            # Route 7 Laem Chabang (expanding!)
            {"route_id": "7", "control_section": "0100", "year_be": 2565, "aadt_total": 60000, "heavy_truck": 8000, "km_start": 10.0, "km_end": 25.0},
            # Route 4 Sadao (true economic slowdown - no roadwork!)
            {"route_id": "4", "control_section": "0100", "year_be": 2565, "aadt_total": 25000, "heavy_truck": 3000, "km_start": 400.0, "km_end": 410.0},
        ],
    )
    _seed_weight_station(db_path, "ws-212", "212", "สถานีตรวจสอบน้ำหนัก มุกดาหาร")

    analytics = EconomicPulseAnalytics(db_path=db_path)

    # First computation (baseline only)
    res_base = analytics.compute_corridor_pulse(persist=True)
    priority_order = [c["route_id"] for c in res_base["corridors"][:4]]
    assert priority_order == ["212", "2", "7", "4"]
    assert res_base["corridors"][0]["signal"] == "BASELINE_ONLY"
    assert res_base["corridors"][0]["weight_station_count"] == 1

    # Simulate scraped DOH roadwork HTML (overlapping Route 212 sec 0200 only, NOT sec 0300) + flood on Route 2
    analytics.ingest_roadwork_html(
        """
        <div class="news-card">
          <a href="https://www.doh.go.th/news/212">ประกาศปิดเบี่ยงจราจร งานซ่อมบำรุง ทล.212 กม.22+000 - กม.25+500</a>
        </div>
        <div class="news-card">
          <a href="https://www.doh.go.th/news/2">อุทกภัยน้ำท่วม ทางหลวงหมายเลข 2 กม.112+000 - กม.116+000</a>
        </div>
        """,
        page_url="https://www.doh.go.th/",
    )

    # Now ingest NEW BE 2568 scraped counts!
    _seed_aadt_rows(
        db_path,
        [
            # Route 212 sec 0200 drops -30% (overlaps roadwork KM 22-25.5 -> MAINTENANCE_DISRUPTION)
            {"route_id": "212", "control_section": "0200", "year_be": 2568, "aadt_total": 7500, "heavy_truck": 700, "km_start": 20.0, "km_end": 30.0},
            # Route 212 sec 0300 drops -20% (KM 150-160 far from KM 22-25.5 -> TRUE_ECONOMIC_SLOWDOWN)
            {"route_id": "212", "control_section": "0300", "year_be": 2568, "aadt_total": 6800, "heavy_truck": 800, "km_start": 150.0, "km_end": 160.0},
            # Route 2 drops -15% (overlaps flood KM 112-116 -> WEATHER_DISRUPTION)
            {"route_id": "2", "control_section": "0100", "year_be": 2568, "aadt_total": 26000, "heavy_truck": 3400, "km_start": 110.0, "km_end": 120.0},
            # Route 7 expands +25% (Laem Chabang export boom -> EXPANSION)
            {"route_id": "7", "control_section": "0100", "year_be": 2568, "aadt_total": 72000, "heavy_truck": 10000, "km_start": 10.0, "km_end": 25.0},
            # Route 4 drops -20% (no roadwork/weather -> SLOWDOWN / TRUE_ECONOMIC_SLOWDOWN)
            {"route_id": "4", "control_section": "0100", "year_be": 2568, "aadt_total": 21000, "heavy_truck": 2400, "km_start": 400.0, "km_end": 410.0},
        ],
    )

    res = analytics.compute_corridor_pulse(persist=True)
    cmap = {c["route_id"]: c for c in res["corridors"]}

    # Route 212: total heavy 2000 -> 1500 (-25%), masked by maintenance!
    assert cmap["212"]["freight_momentum_pct"] == pytest.approx(-25.0)
    assert cmap["212"]["signal"] == "MAINTENANCE_MASKED"
    assert cmap["212"]["momentum_score"] == pytest.approx(12.5)
    assert cmap["212"]["active_roadwork_count"] == 1

    # Route 2: -15%, weather disruption!
    assert cmap["2"]["freight_momentum_pct"] == pytest.approx(-15.0)
    assert cmap["2"]["signal"] == "WEATHER_DISRUPTION"

    # Route 7: +25%, expansion!
    assert cmap["7"]["freight_momentum_pct"] == pytest.approx(25.0)
    assert cmap["7"]["signal"] == "EXPANSION"
    assert cmap["7"]["momentum_score"] == pytest.approx(87.5)

    # Route 4: -20%, true economic slowdown!
    assert cmap["4"]["freight_momentum_pct"] == pytest.approx(-20.0)
    assert cmap["4"]["signal"] == "SLOWDOWN"

    # Segment-level KM cross-reference accuracy on Route 212!
    seg_212 = {
        a["control_section"]: a
        for a in res["anomalies"]
        if a["scope"] == "segment" and a["route_id"] == "212"
    }
    assert seg_212["0200"]["classification"] == "MAINTENANCE_DISRUPTION"
    assert seg_212["0200"]["is_maintenance_explained"] is True
    assert seg_212["0300"]["classification"] == "TRUE_ECONOMIC_SLOWDOWN"
    assert seg_212["0300"]["is_maintenance_explained"] is False

    # Corridor-level anomaly for Route 4
    cor_4 = [a for a in res["anomalies"] if a["scope"] == "corridor" and a["route_id"] == "4"]
    assert len(cor_4) == 1
    assert cor_4[0]["classification"] == "TRUE_ECONOMIC_SLOWDOWN"


def test_scheduler_triggers_and_scrape_logs_transitions(tmp_path: Path) -> None:
    db_path = tmp_path / "sched_test.duckdb"

    # Validate 1-6 hour constraint for lightweight scrapers
    with pytest.raises(ValueError):
        ScrapeScheduler(db_path=db_path, lightweight_interval_hours=12)

    state = {"mode": "changed_1"}

    def fake_incidents(_dry_run: bool) -> JobResult:
        if state["mode"] == "changed_1":
            return JobResult(rows_added=3, http_status_code=200, payload_sha256="hash_v1", source_url="https://www.doh.go.th/")
        if state["mode"] == "same":
            return JobResult(rows_added=0, http_status_code=200, payload_sha256="hash_v1", source_url="https://www.doh.go.th/")
        if state["mode"] == "hash_changed":
            return JobResult(rows_added=0, http_status_code=200, payload_sha256="hash_v2", source_url="https://www.doh.go.th/")
        if state["mode"] == "http_503":
            return JobResult(rows_added=0, http_status_code=503, payload_sha256=None, source_url="https://www.doh.go.th/")
        raise RuntimeError("boom timeout")

    sched = ScrapeScheduler(
        db_path=db_path,
        lightweight_interval_hours=2,
        job_handlers={"lightweight_incidents": fake_incidents},
    )

    # Check APScheduler registered trigger types (lightweight=Interval 2h, heavy=Cron weekly)
    ap_jobs = {j.id: j for j in sched._scheduler.get_jobs()}
    assert isinstance(ap_jobs["lightweight_incidents"].trigger, IntervalTrigger)
    assert ap_jobs["lightweight_incidents"].trigger.interval.total_seconds() == 2 * 3600
    assert isinstance(ap_jobs["lightweight_weight_map"].trigger, IntervalTrigger)
    assert isinstance(ap_jobs["heavy_open_data"].trigger, CronTrigger)
    assert isinstance(ap_jobs["heavy_reports"].trigger, CronTrigger)

    log1 = sched.run_job("lightweight_incidents", trigger_type="manual")
    assert log1["status"] == "Changed"
    assert log1["rows_added"] == 3
    assert log1["http_status_code"] == 200

    state["mode"] = "same"
    log2 = sched.run_job("lightweight_incidents", trigger_type="scheduled")
    assert log2["status"] == "Success"
    assert log2["rows_added"] == 0

    state["mode"] = "hash_changed"
    log3 = sched.run_job("lightweight_incidents", trigger_type="scheduled")
    assert log3["status"] == "Changed"

    state["mode"] = "http_503"
    log4 = sched.run_job("lightweight_incidents", trigger_type="scheduled")
    assert log4["status"] == "Failed"
    assert log4["http_status_code"] == 503

    state["mode"] = "raise"
    log5 = sched.run_job("lightweight_incidents", trigger_type="scheduled")
    assert log5["status"] == "Failed"
    assert "RuntimeError" in log5["error_message"]

    status = sched.get_status(job_name="lightweight_incidents")
    assert status["status_counts"] == {"Changed": 2, "Success": 1, "Failed": 2}
    assert len(status["recent_logs"]) == 5


def test_fastapi_rest_endpoints(tmp_path: Path) -> None:
    db_path = tmp_path / "api_test.duckdb"
    _seed_aadt_rows(
        db_path,
        [
            {"route_id": "212", "control_section": "0100", "year_be": 2565, "aadt_total": 10000, "heavy_truck": 1000, "km_start": 10.0, "km_end": 20.0},
            {"route_id": "212", "control_section": "0100", "year_be": 2568, "aadt_total": 8500, "heavy_truck": 800, "km_start": 10.0, "km_end": 20.0},
            {"route_id": "7", "control_section": "0100", "year_be": 2565, "aadt_total": 50000, "heavy_truck": 6000, "km_start": 5.0, "km_end": 15.0},
            {"route_id": "7", "control_section": "0100", "year_be": 2568, "aadt_total": 58000, "heavy_truck": 7200, "km_start": 5.0, "km_end": 15.0},
        ],
    )

    def fake_portal(_dry_run: bool) -> JobResult:
        # Simulate lightweight scraper discovering a DOH Thai roadwork announcement!
        eng = EconomicPulseAnalytics(db_path=db_path)
        res = eng.ingest_roadwork_html(
            '<div class="news-card"><a href="https://www.doh.go.th/n1">ปิดเบี่ยงการจราจร ทล.212 กม.12+000 - กม.14+000</a></div>',
            page_url="https://www.doh.go.th/",
        )
        eng.compute_corridor_pulse(persist=True)
        return JobResult(rows_added=res["rows_added"], http_status_code=200, payload_sha256="portal-v1", source_url="https://www.doh.go.th/")

    sched = ScrapeScheduler(
        db_path=db_path,
        job_handlers={"lightweight_incidents": fake_portal},
    )
    app = create_app(db_path=db_path, scheduler=sched, start_scheduler=False)
    client = TestClient(app)

    # 1. Health check
    assert client.get("/api/health").status_code == 200

    # 2. Initial pulse (no roadwork yet -> Route 212 drop is TRUE_ECONOMIC_SLOWDOWN)
    r_cor = client.get("/api/pulse/corridors", params={"priority_only": "true"})
    assert r_cor.status_code == 200
    body = r_cor.json()
    assert [c["route_id"] for c in body["corridors"]] == ["212", "2", "7", "4"]
    assert body["corridors"][0]["signal"] == "SLOWDOWN"

    # 3. Trigger lightweight scraper via POST /api/scrapers/trigger
    r_trig = client.post("/api/scrapers/trigger", json={"job_name": "lightweight_incidents"})
    assert r_trig.status_code == 200
    trig_data = r_trig.json()
    assert trig_data["accepted"] is True
    assert trig_data["results"][0]["status"] == "Changed"
    assert trig_data["results"][0]["rows_added"] == 1

    # 4. Status reflects latest run in scrape_logs
    r_stat = client.get("/api/scrapers/status", params={"status": "Changed"})
    assert r_stat.status_code == 200
    assert len(r_stat.json()["recent_logs"]) == 1

    # 5. Pulse & Anomalies automatically updated -> Route 212 now MAINTENANCE_MASKED / MAINTENANCE_DISRUPTION!
    r_212 = client.get("/api/pulse/corridors", params={"route_id": "ทล.212"})
    assert r_212.status_code == 200
    assert r_212.json()["corridors"][0]["signal"] == "MAINTENANCE_MASKED"

    r_anom = client.get(
        "/api/anomalies",
        params={"classification": "MAINTENANCE_DISRUPTION", "include_roadwork_events": "true"},
    )
    assert r_anom.status_code == 200
    anom_body = r_anom.json()
    assert anom_body["total"] >= 1
    assert anom_body["anomalies"][0]["route_id"] == "212"
    assert len(anom_body["roadwork_events"]) == 1

    # 6. Validation errors return 400
    assert client.post("/api/scrapers/trigger", json={"job_name": "bogus"}).status_code == 400
    assert client.get("/api/anomalies", params={"classification": "INVALID"}).status_code == 400
