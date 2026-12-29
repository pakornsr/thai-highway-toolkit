"""Centralized configuration for the DOH Economic Pulse scraping pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
DATA_DIR = PROJECT_ROOT / "data"
RAW_CACHE_DIR = DATA_DIR / "raw_cache"
DOWNLOADS_DIR = DATA_DIR / "downloads"
OPEN_DATA_DIR = DOWNLOADS_DIR / "open_data"
REPORTS_DIR = DOWNLOADS_DIR / "reports"
PORTAL_CAPTURES_DIR = DOWNLOADS_DIR / "portal_xhr"
DEFAULT_DB_PATH = DATA_DIR / "economic_pulse.duckdb"
MANIFEST_DIR = DATA_DIR / "manifests"

# Realistic rotating desktop User-Agent headers for polite scraping.
USER_AGENTS: tuple[str, ...] = (
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_2) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
        "Gecko/20100101 Firefox/133.0"
    ),
)

DEFAULT_ACCEPT_LANGUAGE = "th-TH,th;q=0.9,en-US;q=0.8,en;q=0.7"

# Thai Open Data CKAN catalogs (verified live; opendata.doh.go.th disallows /api/ so crawled via public HTML pages).
CKAN_CATALOGS: dict[str, str] = {
    "data_go_th": "https://data.go.th/api/3/action",
    "mot_datagov": "https://datagov.mot.go.th/api/3/action",
}

OPENDATA_DOH_DATASET_PAGES: list[dict[str, str]] = [
    {
        "dataset_id": "ed101df4-f0a1-4d7f-b9d9-76859b2ca73e",
        "title": "ปริมาณการจราจรบนทางหลวง",
        "category": "aadt",
        "url": "https://opendata.doh.go.th/dataset/ed101df4-f0a1-4d7f-b9d9-76859b2ca73e",
    },
    {
        "dataset_id": "de708a15-9fb8-4895-9841-29d58eec5c87",
        "title": "ปริมาณการจราจรทางถนนผ่านสะพานระหว่างประเทศ",
        "category": "border_traffic",
        "url": "https://opendata.doh.go.th/dataset/de708a15-9fb8-4895-9841-29d58eec5c87",
    },
    {
        "dataset_id": "0e62db60-c769-4ecc-9cf0-db552864abb8",
        "title": "ปริมาณการจราจรบนทางหลวงพิเศษระหว่างเมือง",
        "category": "motorway_traffic",
        "url": "https://opendata.doh.go.th/dataset/0e62db60-c769-4ecc-9cf0-db552864abb8",
    },
]

# Real-time & BE 2569 daily/monthly public feeds (verified live & robots.txt allowed 2026-12-25).
LONGDO_EVENTS_FEED_URL = "https://event.longdo.com/feed/json"
LONGDO_TRAFFIC_INDEX_URL = "https://traffic.longdo.com/api/json/traffic/index"
LONGDO_CAMERAS_FEED_URL = "https://camera.longdo.com/feed/?command=json"
BHS_NEWS_WP_API_URL = "https://bhs.doh.go.th/wp-json/wp/v2/posts?per_page=20"

MOT_PASSENGERS_2569_URL = (
    "https://datagov.mot.go.th/dataset/9b9970e9-edd8-4518-99ae-2b81115068c2/"
    "resource/3670fdab-c73f-431b-9d91-fcb45888a483/download/passengers69.xlsx"
)
LCB_PORT_MONTHLY_XLS_URL = (
    "https://catalog.port.co.th/dataset/48da44b9-9e66-453e-a597-b23d9016c85f/"
    "resource/daf47485-ba5e-4a8f-96d3-deea6dcd71be/download/stat_vessel_cargo_container_lcb.xls"
)
NONGKHAI_TRADE_CSV_URL = (
    "https://nongkhai.gdcatalog.go.th/dataset/a3f29b77-230b-4de8-854c-0024de5ce6a1/"
    "resource/6da204ab-ed38-4d0a-9da1-35b165d56805/download/untitled.csv"
)
NONGKHAI_TRUCKS_XLSX_URL = (
    "https://nongkhai.gdcatalog.go.th/dataset/8a836458-8d47-4358-a2c6-81c2f3bd0dab/"
    "resource/c2b00754-dcf0-4d67-bc31-f13cadcab46c/download/untitled.xlsx"
)
MUKDAHAN_TRANSIT_CSV_URL = (
    "https://mukdahan.gdcatalog.go.th/dataset/c3f21c56-8bca-4598-bca6-094e4650aed2/"
    "resource/08be998e-9267-4b68-98d6-0f26785e16a5/download/dataset_12_15.csv"
)

DOH_ORG_SLUG = "doh"
DOH_ORG_DISPLAY = "กรมทางหลวง"

# ArcGIS Enterprise portal discovered from data.go.th DOH control-point dataset.
DOH_ARCGIS_SEARCH_URL = (
    "https://dohgiportal.doh.go.th/portal/sharing/rest/search"
)

# Priority formats for CKAN resource selection (ordered by machine-readability).
OPEN_DATA_ALLOWED_FORMATS: tuple[str, ...] = (
    "CSV",
    "GEOJSON",
    "JSON",
    "XLSX",
    "XLS",
)

# Keywords used to classify and prioritize DOH datasets.
DATASET_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "aadt": (
        "ปริมาณการจราจรบนทางหลวง",
        "ปริมาณจราจรบนทางหลวง",
        "ปริมาณจราจร ปี",
        "aadt",
        "traffic volume",
    ),
    "motorway_traffic": (
        "ทางหลวงพิเศษระหว่างเมือง",
        "motorway",
    ),
    "border_traffic": (
        "สะพานระหว่างประเทศ",
        "international",
        "intertraffic",
    ),
    "travel_volume": (
        "ปริมาณการเดินทาง",
        "vk_point",
        "vk_report",
        "vehicle-km",
    ),
    "congestion_index": (
        "ดัชนีการจราจรติดขัด",
        "ความหนาแน่นจราจร",
        "density_report",
        "index_route",
    ),
    "weight_station": (
        "สถานีตรวจสอบน้ำหนัก",
        "weight_station",
        "weigh station",
        "ควบคุมน้ำหนัก",
    ),
    "weight_limit": (
        "น้ำหนักบรรทุกสูงสุด",
        "weight_truck",
    ),
    "truck_stop": (
        "จุดจอดพักรถบรรทุก",
        "truck_stop",
    ),
    "highway_network": (
        "ระยะทางในความรับผิดชอบ",
        "เส้นทางที่อยู่ในความรับผิดชอบ",
        "ระยะทางเชื่อมต่อระหว่างจังหวัด",
        "ลักษณะผิวทาง",
        "พิกัดหมุดหลักฐาน",
        "สะพาน",
        "โครงข่าย",
        "bridge",
        "control point",
        "distance_",
    ),
}

# Verified live DOH dynamic/map portals for Playwright XHR interception.
PORTAL_TARGETS: list[dict[str, str]] = [
    {
        "name": "doh_to_travel",
        "url": "https://dohgis.doh.go.th/dohtotravel/",
        "category": "traffic_gis",
        "agency": "doh",
        "description": "DOH GIS Web Map SPA (DOH TO TRAVEL)",
    },
    {
        "name": "highway_traffic",
        "url": "https://highwaytraffic.go.th/DOHWeb/Home.aspx",
        "category": "camera_incident",
        "agency": "doh_bhs",
        "description": "DOH Bureau of Highway Safety live traffic & CCTV portal",
    },
    {
        "name": "weight_stations_map",
        "url": "https://www.highwayweigh.go.th/stations/weight_stations_map/map",
        "category": "weight_station_map",
        "agency": "doh_ovwc",
        "description": "Office of Highway Weight Control interactive stations map",
    },
    {
        "name": "doh_main_announcements",
        "url": "https://www.doh.go.th/",
        "category": "roadwork_detour",
        "agency": "doh",
        "description": "DOH main portal (roadwork/detour announcements & news feeds)",
    },
    {
        "name": "longdo_traffic",
        "url": "https://traffic.longdo.com/main/",
        "category": "incident_supplement",
        "agency": "longdo_itic",
        "description": "Supplemental Thailand traffic incident & CCTV aggregator",
    },
]

# Verified live DOH bureau report pages for crawling .xlsx/.csv/.pdf links.
REPORT_SOURCES: list[dict[str, object]] = [
    {
        "name": "bhs_traffic_aadt",
        "url": "https://bhs.doh.go.th/%e0%b8%81%e0%b8%b2%e0%b8%a3%e0%b8%88%e0%b8%a3%e0%b8%b2%e0%b8%88%e0%b8%a3/",
        "agency": "bhs_doh",
        "category": "aadt",
        "priority_keywords": ("adt", "aadt", "ปริมาณ", "จราจร", "parimon", "main"),
        "exclude_keywords": ("planmanual", "blackspot", "แบบฟอร์ม"),
    },
    {
        "name": "bhs_academic_reports",
        "url": (
            "https://bhs.doh.go.th/"
            "%e0%b8%a3%e0%b8%b2%e0%b8%a2%e0%b8%87%e0%b8%b2%e0%b8%99"
            "%e0%b9%80%e0%b8%9c%e0%b8%a2%e0%b9%81%e0%b8%9e%e0%b8%a3"
            "%e0%b9%88%e0%b8%a7%e0%b8%b4%e0%b8%8a%e0%b8%b2%e0%b8%81"
            "%e0%b8%b2%e0%b8%a3/"
        ),
        "agency": "bhs_doh",
        "category": "traffic_report",
        "priority_keywords": ("vk", "สถิติวิศวกรรม", "ปริมาณการเดินทาง", "ดัชนี", "จราจร", "density"),
        "exclude_keywords": ("blackspot", "คู่มือ"),
    },
    {
        "name": "highwayweigh_home",
        "url": "https://www.highwayweigh.go.th/",
        "agency": "ovwc_doh",
        "category": "weight_station",
        "priority_keywords": ("สถิติ", "รายงาน", "น้ำหนัก", "สถานี", "stat", "wim", "summary"),
        "exclude_keywords": ("prb", "เครื่องแบบ", "p1pdf", "p2pdf", "p3pdf", "p4pdf", "p5pdf", "p6pdf", "p7pdf", "p8pdf"),
    },
]


# Priority border & logistics corridors for Economic Pulse & Supply Chain Shadow Tracker.
PRIORITY_CORRIDORS: dict[str, dict[str, Any]] = {
    "212": {
        "priority_rank": 1,
        "name_en": "Route 212 — Mukdahan Corridor",
        "name_th": "ทล.212 มุกดาหาร (สะพานมิตรภาพไทย-ลาว แห่งที่ 2)",
        "hub": "Mukdahan",
        "corridor_type": "border_crossings",
        "border_or_port": "Second Thai–Lao Friendship Bridge (Mukdahan–Savannakhet)",
    },
    "2": {
        "priority_rank": 2,
        "name_en": "Route 2 — Nong Khai (Mittraphap) Corridor",
        "name_th": "ทล.2 หนองคาย (ถนนมิตรภาพ / สะพานมิตรภาพไทย-ลาว แห่งที่ 1)",
        "hub": "Nong Khai",
        "corridor_type": "border_crossings",
        "border_or_port": "First Thai–Lao Friendship Bridge (Nong Khai–Vientiane)",
    },
    "7": {
        "priority_rank": 3,
        "name_en": "Route 7 — Laem Chabang (EEC Motorway) Corridor",
        "name_th": "ทล.7 แหลมฉบัง (มอเตอร์เวย์สาย 7 กรุงเทพฯ–ชลบุรี–แหลมฉบัง)",
        "hub": "Laem Chabang",
        "corridor_type": "seaport_logistics",
        "border_or_port": "Laem Chabang Deep Sea Port / EEC",
    },
    "4": {
        "priority_rank": 4,
        "name_en": "Route 4 — Sadao (Phetkasem) Corridor",
        "name_th": "ทล.4 สะเดา (ถนนเพชรเกษม / ด่านศุลกากรสะเดา)",
        "hub": "Sadao",
        "corridor_type": "border_crossings",
        "border_or_port": "Sadao Border Checkpoint (Thailand–Malaysia)",
    },
}

# Phase 2 scheduler & analytics defaults.
DEFAULT_TIMEZONE = "Asia/Bangkok"
DEFAULT_LIGHTWEIGHT_INTERVAL_HOURS = 3  # 1-6 hours supported
DEFAULT_HEAVY_CRON_DAY_OF_WEEK = "sun"
DEFAULT_HEAVY_CRON_HOUR = 3
DEFAULT_HEAVY_CRON_MINUTE = 0
DEFAULT_SLOWDOWN_THRESHOLD_PCT = -5.0
DEFAULT_EXPANSION_THRESHOLD_PCT = 5.0
DEFAULT_ROADWORK_KM_BUFFER = 5.0


@dataclass
class ScraperConfig:
    """Runtime settings shared across scraper modules."""

    data_dir: Path = DATA_DIR
    cache_dir: Path = RAW_CACHE_DIR
    open_data_dir: Path = OPEN_DATA_DIR
    reports_dir: Path = REPORTS_DIR
    portal_captures_dir: Path = PORTAL_CAPTURES_DIR
    manifest_dir: Path = MANIFEST_DIR
    db_path: Path = DEFAULT_DB_PATH
    cache_ttl_seconds: int = 24 * 3600
    use_cache: bool = True
    min_request_interval_sec: float = 1.0
    max_jitter_sec: float = 0.6
    request_timeout_sec: int = 30
    max_retries: int = 3
    backoff_base_sec: float = 1.5
    max_download_bytes: int = 40 * 1024 * 1024  # 40 MB safety cap per file
    respect_robots_txt: bool = True
    extra_user_agents: tuple[str, ...] = field(default_factory=tuple)

    def ensure_dirs(self) -> None:
        for p in (
            self.data_dir,
            self.cache_dir,
            self.open_data_dir,
            self.reports_dir,
            self.portal_captures_dir,
            self.manifest_dir,
            self.db_path.parent,
        ):
            p.mkdir(parents=True, exist_ok=True)
