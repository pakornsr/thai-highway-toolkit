"""CLI orchestrator for the Economic Pulse & Supply Chain Shadow Tracker scrapers.

Examples:
    python3 backend/run_scrapers.py --dry-run
    python3 backend/run_scrapers.py --live-test
    python3 backend/run_scrapers.py --modules open_data,portal,etl --portal-url https://dohgis.doh.go.th/dohtotravel/
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

# Allow running directly as `python3 backend/run_scrapers.py` as well as `-m backend.run_scrapers`.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import (
    CKAN_CATALOGS,
    DEFAULT_DB_PATH,
    PORTAL_TARGETS,
    REPORT_SOURCES,
    ScraperConfig,
)
from backend.etl_pipeline import (
    EconomicPulseETL,
    normalize_control_section,
    normalize_route_id,
    parse_km_post,
)
from backend.scrapers.doh_portal_scraper import DOHPortalScraper
from backend.scrapers.http_client import PoliteHTTPClient, RawCache
from backend.scrapers.open_data_harvester import OpenDataHarvester
from backend.scrapers.report_pdf_extractor import ReportPDFExtractor

logger = logging.getLogger("run_scrapers")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Automated DOH & Thai Open Data scraping pipeline for Economic Pulse."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show execution plan, configured endpoints, and LRS normalization checks without downloading or writing DB.",
    )
    parser.add_argument(
        "--live-test",
        action="store_true",
        help="Run a polite, capped live end-to-end verification against data.go.th, a sample DOH portal, BHS reports, and DuckDB.",
    )
    parser.add_argument(
        "--modules",
        default="all",
        help="Comma-separated modules to run: open_data,portal,reports,etl (default: all).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Path to DuckDB database file (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--cache-ttl-hours",
        type=float,
        default=24.0,
        help="Raw response cache TTL in hours (default: 24).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass disk raw response cache and force fresh fetches.",
    )
    parser.add_argument(
        "--portal-url",
        action="append",
        dest="portal_urls",
        default=None,
        help="Override/specify target URL(s) for Playwright XHR interception (repeatable).",
    )
    parser.add_argument(
        "--portal-target",
        action="append",
        dest="portal_targets",
        default=None,
        help="Named portal target(s) from config.PORTAL_TARGETS (repeatable).",
    )
    parser.add_argument(
        "--max-open-data",
        type=int,
        default=None,
        help="Maximum CKAN resource files to download (default: 2 in --live-test, 8 otherwise).",
    )
    parser.add_argument(
        "--max-reports",
        type=int,
        default=None,
        help="Maximum DOH bureau report files to download & parse (default: 2 in --live-test, 5 otherwise).",
    )
    parser.add_argument(
        "--skip-pdf",
        action="store_true",
        help="Skip PDF downloads during report crawling (Excel/CSV only).",
    )
    parser.add_argument(
        "--max-pdf-pages",
        type=int,
        default=6,
        help="Maximum pages to scan per PDF with pdfplumber (default: 6).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(argv)


def _selected_modules(modules_arg: str) -> set[str]:
    raw = {m.strip().lower() for m in modules_arg.split(",") if m.strip()}
    if "all" in raw:
        return {"open_data", "portal", "reports", "etl"}
    valid = {"open_data", "portal", "reports", "etl"}
    unknown = raw - valid
    if unknown:
        raise ValueError(f"Unknown module(s): {sorted(unknown)}. Valid: {sorted(valid)}")
    return raw


def _run_offline_dry_run_report(cfg: ScraperConfig, modules: set[str], args: argparse.Namespace) -> dict[str, Any]:
    lrs_samples = [
        "ทล.212",
        "ทางหลวงหมายเลข 212",
        "0212",
        "ทล.๒๑๒",
        "ทางหลวงพิเศษหมายเลข 7",
        "M09",
    ]
    normalization_preview = [
        {"raw": s, "route_id": normalize_route_id(s)} for s in lrs_samples
    ]
    return {
        "mode": "dry_run",
        "modules": sorted(modules),
        "paths": {
            "cache_dir": str(cfg.cache_dir),
            "open_data_dir": str(cfg.open_data_dir),
            "portal_captures_dir": str(cfg.portal_captures_dir),
            "reports_dir": str(cfg.reports_dir),
            "db_path": str(cfg.db_path),
        },
        "ckan_catalogs": CKAN_CATALOGS,
        "portal_targets": (
            args.portal_urls
            if args.portal_urls
            else [
                t["url"]
                for t in PORTAL_TARGETS
                if not args.portal_targets or t["name"] in args.portal_targets
            ]
        ),
        "report_sources": [s["url"] for s in REPORT_SOURCES],
        "lrs_normalization_check": normalization_preview,
        "km_post_sample": {"กม.248+145": parse_km_post("กม.248+145")},
        "control_section_sample": {"100": normalize_control_section("100")},
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    modules = _selected_modules(args.modules)
    cfg = ScraperConfig(
        db_path=args.db_path,
        cache_ttl_seconds=int(args.cache_ttl_hours * 3600),
        use_cache=not args.no_cache,
    )

    if args.dry_run and not args.live_test:
        plan = _run_offline_dry_run_report(cfg, modules, args)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    cfg.ensure_dirs()
    cache = RawCache(cfg.cache_dir, ttl_seconds=cfg.cache_ttl_seconds)
    http = PoliteHTTPClient(
        cache=cache,
        use_cache=cfg.use_cache,
        min_interval_sec=cfg.min_request_interval_sec,
        max_jitter_sec=cfg.max_jitter_sec,
        timeout_sec=cfg.request_timeout_sec,
        max_retries=cfg.max_retries,
        backoff_base_sec=cfg.backoff_base_sec,
        max_download_bytes=cfg.max_download_bytes,
        respect_robots_txt=cfg.respect_robots_txt,
    )

    max_open_data = args.max_open_data if args.max_open_data is not None else (2 if args.live_test else 8)
    max_reports = args.max_reports if args.max_reports is not None else (2 if args.live_test else 5)
    mode = "live_test_dry_run" if (args.live_test and args.dry_run) else ("live_test" if args.live_test else "live")

    summary: dict[str, Any] = {"mode": mode, "modules": sorted(modules)}
    od_manifest = None
    portal_manifest = None
    reports_manifest = None

    if "open_data" in modules:
        logger.info("=== [1/4] Open Data & CKAN Harvester ===")
        harvester = OpenDataHarvester(config=cfg, http_client=http)
        od_manifest = harvester.harvest(
            dry_run=args.dry_run,
            max_downloads=max_open_data,
            include_mot_catalog=True,
            include_arcgis=True,
            download_stale_attempts=6 if args.live_test else 12,
        )
        summary["open_data"] = {
            "catalog_package_counts": od_manifest["catalog_package_counts"],
            "candidate_count": od_manifest["candidate_count"],
            "downloaded_count": od_manifest["downloaded_count"],
            "arcgis_items": len(od_manifest["arcgis_items"]),
            "sample_datasets": [
                {"title": d["title"], "category": d["category"], "catalog": d["catalog"]}
                for d in od_manifest["datasets"][:6]
            ],
            "downloaded_files": [
                {
                    "category": r["category"],
                    "format": r["format"],
                    "year_be": r["year_be"],
                    "bytes": r["bytes_downloaded"],
                    "url": r["url"],
                    "local_path": r["local_path"],
                }
                for r in od_manifest["resources"]
                if r["status"] == "downloaded"
            ],
            "stale_links": sum(1 for r in od_manifest["resources"] if r["status"] == "stale_link"),
        }

    if "portal" in modules:
        logger.info("=== [2/4] Dynamic Portal & XHR Scraper (Playwright) ===")
        target_names = args.portal_targets
        if not target_names and not args.portal_urls and args.live_test:
            # Polite live-test defaults covering GIS SPA + weight station map.
            target_names = ["doh_to_travel", "weight_stations_map"]
        scraper = DOHPortalScraper(config=cfg, cache=cache)
        portal_manifest = scraper.scrape(
            dry_run=args.dry_run,
            target_names=target_names,
            custom_urls=args.portal_urls,
        )
        summary["portal"] = {
            "targets": [t["url"] for t in portal_manifest["targets"]],
            "target_results": portal_manifest["target_results"],
            "total_xhr_captures": len(portal_manifest["captures"]),
            "total_announcements": len(portal_manifest["announcements"]),
            "sample_xhr_urls": [c["response_url"] for c in portal_manifest["captures"][:6]],
        }

    if "reports" in modules:
        logger.info("=== [3/4] Document & Report Link Crawler ===")
        extractor = ReportPDFExtractor(config=cfg, http_client=http)
        reports_manifest = extractor.crawl_and_extract(
            dry_run=args.dry_run,
            max_files=max_reports,
            latest_per_series=1,
            include_pdf=not args.skip_pdf,
            max_pdf_pages=args.max_pdf_pages,
        )
        summary["reports"] = {
            "discovered_count": reports_manifest["discovered_count"],
            "processed_count": reports_manifest.get("processed_count", reports_manifest.get("selected_count", 0)),
            "total_tables_extracted": len(reports_manifest["extracted_tables"]),
            "total_rows_extracted": sum(t["row_count"] for t in reports_manifest["extracted_tables"]),
            "processed_files": [
                {
                    "source": r["source_name"],
                    "ext": r["file_ext"],
                    "year_be": r["year_be"],
                    "status": r["status"],
                    "tables": r["tables_extracted"],
                    "rows": r["rows_extracted"],
                    "url": r["file_url"],
                }
                for r in reports_manifest["links"][:max_reports]
            ],
        }

    if "etl" in modules and not args.dry_run:
        logger.info("=== [4/4] Unified ETL & LRS Normalization -> DuckDB ===")
        etl = EconomicPulseETL(db_path=cfg.db_path)
        etl_summary = etl.run_from_manifests(
            manifest_dir=cfg.manifest_dir,
            mode=mode,
            open_data_manifest=od_manifest,
            portal_manifest=portal_manifest,
            reports_manifest=reports_manifest,
        )
        summary["etl"] = etl_summary

    summary["cache_stats"] = cache.stats()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
