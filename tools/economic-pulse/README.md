# Economic Pulse & Supply Chain Shadow Tracker — DOH Data Pipeline

Automated scraping and ETL pipeline collecting publicly accessible datasets, XHR GIS/traffic feeds, and report tables from Thailand's Department of Highways (DOH / กรมทางหลวง) and Thai Open Data portals into DuckDB.

## Architecture

- [`backend/config.py`](backend/config.py) — Centralized paths, CKAN catalogs, DOH portal targets, report URLs, rotating User-Agents, and rate-limit settings.
- [`backend/scrapers/http_client.py`](backend/scrapers/http_client.py) — Polite HTTP client with per-domain rate limiting + jitter, rotating User-Agents, `robots.txt` check, exponential backoff retries, and SHA-256 disk caching (`data/raw_cache/`).
- [`backend/scrapers/open_data_harvester.py`](backend/scrapers/open_data_harvester.py) — Connects to `data.go.th` (and `datagov.mot.go.th`) CKAN APIs (`organization:doh`) plus DOH's ArcGIS Enterprise REST search (`dohgiportal.doh.go.th`), prioritizes the newest CSV/GeoJSON/JSON/XLSX/XLS resources, detects stale legacy links gracefully, and downloads verified payloads.
- [`backend/scrapers/doh_portal_scraper.py`](backend/scrapers/doh_portal_scraper.py) — Headless Chromium scraper using Playwright `page.on("response")` to intercept JSON/GeoJSON XHR responses (including Esri Feature JSON → GeoJSON conversion) and SSR roadwork/detour announcements with raw response caching.
- [`backend/scrapers/report_pdf_extractor.py`](backend/scrapers/report_pdf_extractor.py) — Crawls Bureau of Highway Safety (`bhs.doh.go.th`) and Office of Highway Weight Control (`www.highwayweigh.go.th`) pages for `.xlsx`, `.xls`, `.csv`, and `.pdf` reports and parses tables via `pandas` (with Thai header-row detection) and `pdfplumber`.
- [`backend/etl_pipeline.py`](backend/etl_pipeline.py) — Cleans Thai encodings (UTF-8 / UTF-8-SIG / TIS-620 / CP874 fallback), normalizes Route IDs (`ทล.212`, `ทางหลวงหมายเลข 212`, `0212` → `212`; `ทางหลวงพิเศษหมายเลข 7` → `M7`), parses KM posts and Buddhist Era years, and loads deduplicated records into DuckDB (`data/economic_pulse.duckdb`) with `scraped_at` and `source_url` lineage.
- [`backend/run_scrapers.py`](backend/run_scrapers.py) — CLI orchestrator with `--dry-run`, `--live-test`, module selection, and custom `--portal-url` overrides.

- [`backend/analytics.py`](backend/analytics.py) — Economic Pulse & Supply Chain Analytics Engine: computes `Corridor Freight Momentum` vs matched control-section baselines, extracts routes & KM ranges from Thai roadwork/construction/flood news (`ประกาศปิดเบี่ยงจราจร / งานซ่อมบำรุง / อุทกภัย`), tags traffic drops as `MAINTENANCE_DISRUPTION`, `WEATHER_DISRUPTION`, or `TRUE_ECONOMIC_SLOWDOWN`, and prioritizes Routes `212` (Mukdahan), `2` (Nong Khai), `7` (Laem Chabang), and `4` (Sadao).
- [`backend/scheduler.py`](backend/scheduler.py) — `APScheduler` incremental scrape scheduler running lightweight jobs every 1–6 hours (default 3h) and heavy AADT/report jobs weekly (Sun 03:00 `Asia/Bangkok`), auditing status (`Success`/`Failed`/`Changed`), `rows_added`, and `http_status_code` in DuckDB `scrape_logs`.
- [`backend/api.py`](backend/api.py) — FastAPI REST server exposing `/api/health`, `/api/scrapers/status`, `/api/scrapers/trigger`, `/api/pulse/corridors`, and `/api/anomalies`.

## Setup

```bash
pip install -r backend/requirements.txt
playwright install chromium
```

## Usage

```bash
# Offline plan & LRS normalization check (no downloads, no DB writes)
python3 backend/run_scrapers.py --dry-run

# Polite, capped live end-to-end verification (data.go.th + Playwright XHR + BHS reports + DuckDB)
python3 backend/run_scrapers.py --live-test

# Compute Corridor Freight Momentum & anomalies on existing DuckDB data
python3 -m backend.analytics

# Start FastAPI backend + APScheduler (port 8000)
python3 -m uvicorn backend.api:app --host 127.0.0.1 --port 8000

# Start Next.js Executive Dashboard (port 3000, proxies /api/* -> :8000)
cd frontend && npm install && npm run build && npm run start

# Unit & integration tests (Phase 1 + Phase 2)
python3 -m pytest backend/tests -v
```

## DuckDB Tables & Views

- Phase 1: `pipeline_runs`, `raw_ingest_catalog`, `aadt_traffic_counts`, `weight_stations`, `highway_network_segments`, `portal_incidents_events`, `extracted_report_tables`, plus views `v_latest_aadt_by_route` and `v_route_freight_summary`.
- Phase 2: `scrape_logs`, `roadwork_events_parsed`, `corridor_pulse_scores`, `traffic_anomalies`.
