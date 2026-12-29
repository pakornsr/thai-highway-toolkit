"""FastAPI REST API for Economic Pulse & Supply Chain Shadow Tracker.

Endpoints:
    GET  /api/health
    GET  /api/scrapers/status
    POST /api/scrapers/trigger
    GET  /api/pulse/corridors
    GET  /api/anomalies
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from backend.analytics import EconomicPulseAnalytics
from backend.config import DEFAULT_DB_PATH, DEFAULT_LIGHTWEIGHT_INTERVAL_HOURS
from backend.economics import compute_economics_report
from backend.map_data import (
    CORRIDOR_GEOMETRIES,
    STRATEGIC_GATEWAYS,
    interpolate_point_on_corridor,
)
from backend.scheduler import JOB_SPECS, ScrapeScheduler
from backend.scrapers.http_client import utc_now_iso

logger = logging.getLogger(__name__)


class TriggerRequest(BaseModel):
    job_name: str = Field(
        default="analytics_refresh",
        description=(
            "Job or tier to run: lightweight_incidents, lightweight_weight_map, "
            "heavy_open_data, heavy_reports, analytics_refresh, all_lightweight, all_heavy."
        ),
    )
    dry_run: bool = Field(default=False, description="Run without mutating external/DB state.")
    background: bool = Field(
        default=False,
        description="Execute asynchronously in a FastAPI background task instead of waiting.",
    )


class TriggerResponse(BaseModel):
    accepted: bool
    mode: Literal["sync", "background"]
    job_name: str
    results: list[dict[str, Any]] = Field(default_factory=list)


def create_app(
    db_path: Path | None = None,
    scheduler: ScrapeScheduler | None = None,
    analytics: EconomicPulseAnalytics | None = None,
    start_scheduler: bool | None = None,
    lightweight_interval_hours: int = DEFAULT_LIGHTWEIGHT_INTERVAL_HOURS,
) -> FastAPI:
    resolved_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    sched = scheduler or ScrapeScheduler(
        db_path=resolved_db,
        lightweight_interval_hours=lightweight_interval_hours,
    )
    eng = analytics or sched.analytics

    auto_start = (
        start_scheduler
        if start_scheduler is not None
        else os.getenv("DISABLE_SCHEDULER", "0") != "1"
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_start:
            sched.start()
        try:
            yield
        finally:
            if auto_start:
                sched.shutdown(wait=False)

    app = FastAPI(
        title="Economic Pulse & Supply Chain Shadow Tracker API",
        version="2.0.0",
        description=(
            "REST API exposing Thailand DOH incremental scrape scheduler status, "
            "Corridor Freight Momentum analytics (prioritizing Routes 212, 2, 7, 4), "
            "and Thai roadwork-cross-referenced traffic anomalies."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.scheduler = sched
    app.state.analytics = eng

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "scheduler_running": sched.is_running,
            "db_path": str(resolved_db),
        }

    @app.get("/api/scrapers/status")
    def get_scrapers_status(
        job_name: str | None = Query(default=None),
        status: str | None = Query(default=None, description="Filter logs: Success, Failed, Changed"),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        if job_name and job_name not in JOB_SPECS:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown job_name '{job_name}'. Valid: {sorted(JOB_SPECS)}",
            )
        if status and status not in {"Success", "Failed", "Changed"}:
            raise HTTPException(
                status_code=400,
                detail="status must be one of: Success, Failed, Changed",
            )
        base_status = sched.get_status(job_name=job_name, status_filter=status, limit=limit)

        # Compute live DuckDB record counts & last-synced timestamps for the 4 UI source panels.
        with eng._lock, eng._connect() as conn:
            aadt_cnt, aadt_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM aadt_traffic_counts WHERE source_module = 'open_data_harvester'"
            ).fetchall()[0]
            rep_aadt_cnt, rep_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM aadt_traffic_counts WHERE source_module = 'report_pdf_extractor'"
            ).fetchall()[0]
            rep_tbl_cnt = conn.execute("SELECT COUNT(*) FROM extracted_report_tables").fetchall()[0][0]
            ws_cnt, ws_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM weight_stations"
            ).fetchall()[0]
            rw_cnt, rw_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM roadwork_events_parsed"
            ).fetchall()[0]
            ev_cnt, ev_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM portal_incidents_events"
            ).fetchall()[0]
            cat_open_cnt = conn.execute(
                "SELECT COUNT(*) FROM raw_ingest_catalog WHERE source_module = 'open_data_harvester'"
            ).fetchall()[0][0]
            live_idx_cnt, live_idx_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM live_traffic_snapshots"
            ).fetchall()[0]
            cam_cnt, cam_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM live_cameras"
            ).fetchall()[0]
            daily_cnt, daily_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM daily_road_traffic_2569"
            ).fetchall()[0]
            ind_cnt, ind_ts = conn.execute(
                "SELECT COUNT(*), MAX(scraped_at) FROM corridor_monthly_indicators"
            ).fetchall()[0]

        def _iso(v: Any) -> str | None:
            return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)

        jobs_by_name = {j["job_name"]: j for j in base_status["jobs"]}
        source_defs = [
            {
                "id": "live_2569",
                "label": "Live & Monthly 2569 Feeds",
                "label_th": "ข้อมูลสด & รายวัน/รายเดือน 2569 (กทพ./ทล./ท่าเรือ/ด่าน)",
                "job_name": "live_2569_pulse",
                "tier": "lightweight",
                "endpoint_url": "https://traffic.longdo.com/api/json/traffic/index | https://datagov.mot.go.th/ | https://catalog.port.co.th/",
                "record_count": int(live_idx_cnt) + int(cam_cnt) + int(daily_cnt) + int(ind_cnt),
                "secondary_metric": f"{int(cam_cnt)} กล้อง · {int(daily_cnt)} วัน · {int(ind_cnt)} ตัวชี้วัด",
                "fallback_last_synced": _iso(live_idx_ts or cam_ts or daily_ts or ind_ts),
            },
            {
                "id": "open_data",
                "label": "Open Data API",
                "label_th": "opendata.doh.go.th & data.go.th",
                "job_name": "heavy_open_data",
                "tier": "heavy",
                "endpoint_url": "https://opendata.doh.go.th/api/3/action/package_search",
                "record_count": int(aadt_cnt),
                "secondary_metric": f"{int(cat_open_cnt)} ชุดข้อมูลในแค็ตตาล็อก",
                "fallback_last_synced": _iso(aadt_ts),
            },
            {
                "id": "gis_xhr",
                "label": "Traffic/GIS XHR Feed",
                "label_th": "แผนที่สถานีน้ำหนัก & GIS XHR (Playwright)",
                "job_name": "lightweight_weight_map",
                "tier": "lightweight",
                "endpoint_url": "https://www.highwayweigh.go.th/api/api/map-all/37",
                "record_count": int(ws_cnt),
                "secondary_metric": f"{int(ev_cnt)} portal events",
                "fallback_last_synced": _iso(ws_ts or ev_ts),
            },
            {
                "id": "roadwork",
                "label": "Roadwork & Detour Crawler",
                "label_th": "เหตุการณ์สด Longdo/iTIC และข่าวกรมทางหลวง",
                "job_name": "lightweight_incidents",
                "tier": "lightweight",
                "endpoint_url": "https://event.longdo.com/feed/json | https://bhs.doh.go.th/wp-json/wp/v2/posts",
                "record_count": int(rw_cnt),
                "secondary_metric": "พิกัดจริง + แยกสายทางภาษาไทย",
                "fallback_last_synced": _iso(rw_ts or ev_ts),
            },
            {
                "id": "weight_reports",
                "label": "Weight & AADT Report Extractor",
                "label_th": "รายงานExcel/PDF สำนักอำนวยความปลอดภัย",
                "job_name": "heavy_reports",
                "tier": "heavy",
                "endpoint_url": "https://bhs.doh.go.th/ | https://www.highwayweigh.go.th/",
                "record_count": int(rep_aadt_cnt) + int(rep_tbl_cnt),
                "secondary_metric": f"{int(rep_aadt_cnt)} AADT + {int(rep_tbl_cnt)} PDF rows",
                "fallback_last_synced": _iso(rep_ts),
            },
        ]

        sources_out: list[dict[str, Any]] = []
        for sdef in source_defs:
            j = jobs_by_name.get(sdef["job_name"]) or {}
            last_run = j.get("last_run")
            if last_run:
                st = last_run["status"]
                synced_at = last_run["finished_at"]
                http_code = last_run.get("http_status_code")
            elif sdef["fallback_last_synced"]:
                st = "Healthy"
                synced_at = sdef["fallback_last_synced"]
                http_code = 200
            else:
                st = "Idle"
                synced_at = None
                http_code = None
            sources_out.append(
                {
                    "id": sdef["id"],
                    "label": sdef["label"],
                    "label_th": sdef["label_th"],
                    "job_name": sdef["job_name"],
                    "tier": sdef["tier"],
                    "endpoint_url": sdef["endpoint_url"],
                    "status": st,
                    "record_count": sdef["record_count"],
                    "secondary_metric": sdef["secondary_metric"],
                    "last_synced_at": synced_at,
                    "http_status_code": http_code,
                    "schedule": j.get("schedule"),
                    "next_run_at": j.get("next_run_at"),
                    "last_error": last_run.get("error_message") if last_run else None,
                    "last_rows_added": last_run.get("rows_added") if last_run else 0,
                }
            )

        base_status["sources"] = sources_out
        return base_status

    @app.post("/api/scrapers/trigger", response_model=TriggerResponse)
    def trigger_scraper(payload: TriggerRequest, background_tasks: BackgroundTasks) -> TriggerResponse:
        target = payload.job_name.strip()
        valid_targets = set(JOB_SPECS.keys()) | {"all_lightweight", "all_heavy"}
        if target not in valid_targets:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown job_name '{target}'. Valid: {sorted(valid_targets)}",
            )

        def _execute() -> list[dict[str, Any]]:
            if target == "all_lightweight":
                return sched.run_tier("lightweight", trigger_type="manual", dry_run=payload.dry_run)
            if target == "all_heavy":
                return sched.run_tier("heavy", trigger_type="manual", dry_run=payload.dry_run)
            return [sched.run_job(target, trigger_type="manual", dry_run=payload.dry_run)]

        if payload.background:
            background_tasks.add_task(_execute)
            return TriggerResponse(accepted=True, mode="background", job_name=target, results=[])

        results = _execute()
        return TriggerResponse(accepted=True, mode="sync", job_name=target, results=results)

    @app.get("/api/pulse/corridors")
    def get_corridor_pulse(
        priority_only: bool = Query(default=False, description="Only return Routes 212, 2, 7, and 4."),
        route_id: str | None = Query(default=None, description="Filter by highway route ID (e.g. 212 or ทล.212)."),
        refresh: bool = Query(default=False, description="Recompute corridor scores before returning."),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> dict[str, Any]:
        if refresh:
            eng.compute_corridor_pulse(persist=True)
        corridors = eng.get_corridors(priority_only=priority_only, route_id=route_id)
        sliced = corridors[:limit]
        return {
            "total": len(corridors),
            "returned": len(sliced),
            "priority_corridors_order": ["212", "2", "7", "4"],
            "corridors": sliced,
        }

    @app.get("/api/anomalies")
    def get_anomalies(
        classification: str | None = Query(
            default=None,
            description="MAINTENANCE_DISRUPTION, WEATHER_DISRUPTION, or TRUE_ECONOMIC_SLOWDOWN",
        ),
        route_id: str | None = Query(default=None),
        scope: str | None = Query(default=None, description="corridor or segment"),
        min_drop_pct: float | None = Query(default=None, ge=0.0, le=100.0),
        include_roadwork_events: bool = Query(
            default=False,
            description="Also return parsed Thai roadwork/construction events.",
        ),
        refresh: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> dict[str, Any]:
        valid_cls = {"MAINTENANCE_DISRUPTION", "WEATHER_DISRUPTION", "TRUE_ECONOMIC_SLOWDOWN"}
        if classification and classification.upper() not in valid_cls:
            raise HTTPException(
                status_code=400,
                detail=f"classification must be one of {sorted(valid_cls)}",
            )
        if scope and scope.lower() not in {"corridor", "segment"}:
            raise HTTPException(status_code=400, detail="scope must be 'corridor' or 'segment'")
        if refresh:
            eng.compute_corridor_pulse(persist=True)

        anomalies = eng.get_anomalies(
            classification=classification,
            route_id=route_id,
            scope=scope,
            min_drop_pct=min_drop_pct,
        )
        counts_by_cls: dict[str, int] = {}
        for a in anomalies:
            c = a["classification"]
            counts_by_cls[c] = counts_by_cls.get(c, 0) + 1

        response: dict[str, Any] = {
            "total": len(anomalies),
            "returned": min(len(anomalies), limit),
            "counts_by_classification": counts_by_cls,
            "anomalies": anomalies[:limit],
        }
        if include_roadwork_events:
            response["roadwork_events"] = eng.get_roadwork_events(route_id=route_id, limit=limit)
        return response

    @app.get("/api/map/layers")
    def get_map_layers() -> dict[str, Any]:
        corridors_list = eng.get_corridors(priority_only=False)
        corridor_map = {c["route_id"]: c for c in corridors_list}

        corridor_lines: list[dict[str, Any]] = []
        for rid, geom in CORRIDOR_GEOMETRIES.items():
            metrics = corridor_map.get(rid) or {}
            corridor_lines.append(
                {
                    "route_id": rid,
                    "name": metrics.get("corridor_name_en") or geom["name"],
                    "name_th": metrics.get("corridor_name_th") or geom["name"],
                    "is_priority": bool(metrics.get("is_priority_corridor")),
                    "priority_rank": metrics.get("priority_rank"),
                    "hub": metrics.get("hub"),
                    "latest_year_be": metrics.get("latest_year_be"),
                    "aadt_latest_total": metrics.get("aadt_latest_total"),
                    "heavy_latest_total": metrics.get("heavy_latest_total"),
                    "heavy_share_latest_pct": metrics.get("heavy_share_latest_pct"),
                    "freight_momentum_pct": metrics.get("freight_momentum_pct"),
                    "momentum_score": metrics.get("momentum_score"),
                    "weight_station_count": metrics.get("weight_station_count") or 0,
                    "active_roadwork_count": metrics.get("active_roadwork_count") or 0,
                    "signal": metrics.get("signal") or "STABLE",
                    "coords": geom["coords"],
                }
            )

        with eng._lock, eng._connect() as conn:
            ws_df = conn.execute(
                "SELECT station_id, station_name, route_id, km_post, direction, province, "
                "highway_office, latitude, longitude, source_url, scraped_at "
                "FROM weight_stations WHERE latitude IS NOT NULL AND longitude IS NOT NULL"
            ).df()
            cams_df = conn.execute(
                "SELECT cam_id, title, organization, route_id, latitude, longitude, "
                "image_url, stream_url, link_url, is_doh, source_url, scraped_at "
                "FROM live_cameras WHERE latitude IS NOT NULL AND longitude IS NOT NULL "
                "AND is_doh = TRUE"
            ).df()
        stations = eng._df_to_clean_records(ws_df)
        cameras = eng._df_to_clean_records(cams_df)

        rw_events = eng.get_roadwork_events(limit=200)
        mapped_alerts: list[dict[str, Any]] = []
        for ev in rw_events:
            # Prefer real GPS coordinates from live feeds (e.g. event.longdo.com); fall back to corridor interpolation.
            ev_lat = ev.get("latitude")
            ev_lon = ev.get("longitude")
            km_mid = None
            if ev.get("km_start") is not None:
                km_hi = ev.get("km_end") if ev.get("km_end") is not None else ev["km_start"]
                km_mid = (float(ev["km_start"]) + float(km_hi)) / 2.0
            if ev_lat is not None and ev_lon is not None:
                lat_val, lon_val = float(ev_lat), float(ev_lon)
            else:
                pt = interpolate_point_on_corridor(ev.get("route_id"), km_mid)
                if pt is None:
                    continue
                lat_val, lon_val = pt[0], pt[1]
            mapped_alerts.append(
                {
                    **ev,
                    "lat": lat_val,
                    "lon": lon_val,
                    "km_mid": round(km_mid, 3) if km_mid is not None else None,
                }
            )

        return {
            "generated_at": utc_now_iso(),
            "corridors": corridor_lines,
            "gateways": STRATEGIC_GATEWAYS,
            "weight_stations": stations,
            "cameras": cameras,
            "roadwork_alerts": mapped_alerts,
            "roadwork_unmapped_count": len(rw_events) - len(mapped_alerts),
        }

    @app.get("/api/pulse/live2569")
    def get_live_2569() -> dict[str, Any]:
        """Expose fresh real-time Dec 2026 & BE 2569 daily/monthly indicators."""
        with eng._lock, eng._connect() as conn:
            idx_df = conn.execute(
                "SELECT source_name, index_value, observed_at, source_url, scraped_at "
                "FROM live_traffic_snapshots ORDER BY observed_at DESC LIMIT 1"
            ).df()
            cam_counts = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_doh THEN 1 ELSE 0 END), 0), MAX(scraped_at) "
                "FROM live_cameras"
            ).fetchall()[0]
            daily_latest_df = conn.execute(
                """
                SELECT * FROM (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY metric_group ORDER BY obs_date DESC) AS rn
                    FROM daily_road_traffic_2569
                    WHERE all_vehicles > 0
                ) WHERE rn = 1 ORDER BY obs_date DESC
                """
            ).df()
            exat_trend_df = conn.execute(
                "SELECT obs_date, all_vehicles, four_wheel_vehicles, heavy_other_vehicles "
                "FROM daily_road_traffic_2569 "
                "WHERE metric_group = 'exat_expressways' AND all_vehicles > 0 "
                "ORDER BY obs_date DESC LIMIT 14"
            ).df()
            ind_df = conn.execute(
                """
                SELECT * FROM (
                    SELECT *,
                           ROW_NUMBER() OVER (
                               PARTITION BY route_id, indicator_code
                               ORDER BY year_be DESC, COALESCE(month_num, 12) DESC
                           ) AS rn
                    FROM corridor_monthly_indicators
                ) WHERE rn = 1
                ORDER BY route_id, indicator_code
                """
            ).df()

        traffic_index = eng._df_to_clean_records(idx_df)[0] if not idx_df.empty else None
        daily_latest = []
        if not daily_latest_df.empty:
            daily_latest_df = daily_latest_df.drop(columns=["rn"])
            daily_latest_df["obs_date"] = daily_latest_df["obs_date"].astype(str)
            daily_latest = eng._df_to_clean_records(daily_latest_df)

        exat_trend = []
        if not exat_trend_df.empty:
            exat_trend_df = exat_trend_df.sort_values("obs_date")
            exat_trend_df["obs_date"] = exat_trend_df["obs_date"].astype(str)
            exat_trend = eng._df_to_clean_records(exat_trend_df)

        latest_ind_rows = (
            eng._df_to_clean_records(ind_df.drop(columns=["rn"])) if not ind_df.empty else []
        )
        by_route: dict[str, list[dict[str, Any]]] = {}
        for row in latest_ind_rows:
            by_route.setdefault(row["route_id"], []).append(row)

        cam_ts = cam_counts[2].isoformat() if hasattr(cam_counts[2], "isoformat") else (str(cam_counts[2]) if cam_counts[2] else None)
        return {
            "generated_at": utc_now_iso(),
            "traffic_index": traffic_index,
            "cameras_summary": {
                "total": int(cam_counts[0] or 0),
                "doh_count": int(cam_counts[1] or 0),
                "last_synced_at": cam_ts,
            },
            "daily_road_latest": daily_latest,
            "exat_14d_trend": exat_trend,
            "corridor_indicators": by_route,
            "corridors_missing_2569_open_data": ["4"],
        }

    @app.get("/api/pulse/economics")
    def get_economics() -> dict[str, Any]:
        """Return empirical economic analyses (divergence, backhaul, fleet mix, weigh-station check)."""
        return compute_economics_report(db_path=resolved_db)

    @app.get("/api/pulse/brief")
    def get_executive_brief(refresh: bool = Query(default=False)) -> dict[str, Any]:
        if refresh:
            eng.compute_corridor_pulse(persist=True)
        priority = eng.get_corridors(priority_only=True)
        all_corridors = eng.get_corridors(priority_only=False)
        anomalies = eng.get_anomalies()
        rw_events = eng.get_roadwork_events(limit=100)

        econ_drops = [a for a in anomalies if a["classification"] == "TRUE_ECONOMIC_SLOWDOWN"]
        maint_drops = [a for a in anomalies if a["classification"] == "MAINTENANCE_DISRUPTION"]
        weather_drops = [a for a in anomalies if a["classification"] == "WEATHER_DISRUPTION"]

        priority_scores = [c["momentum_score"] for c in priority if c["momentum_score"] is not None]
        avg_priority_score = round(sum(priority_scores) / len(priority_scores), 1) if priority_scores else 50.0

        if avg_priority_score >= 70:
            regime = "EXPANSIONARY"
            regime_th = "ขยายตัวต่อเนื่อง"
            headline = (
                "Border & EEC freight corridors show resilient heavy-truck expansion "
                "across priority gateways, with isolated segment-level soft spots requiring watch."
            )
            headline_th = (
                "ปริมาณรถบรรทุกหนักบนเส้นทางยุทธศาสตร์ชายแดนและระเบียงเศรษฐกิจ EEC "
                "ขยายตัวต่อเนื่องเมื่อเทียบฐานปีก่อนหน้า แต่ยังพบจุดชะลอตัวเฉพาะตอนที่ต้องติดตามใกล้ชิด"
            )
        elif avg_priority_score >= 45:
            regime = "MIXED / WATCH"
            regime_th = "ทรงตัว · เฝ้าระวัง"
            headline = (
                "Cross-border freight momentum is mixed; separate maintenance-induced "
                "diversions from true demand slowdowns on key southern and Mekong segments."
            )
            headline_th = (
                "ทิศทางการขนส่งสินค้าข้ามแดนเริ่มผสมผสาน ควรแยกผลกระทบจากการปิดเบี่ยงจราจรและซ่อมบำรุง "
                "ออกจากภาวะอุปสงค์ชะลอตัวจริงบนสายทางภาคใต้และลุ่มน้ำโขง"
            )
        else:
            regime = "CONTRACTION RISK"
            regime_th = "เสี่ยงชะลอตัว"
            headline = (
                "Broad heavy-truck contraction detected across strategic border corridors "
                "relative to historical baselines."
            )
            headline_th = (
                "ตรวจพบการหดตัวของปริมาณรถบรรทุกหนักในหลายเส้นทางชายแดนสำคัญเมื่อเทียบกับค่าฐานในอดีต"
            )

        hub_th_map = {
            "212": "มุกดาหาร",
            "2": "หนองคาย",
            "7": "แหลมฉบัง · EEC",
            "4": "สะเดา",
        }
        gateway_notes = []
        for c in priority:
            pct = c.get("freight_momentum_pct")
            pct_str = f"{pct:+.1f}%" if pct is not None else "n/a"
            share = c.get("heavy_share_latest_pct")
            share_str = f"{share:.1f}%" if share is not None else "n/a"
            hub_th = hub_th_map.get(c["route_id"], c.get("hub") or f"ทล.{c['route_id']}")
            rw_cnt = c.get("active_roadwork_count", 0)
            rw_note = f" · พบประกาศซ่อมทาง {rw_cnt} รายการ" if rw_cnt > 0 else ""
            gateway_notes.append(
                {
                    "route_id": c["route_id"],
                    "hub": c.get("hub"),
                    "hub_th": hub_th,
                    "name": c["corridor_name_en"],
                    "signal": c["signal"],
                    "momentum_pct": pct,
                    "heavy_share_pct": share,
                    "latest_year_be": c.get("latest_year_be"),
                    "weight_stations": c.get("weight_station_count", 0),
                    "active_roadworks": rw_cnt,
                    "note": (
                        f"{c.get('hub')} (Route {c['route_id']}, BE {c.get('latest_year_be')}): "
                        f"heavy freight {pct_str} vs baseline across {c.get('matched_sections_count')} "
                        f"matched section(s) (heavy share {share_str}, {c.get('weight_station_count', 0)} weigh station(s))."
                    ),
                    "note_th": (
                        f"{hub_th} (ทล.{c['route_id']}, ปี {c.get('latest_year_be')}): "
                        f"ปริมาณรถบรรทุกหนักเปลี่ยนแปลง {pct_str} จากฐานข้อมูล {c.get('matched_sections_count')} ตอนควบคุม "
                        f"สัดส่วนรถหนัก {share_str} · ด่านชั่ง {c.get('weight_station_count', 0)} แห่ง{rw_note}"
                    ),
                }
            )

        top_priority_anomalies = [a for a in anomalies if a.get("is_priority_corridor")][:5]
        top_national_anomalies = [
            a for a in econ_drops if a.get("scope") == "corridor" and (a.get("heavy_baseline_avg") or 0) >= 500
        ][:5]

        with eng._lock, eng._connect() as conn:
            total_aadt = conn.execute("SELECT COUNT(*) FROM aadt_traffic_counts").fetchall()[0][0]
            total_ws = conn.execute("SELECT COUNT(*) FROM weight_stations").fetchall()[0][0]

        return {
            "generated_at": utc_now_iso(),
            "regime": regime,
            "regime_th": regime_th,
            "avg_priority_momentum_score": avg_priority_score,
            "headline": headline,
            "headline_th": headline_th,
            "stats": {
                "corridors_tracked": len(all_corridors),
                "aadt_records": int(total_aadt),
                "weight_stations_tracked": int(total_ws),
                "active_roadwork_notices": len(rw_events),
                "anomalies_total": len(anomalies),
                "true_economic_slowdowns": len(econ_drops),
                "maintenance_disruptions": len(maint_drops),
                "weather_disruptions": len(weather_drops),
            },
            "gateway_notes": gateway_notes,
            "top_priority_anomalies": top_priority_anomalies,
            "top_corridor_slowdowns": top_national_anomalies,
            "recommended_actions": [
                (
                    "Investigate Route 4 (Sadao) control sections showing sharp heavy-truck drops "
                    "without logged DOH maintenance notices to validate Malaysia cross-border slowdown signals."
                ),
                (
                    "Prioritize harvesting BE 2568 regional AADT updates for Route 212 (Mukdahan) — "
                    "currently anchored on BE 2565 open data — to keep Mekong bridge tracking current."
                ),
                (
                    "Run Roadwork & Detour Crawler on schedule (every 3h) so newly posted lane diversions "
                    "automatically mask construction-driven volume dips."
                ),
            ],
            "recommended_actions_th": [
                (
                    "ตรวจสอบตอนควบคุมบน ทล.4 (สะเดา) ที่ปริมาณรถบรรทุกหนักลดลงแรงโดยไม่มีประกาศซ่อมทาง "
                    "เพื่อยืนยันสัญญาณชะลอตัวของการค้าชายแดนไทย–มาเลเซีย"
                ),
                (
                    "ติดตามชุดข้อมูลปริมาณจราจรปี 2568 สำหรับ ทล.212 (มุกดาหาร) เพิ่มเติม "
                    "เนื่องจากปัจจุบันยังอ้างอิงฐานข้อมูลปี 2565 เป็นหลัก"
                ),
                (
                    "เปิดรอบดึงประกาศปิดเบี่ยงและงานซ่อมทางทุก 3 ชั่วโมง เพื่อให้ระบบแยกยอดรถที่ลดจากงานก่อสร้าง "
                    "ออกจากภาวะเศรษฐกิจชะลอตัวได้อัตโนมัติ"
                ),
            ],
        }

    return app


app = create_app()
