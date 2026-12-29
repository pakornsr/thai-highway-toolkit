"""Incremental Scrape Scheduler powered by APScheduler.

Schedules lightweight scrapers (traffic incidents, roadwork announcements, live
speed/flow & weight-map feeds) every 1-6 hours and heavy scrapers (annual/monthly
AADT & weight reports from data.go.th and DOH bureaus) weekly. Every run is
audited in DuckDB's `scrape_logs` table with status (`Success`, `Failed`, or
`Changed`), `rows_added`, and `http_status_code`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.analytics import EconomicPulseAnalytics
from backend.config import (
    BHS_NEWS_WP_API_URL,
    DEFAULT_DB_PATH,
    DEFAULT_HEAVY_CRON_DAY_OF_WEEK,
    DEFAULT_HEAVY_CRON_HOUR,
    DEFAULT_HEAVY_CRON_MINUTE,
    DEFAULT_LIGHTWEIGHT_INTERVAL_HOURS,
    DEFAULT_TIMEZONE,
    LONGDO_EVENTS_FEED_URL,
    ScraperConfig,
)
from backend.etl_pipeline import EconomicPulseETL, SCHEMA_DDL, VIEWS_DDL, get_db_lock
from backend.scrapers.doh_portal_scraper import DOHPortalScraper
from backend.scrapers.http_client import PoliteHTTPClient, RawCache, utc_now_iso
from backend.scrapers.live_2569_feeds import collect_and_load_live_2569
from backend.scrapers.open_data_harvester import OpenDataHarvester
from backend.scrapers.report_pdf_extractor import ReportPDFExtractor

logger = logging.getLogger(__name__)


@dataclass
class JobResult:
    rows_added: int = 0
    http_status_code: int | None = 200
    payload_sha256: str | None = None
    source_url: str = ""
    details: dict[str, Any] | None = None


@dataclass(frozen=True)
class JobSpec:
    name: str
    tier: str  # "lightweight" | "heavy" | "analytics"
    description: str
    schedule_summary: str


JOB_SPECS: dict[str, JobSpec] = {
    "lightweight_incidents": JobSpec(
        name="lightweight_incidents",
        tier="lightweight",
        description="DOH traffic/CCTV incidents & roadwork/detour announcements + Thai NLP parsing",
        schedule_summary="every {hours}h",
    ),
    "lightweight_weight_map": JobSpec(
        name="lightweight_weight_map",
        tier="lightweight",
        description="DOH Office of Highway Weight Control live stations map API",
        schedule_summary="every {hours}h",
    ),
    "live_2569_pulse": JobSpec(
        name="live_2569_pulse",
        tier="lightweight",
        description="Real-time traffic index, 188 DOH CCTV cameras, MOT daily 2569, & monthly 2569 gateway trade/port stats",
        schedule_summary="every {hours}h",
    ),
    "heavy_open_data": JobSpec(
        name="heavy_open_data",
        tier="heavy",
        description="data.go.th CKAN API DOH datasets (AADT, network, weight) + ArcGIS portal",
        schedule_summary="weekly ({day} {hour:02d}:{minute:02d} {tz})",
    ),
    "heavy_reports": JobSpec(
        name="heavy_reports",
        tier="heavy",
        description="BHS & HighwayWeigh annual/monthly Excel and PDF report crawl + extraction",
        schedule_summary="weekly ({day} {hour:02d}:{minute:02d} {tz})",
    ),
    "analytics_refresh": JobSpec(
        name="analytics_refresh",
        tier="analytics",
        description="Recompute Corridor Freight Momentum scores and roadwork-tagged anomalies",
        schedule_summary="on-demand / post-scrape",
    ),
}


def _digest_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ScrapeScheduler:
    """Manages APScheduler incremental scrape jobs and DuckDB `scrape_logs` auditing."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        lightweight_interval_hours: int = DEFAULT_LIGHTWEIGHT_INTERVAL_HOURS,
        heavy_day_of_week: str = DEFAULT_HEAVY_CRON_DAY_OF_WEEK,
        heavy_hour: int = DEFAULT_HEAVY_CRON_HOUR,
        heavy_minute: int = DEFAULT_HEAVY_CRON_MINUTE,
        timezone: str = DEFAULT_TIMEZONE,
        config: ScraperConfig | None = None,
        job_handlers: dict[str, Callable[[bool], JobResult]] | None = None,
    ) -> None:
        if not (1 <= int(lightweight_interval_hours) <= 6):
            raise ValueError(
                f"lightweight_interval_hours must be between 1 and 6 (got {lightweight_interval_hours})"
            )
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = get_db_lock(self.db_path)
        self.config = config or ScraperConfig(db_path=self.db_path)
        self.lightweight_interval_hours = int(lightweight_interval_hours)
        self.heavy_day_of_week = heavy_day_of_week
        self.heavy_hour = int(heavy_hour)
        self.heavy_minute = int(heavy_minute)
        self.timezone = timezone

        self._ensure_schema()
        self.analytics = EconomicPulseAnalytics(db_path=self.db_path)
        self.etl = EconomicPulseETL(db_path=self.db_path)

        default_handlers: dict[str, Callable[[bool], JobResult]] = {
            "lightweight_incidents": self._run_lightweight_incidents,
            "lightweight_weight_map": self._run_lightweight_weight_map,
            "live_2569_pulse": self._run_live_2569_pulse,
            "heavy_open_data": self._run_heavy_open_data,
            "heavy_reports": self._run_heavy_reports,
            "analytics_refresh": self._run_analytics_refresh,
        }
        if job_handlers:
            default_handlers.update(job_handlers)
        self._handlers = default_handlers

        self._scheduler = BackgroundScheduler(
            timezone=self.timezone,
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 300,
            },
        )
        self._register_jobs()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(SCHEMA_DDL)
            conn.execute(VIEWS_DDL)

    def _register_jobs(self) -> None:
        lw_trigger = IntervalTrigger(hours=self.lightweight_interval_hours, timezone=self.timezone)
        heavy_trigger = CronTrigger(
            day_of_week=self.heavy_day_of_week,
            hour=self.heavy_hour,
            minute=self.heavy_minute,
            timezone=self.timezone,
        )

        self._scheduler.add_job(
            func=self.run_job,
            trigger=lw_trigger,
            kwargs={"job_name": "lightweight_incidents", "trigger_type": "scheduled"},
            id="lightweight_incidents",
            name=JOB_SPECS["lightweight_incidents"].description,
            replace_existing=True,
        )
        self._scheduler.add_job(
            func=self.run_job,
            trigger=lw_trigger,
            kwargs={"job_name": "lightweight_weight_map", "trigger_type": "scheduled"},
            id="lightweight_weight_map",
            name=JOB_SPECS["lightweight_weight_map"].description,
            replace_existing=True,
        )
        self._scheduler.add_job(
            func=self.run_job,
            trigger=lw_trigger,
            kwargs={"job_name": "live_2569_pulse", "trigger_type": "scheduled"},
            id="live_2569_pulse",
            name=JOB_SPECS["live_2569_pulse"].description,
            replace_existing=True,
        )
        self._scheduler.add_job(
            func=self.run_job,
            trigger=heavy_trigger,
            kwargs={"job_name": "heavy_open_data", "trigger_type": "scheduled"},
            id="heavy_open_data",
            name=JOB_SPECS["heavy_open_data"].description,
            replace_existing=True,
        )
        self._scheduler.add_job(
            func=self.run_job,
            trigger=heavy_trigger,
            kwargs={"job_name": "heavy_reports", "trigger_type": "scheduled"},
            id="heavy_reports",
            name=JOB_SPECS["heavy_reports"].description,
            replace_existing=True,
        )

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.start()
            logger.info(
                "APScheduler started (lightweight=every %dh, heavy=weekly %s %02d:%02d %s)",
                self.lightweight_interval_hours,
                self.heavy_day_of_week,
                self.heavy_hour,
                self.heavy_minute,
                self.timezone,
            )

    def shutdown(self, wait: bool = False) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=wait)
            logger.info("APScheduler stopped")

    @property
    def is_running(self) -> bool:
        return bool(self._scheduler.running)

    def _last_payload_hash(self, job_name: str) -> str | None:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_sha256 FROM scrape_logs "
                "WHERE job_name = ? AND status IN ('Success', 'Changed') "
                "ORDER BY finished_at DESC LIMIT 1",
                [job_name],
            ).fetchall()
        return rows[0][0] if rows else None

    def _insert_scrape_log(
        self,
        log_id: str,
        job_name: str,
        job_tier: str,
        trigger_type: str,
        status: str,
        rows_added: int,
        http_status_code: int | None,
        payload_sha256: str | None,
        started_at: str,
        finished_at: str,
        duration_ms: float,
        source_url: str,
        error_message: str | None,
        details: dict[str, Any] | None,
    ) -> dict[str, Any]:
        entry = {
            "log_id": log_id,
            "job_name": job_name,
            "job_tier": job_tier,
            "trigger_type": trigger_type,
            "status": status,
            "rows_added": int(rows_added),
            "http_status_code": http_status_code,
            "payload_sha256": payload_sha256,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_ms": round(duration_ms, 2),
            "source_url": source_url,
            "error_message": error_message,
            "details_json": json.dumps(details or {}, ensure_ascii=False, default=str),
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO scrape_logs "
                "(log_id, job_name, job_tier, trigger_type, status, rows_added, http_status_code, "
                "payload_sha256, started_at, finished_at, duration_ms, source_url, error_message, details_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    entry["log_id"],
                    entry["job_name"],
                    entry["job_tier"],
                    entry["trigger_type"],
                    entry["status"],
                    entry["rows_added"],
                    entry["http_status_code"],
                    entry["payload_sha256"],
                    pd.to_datetime(started_at, utc=True).to_pydatetime(),
                    pd.to_datetime(finished_at, utc=True).to_pydatetime(),
                    entry["duration_ms"],
                    entry["source_url"],
                    entry["error_message"],
                    entry["details_json"],
                ],
            ).fetchall()
        entry["details"] = details or {}
        entry.pop("details_json", None)
        return entry

    def run_job(
        self,
        job_name: str,
        trigger_type: str = "manual",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Execute one registered scrape/analytics job and persist a `scrape_logs` row."""
        if job_name not in JOB_SPECS:
            raise ValueError(f"Unknown job_name: {job_name!r}. Valid: {sorted(JOB_SPECS)}")
        spec = JOB_SPECS[job_name]
        handler = self._handlers[job_name]

        log_id = uuid.uuid4().hex[:12]
        started_at = utc_now_iso()
        t0 = time.monotonic()
        prev_hash = self._last_payload_hash(job_name)

        try:
            res = handler(dry_run)
            duration_ms = (time.monotonic() - t0) * 1000.0
            finished_at = utc_now_iso()

            changed = False
            if res.rows_added > 0:
                changed = True
            elif res.payload_sha256 and prev_hash is not None and res.payload_sha256 != prev_hash:
                changed = True

            if res.http_status_code is not None and res.http_status_code >= 400:
                status = "Failed"
                err_msg = f"HTTP {res.http_status_code}"
            else:
                status = "Changed" if changed else "Success"
                err_msg = None

            return self._insert_scrape_log(
                log_id=log_id,
                job_name=job_name,
                job_tier=spec.tier,
                trigger_type=trigger_type,
                status=status,
                rows_added=res.rows_added,
                http_status_code=res.http_status_code,
                payload_sha256=res.payload_sha256,
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=duration_ms,
                source_url=res.source_url,
                error_message=err_msg,
                details={**(res.details or {}), "dry_run": dry_run},
            )
        except Exception as exc:
            duration_ms = (time.monotonic() - t0) * 1000.0
            finished_at = utc_now_iso()
            logger.exception("Scheduled/manual job [%s] failed: %s", job_name, exc)
            return self._insert_scrape_log(
                log_id=log_id,
                job_name=job_name,
                job_tier=spec.tier,
                trigger_type=trigger_type,
                status="Failed",
                rows_added=0,
                http_status_code=getattr(exc, "status_code", None),
                payload_sha256=None,
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=duration_ms,
                source_url="",
                error_message=f"{type(exc).__name__}: {exc}",
                details={"dry_run": dry_run},
            )

    def run_tier(self, tier: str, trigger_type: str = "manual", dry_run: bool = False) -> list[dict[str, Any]]:
        results = []
        for name, spec in JOB_SPECS.items():
            if spec.tier == tier:
                results.append(self.run_job(name, trigger_type=trigger_type, dry_run=dry_run))
        return results

    # --- Default live job implementations ---

    def _run_lightweight_incidents(self, dry_run: bool) -> JobResult:
        """Fetch real-time Longdo/iTIC road events (with GPS) + BHS DOH WP news API."""
        cache = RawCache(self.config.cache_dir, ttl_seconds=600)  # 10m TTL for live events
        http = PoliteHTTPClient(cache=cache, use_cache=self.config.use_cache)
        rows_added = 0
        http_code = 200
        longdo_events: list[dict[str, Any]] = []
        bhs_posts: list[dict[str, Any]] = []
        urls_hit: list[str] = []

        # 1. Real-time Thailand traffic/roadwork/closure JSON feed (with exact GPS coords!)
        try:
            payload, resp = http.get_json(
                LONGDO_EVENTS_FEED_URL,
                namespace="live_events_longdo",
                use_cache=False if not dry_run else True,
            )
            http_code = resp.status_code
            urls_hit.append(LONGDO_EVENTS_FEED_URL)
            if isinstance(payload, list):
                longdo_events = payload
                if not dry_run:
                    for ev in longdo_events:
                        ev["url"] = ev.get("url") or f"https://event.longdo.com/event/{ev.get('eid', '')}"
                    rw_res = self.analytics.ingest_roadwork_json(
                        longdo_events, source_url=LONGDO_EVENTS_FEED_URL
                    )
                    rows_added += rw_res["rows_added"]
        except Exception as exc:
            logger.warning("Longdo live event feed failed: %s", exc)

        # 2. Official DOH Bureau of Highway Safety WordPress REST API (updated daily)
        try:
            posts_payload, p_resp = http.get_json(
                BHS_NEWS_WP_API_URL,
                namespace="bhs_wp_news",
                use_cache=False if not dry_run else True,
            )
            urls_hit.append(BHS_NEWS_WP_API_URL)
            if isinstance(posts_payload, list):
                bhs_posts = posts_payload
                if not dry_run:
                    normalized_posts = [
                        {
                            "title": (p.get("title") or {}).get("rendered", ""),
                            "description": (p.get("excerpt") or {}).get("rendered", ""),
                            "url": p.get("link") or BHS_NEWS_WP_API_URL,
                        }
                        for p in bhs_posts
                        if isinstance(p, dict)
                    ]
                    from bs4 import BeautifulSoup
                    for np in normalized_posts:
                        np["title"] = BeautifulSoup(np["title"], "lxml").get_text(" ").strip()
                        np["description"] = BeautifulSoup(np["description"], "lxml").get_text(" ").strip()
                    p_res = self.analytics.ingest_roadwork_json(
                        normalized_posts, source_url=BHS_NEWS_WP_API_URL
                    )
                    rows_added += p_res["rows_added"]
        except Exception as exc:
            logger.warning("BHS WP news feed failed: %s", exc)

        if not dry_run and rows_added:
            self.analytics.compute_corridor_pulse(persist=True)

        return JobResult(
            rows_added=rows_added,
            http_status_code=http_code,
            payload_sha256=_digest_obj(
                {
                    "longdo_eids": [e.get("eid") for e in longdo_events],
                    "bhs_ids": [p.get("id") for p in bhs_posts],
                }
            ),
            source_url=" | ".join(urls_hit) or LONGDO_EVENTS_FEED_URL,
            details={
                "longdo_live_events": len(longdo_events),
                "bhs_news_posts": len(bhs_posts),
                "roadwork_added": rows_added,
            },
        )

    def _run_lightweight_weight_map(self, dry_run: bool) -> JobResult:
        scraper = DOHPortalScraper(config=self.config)
        manifest = scraper.scrape(dry_run=dry_run, target_names=["weight_stations_map"])
        rows_added = 0
        http_code = 200
        if not dry_run:
            with self._lock:
                etl_stats = self.etl.load_portal_manifest(manifest)
            rows_added = etl_stats["weight_stations_inserted"] + etl_stats["portal_events_inserted"]
            codes = [r.get("http_status") for r in manifest.get("target_results", []) if r.get("http_status")]
            if codes:
                http_code = max(codes)
        return JobResult(
            rows_added=rows_added,
            http_status_code=http_code,
            payload_sha256=_digest_obj(
                [c.get("sha256") for c in manifest.get("captures", [])]
            ),
            source_url="https://www.highwayweigh.go.th/stations/weight_stations_map/map",
            details={"captures": len(manifest.get("captures", []))},
        )

    def _run_live_2569_pulse(self, dry_run: bool) -> JobResult:
        stats = collect_and_load_live_2569(
            db_path=self.db_path,
            config=self.config,
            use_cache_monthly=not dry_run,
            dry_run=dry_run,
        )
        return JobResult(
            rows_added=int(stats.get("rows_added", 0)),
            http_status_code=int(stats.get("http_status_code", 200)),
            payload_sha256=_digest_obj(
                {
                    "idx": stats.get("traffic_index"),
                    "cams": stats.get("cameras_fetched"),
                    "daily": stats.get("daily_road_rows"),
                    "ind": stats.get("indicator_rows"),
                }
            ),
            source_url="https://datagov.mot.go.th/ | https://catalog.port.co.th/ | https://nongkhai.gdcatalog.go.th/ | https://traffic.longdo.com/",
            details=stats,
        )

    def _run_heavy_open_data(self, dry_run: bool) -> JobResult:
        cache = RawCache(self.config.cache_dir, ttl_seconds=self.config.cache_ttl_seconds)
        http = PoliteHTTPClient(cache=cache, use_cache=self.config.use_cache)
        harvester = OpenDataHarvester(config=self.config, http_client=http)
        manifest = harvester.harvest(dry_run=dry_run, max_downloads=10)
        rows_added = 0
        if not dry_run:
            with self._lock:
                etl_stats = self.etl.load_open_data_manifest(manifest)
            rows_added = (
                etl_stats["aadt_inserted"]
                + etl_stats["weight_stations_inserted"]
                + etl_stats["network_inserted"]
                + etl_stats["report_rows_inserted"]
            )
            if rows_added:
                self.analytics.compute_corridor_pulse(persist=True)
        return JobResult(
            rows_added=rows_added,
            http_status_code=200,
            payload_sha256=_digest_obj(
                [r.get("sha256") or r.get("url") for r in manifest.get("resources", [])]
            ),
            source_url="https://data.go.th/api/3/action/package_search",
            details={
                "catalog_counts": manifest.get("catalog_package_counts", {}),
                "downloaded_count": manifest.get("downloaded_count", 0),
            },
        )

    def _run_heavy_reports(self, dry_run: bool) -> JobResult:
        cache = RawCache(self.config.cache_dir, ttl_seconds=self.config.cache_ttl_seconds)
        http = PoliteHTTPClient(cache=cache, use_cache=self.config.use_cache)
        extractor = ReportPDFExtractor(config=self.config, http_client=http)
        manifest = extractor.crawl_and_extract(dry_run=dry_run, max_files=4)
        rows_added = 0
        if not dry_run:
            with self._lock:
                etl_stats = self.etl.load_reports_manifest(manifest)
            rows_added = etl_stats["aadt_inserted"] + etl_stats["report_rows_inserted"]
            if rows_added:
                self.analytics.compute_corridor_pulse(persist=True)
        return JobResult(
            rows_added=rows_added,
            http_status_code=200,
            payload_sha256=_digest_obj(
                [l.get("sha256") or l.get("file_url") for l in manifest.get("links", [])]
            ),
            source_url="https://bhs.doh.go.th/ | https://www.highwayweigh.go.th/",
            details={
                "discovered_count": manifest.get("discovered_count", 0),
                "processed_count": manifest.get("processed_count", manifest.get("selected_count", 0)),
            },
        )

    def _run_analytics_refresh(self, dry_run: bool) -> JobResult:
        summary = self.analytics.compute_corridor_pulse(persist=not dry_run)
        return JobResult(
            rows_added=summary["anomaly_count"] if not dry_run else 0,
            http_status_code=200,
            payload_sha256=_digest_obj(
                [
                    (c["route_id"], c["momentum_score"], c["signal"])
                    for c in summary["corridors"]
                ]
            ),
            source_url="duckdb://economic_pulse",
            details={
                "corridor_count": summary["corridor_count"],
                "anomaly_count": summary["anomaly_count"],
                "roadwork_events_count": summary["roadwork_events_count"],
            },
        )

    # --- Status & Log Queries ---

    def get_status(
        self,
        job_name: str | None = None,
        status_filter: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        jobs_info: list[dict[str, Any]] = []
        scheduled_map = {j.id: j for j in self._scheduler.get_jobs()}

        with self._lock, self._connect() as conn:
            latest_df = conn.execute(
                """
                SELECT * FROM (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY job_name ORDER BY finished_at DESC) AS rn
                    FROM scrape_logs
                ) WHERE rn = 1
                """
            ).df()
            latest_by_job = {
                r["job_name"]: self._clean_log_row(r)
                for r in latest_df.to_dict(orient="records")
            } if not latest_df.empty else {}

            summary_counts = conn.execute(
                "SELECT status, COUNT(*) FROM scrape_logs GROUP BY status"
            ).fetchall()
            clauses: list[str] = []
            params: list[Any] = []
            if job_name:
                clauses.append("job_name = ?")
                params.append(job_name)
            if status_filter:
                clauses.append("status = ?")
                params.append(status_filter)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(int(limit))
            logs_df = conn.execute(
                f"SELECT * FROM scrape_logs {where} ORDER BY finished_at DESC LIMIT ?",
                params,
            ).df()

        for name, spec in JOB_SPECS.items():
            if job_name and name != job_name:
                continue
            ap_job = scheduled_map.get(name)
            nrt = getattr(ap_job, "next_run_time", None) if ap_job is not None else None
            next_run = nrt.isoformat() if nrt is not None else None
            sched_str = spec.schedule_summary.format(
                hours=self.lightweight_interval_hours,
                day=self.heavy_day_of_week,
                hour=self.heavy_hour,
                minute=self.heavy_minute,
                tz=self.timezone,
            )
            jobs_info.append(
                {
                    "job_name": name,
                    "tier": spec.tier,
                    "description": spec.description,
                    "schedule": sched_str,
                    "next_run_at": next_run,
                    "last_run": latest_by_job.get(name),
                }
            )

        logs = [self._clean_log_row(r) for r in logs_df.to_dict(orient="records")] if not logs_df.empty else []
        return {
            "scheduler_running": self.is_running,
            "timezone": self.timezone,
            "lightweight_interval_hours": self.lightweight_interval_hours,
            "heavy_schedule": f"weekly ({self.heavy_day_of_week} {self.heavy_hour:02d}:{self.heavy_minute:02d} {self.timezone})",
            "status_counts": {k: int(v) for k, v in summary_counts},
            "jobs": jobs_info,
            "recent_logs": logs,
        }

    @staticmethod
    def _clean_log_row(row: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in row.items():
            if k == "rn":
                continue
            if v is None or (isinstance(v, float) and pd.isna(v)):
                out[k] = None
            elif hasattr(v, "isoformat"):
                out[k] = v.isoformat()
            elif k == "details_json" and isinstance(v, str):
                try:
                    out["details"] = json.loads(v)
                except json.JSONDecodeError:
                    out["details"] = {}
            else:
                out[k] = v
        return out
