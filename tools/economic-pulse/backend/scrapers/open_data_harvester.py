"""Open Data & CKAN API Harvester for Thailand's Department of Highways (DOH).

Connects programmatically to Thailand's Open Government Data API (data.go.th CKAN API),
the Ministry of Transport CKAN catalog (datagov.mot.go.th), and DOH's ArcGIS Portal
REST search endpoint to discover, filter, prioritize, and download the latest
CSV/XLSX/XLS/GeoJSON/JSON resources published by "กรมทางหลวง" (organization: doh).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from backend.config import (
    CKAN_CATALOGS,
    DATASET_CATEGORY_KEYWORDS,
    DOH_ARCGIS_SEARCH_URL,
    DOH_ORG_DISPLAY,
    DOH_ORG_SLUG,
    OPEN_DATA_ALLOWED_FORMATS,
    OPEN_DATA_DIR,
    ScraperConfig,
)
from backend.scrapers.http_client import PoliteHTTPClient, RawCache, utc_now_iso

logger = logging.getLogger(__name__)

FORMAT_PRIORITY: dict[str, int] = {
    "CSV": 1,
    "GEOJSON": 2,
    "JSON": 3,
    "XLSX": 4,
    "XLS": 5,
}

YEAR_BE_RE = re.compile(r"(?<!\d)(25[4-7]\d)(?!\d)")
YEAR_CE_RE = re.compile(r"(?<!\d)(20[0-3]\d)(?!\d)")
YEAR_SHORT_BE_RE = re.compile(r"(?:ปี|[-_])(5\d|6\d|7\d)(?:\D|$)")
SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9ก-๙._-]+")

TARGET_CATEGORIES = frozenset(
    {
        "aadt",
        "motorway_traffic",
        "border_traffic",
        "travel_volume",
        "congestion_index",
        "weight_station",
        "weight_limit",
        "truck_stop",
        "highway_network",
    }
)


@dataclass
class ResourceCandidate:
    catalog: str
    dataset_id: str
    dataset_name: str
    dataset_title: str
    organization_slug: str
    organization_title: str
    category: str
    resource_id: str
    resource_name: str
    format: str
    url: str
    year_be: int | None
    last_modified: str
    metadata_modified: str
    host_preference: int  # 0 = direct data.go.th, 1 = other, 2 = legacy data.doh.go.th
    is_resource_detail_page: bool = False
    status: str = "discovered"
    local_path: str | None = None
    content_type: str | None = None
    bytes_downloaded: int = 0
    sha256: str | None = None
    from_cache: bool = False
    error: str | None = None
    scraped_at: str = field(default_factory=utc_now_iso)


def extract_year_be(text: str) -> int | None:
    """Extract a Buddhist Era year (e.g., 2568) from Thai/English dataset text."""
    if not text:
        return None
    m_be = YEAR_BE_RE.findall(text)
    if m_be:
        return max(int(y) for y in m_be)
    m_ce = YEAR_CE_RE.findall(text)
    if m_ce:
        return max(int(y) for y in m_ce) + 543
    m_short = YEAR_SHORT_BE_RE.findall(text)
    if m_short:
        return 2500 + max(int(y) for y in m_short)
    return None


def classify_dataset(title: str, notes: str = "", tags: list[str] | None = None) -> str:
    """Map a DOH dataset title/description/tags into a canonical supply-chain domain."""
    blob = " ".join([title or "", notes or "", " ".join(tags or [])]).lower()
    for category, keywords in DATASET_CATEGORY_KEYWORDS.items():
        if any(kw.lower() in blob for kw in keywords):
            return category
    return "other"


def is_doh_package(pkg: dict[str, Any]) -> bool:
    """Return True if the CKAN package belongs to Department of Highways (not DRR)."""
    org = pkg.get("organization") or {}
    slug = (org.get("name") or "").strip().lower()
    title = (org.get("title") or "").strip()
    if slug == DOH_ORG_SLUG:
        return True
    if DOH_ORG_DISPLAY in title and "ชนบท" not in title:
        return True
    return False


def infer_format(resource: dict[str, Any]) -> str:
    """Determine normalized resource format (CSV, XLSX, XLS, GEOJSON, JSON, etc.)."""
    raw_fmt = (resource.get("format") or "").strip().upper()
    url = (resource.get("url") or "").lower()
    name = (resource.get("name") or "").lower()
    if "geojson" in raw_fmt.lower() or url.endswith(".geojson") or name.endswith(".geojson"):
        return "GEOJSON"
    if raw_fmt in FORMAT_PRIORITY:
        return raw_fmt
    for ext in ("csv", "xlsx", "xls", "json"):
        if url.endswith(f".{ext}") or name.endswith(f".{ext}"):
            return ext.upper()
    return raw_fmt


def sanitize_filename(name: str, ext: str, fallback_id: str) -> str:
    cleaned = SAFE_NAME_RE.sub("_", unquote(name or "")).strip("._-")
    if not cleaned or len(cleaned) < 2:
        cleaned = fallback_id[:16]
    if len(cleaned) > 90:
        cleaned = cleaned[:90].rstrip("._-")
    ext_low = ext.lower().lstrip(".")
    if ext_low and not cleaned.lower().endswith(f".{ext_low}"):
        cleaned = f"{cleaned}.{ext_low}"
    return cleaned


def _host_preference(url: str) -> int:
    host = urlparse(url).netloc.lower()
    if host.endswith("opendata.doh.go.th") or host.endswith("data.go.th") or host.endswith("gdcatalog.go.th"):
        return 0
    if host.endswith("data.doh.go.th"):
        return 2  # Next.js portal pages / 50-row preview API
    return 1


def _is_valid_tabular_or_geo_payload(fmt: str, content: bytes, is_html: bool) -> tuple[bool, str]:
    """Guard against saving HTML 404 pages or corrupt files as CSV/XLSX/GeoJSON."""
    if not content:
        return False, "empty response body"
    if fmt in {"CSV", "GEOJSON", "JSON", "XLSX", "XLS"} and is_html:
        return False, "received HTML page instead of structured dataset file"
    if fmt == "XLSX" and not content.startswith(b"PK\x03\x04"):
        return False, "invalid XLSX magic header"
    if fmt == "XLS" and not (
        content.startswith(b"\xd0\xcf\x11\xe0") or content.startswith(b"PK\x03\x04")
    ):
        return False, "invalid XLS magic header"
    if fmt in {"JSON", "GEOJSON"}:
        head = content.lstrip()
        if not (head.startswith(b"{") or head.startswith(b"[")):
            return False, "response does not start with JSON object/array"
    return True, "ok"


class OpenDataHarvester:
    """Harvests Department of Highways datasets from Thai CKAN & ArcGIS Open Data portals."""

    def __init__(
        self,
        config: ScraperConfig | None = None,
        http_client: PoliteHTTPClient | None = None,
        catalogs: dict[str, str] | None = None,
    ) -> None:
        self.config = config or ScraperConfig()
        self.config.ensure_dirs()
        self.http = http_client or PoliteHTTPClient(
            cache=RawCache(self.config.cache_dir, ttl_seconds=self.config.cache_ttl_seconds),
            use_cache=self.config.use_cache,
            min_interval_sec=self.config.min_request_interval_sec,
            max_jitter_sec=self.config.max_jitter_sec,
            timeout_sec=self.config.request_timeout_sec,
            max_retries=self.config.max_retries,
            backoff_base_sec=self.config.backoff_base_sec,
            max_download_bytes=self.config.max_download_bytes,
            respect_robots_txt=self.config.respect_robots_txt,
        )
        self.catalogs = catalogs or dict(CKAN_CATALOGS)
        self.output_dir: Path = self.config.open_data_dir

    def search_ckan_packages(
        self,
        catalog_name: str,
        api_base: str,
        query: str | None = None,
        filter_query: str | None = f"organization:{DOH_ORG_SLUG}",
        rows_per_page: int = 100,
        max_packages: int = 200,
        doh_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Paginate CKAN package_search and return matching dataset metadata dicts."""
        endpoint = f"{api_base.rstrip('/')}/package_search"
        collected: dict[str, dict[str, Any]] = {}
        start = 0

        while start < max_packages:
            params: dict[str, Any] = {
                "rows": min(rows_per_page, max_packages - start),
                "start": start,
                "sort": "metadata_modified desc",
            }
            if query:
                params["q"] = query
            if filter_query:
                params["fq"] = filter_query

            logger.info(
                "Querying CKAN [%s] q=%r fq=%r start=%d",
                catalog_name,
                query,
                filter_query,
                start,
            )
            payload, resp = self.http.get_json(
                endpoint,
                params=params,
                namespace=f"ckan_{catalog_name}",
            )
            if not isinstance(payload, dict) or not payload.get("success"):
                logger.warning("CKAN [%s] unsuccessful payload: %s", catalog_name, str(payload)[:200])
                break

            result = payload.get("result") or {}
            total_count = int(result.get("count") or 0)
            batch = result.get("results") or []
            logger.info(
                "CKAN [%s] returned %d/%d packages (cache=%s)",
                catalog_name,
                len(batch),
                total_count,
                resp.from_cache,
            )
            if not batch:
                break

            for pkg in batch:
                if doh_only and not is_doh_package(pkg):
                    continue
                pkg_id = pkg.get("id") or pkg.get("name")
                if pkg_id:
                    collected[pkg_id] = pkg

            start += len(batch)
            if start >= total_count:
                break

        return list(collected.values())

    def discover_arcgis_layers(self, query: str = "highway", num: int = 10) -> list[dict[str, Any]]:
        """Query DOH's ArcGIS Enterprise portal REST search for public GIS items."""
        params = {"f": "json", "q": query, "num": num}
        try:
            payload, resp = self.http.get_json(
                DOH_ARCGIS_SEARCH_URL,
                params=params,
                namespace="doh_arcgis_portal",
            )
            items = payload.get("results") or []
            logger.info(
                "DOH ArcGIS portal returned %d items for q=%r (cache=%s)",
                len(items),
                query,
                resp.from_cache,
            )
            return [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "type": item.get("type"),
                    "url": item.get("url"),
                    "owner": item.get("owner"),
                    "modified": item.get("modified"),
                    "access": item.get("access"),
                    "source_url": DOH_ARCGIS_SEARCH_URL,
                }
                for item in items
            ]
        except Exception as exc:
            logger.warning("DOH ArcGIS portal query failed: %s", exc)
            return []

    def extract_candidates(
        self,
        catalog_name: str,
        packages: list[dict[str, Any]],
        allowed_formats: tuple[str, ...] = OPEN_DATA_ALLOWED_FORMATS,
        include_other_categories: bool = False,
        latest_only_per_dataset: bool = True,
        latest_n_per_dataset: int = 1,
    ) -> list[ResourceCandidate]:
        """Filter and rank CKAN resources by category, freshness, format, and host."""
        allowed = {f.upper() for f in allowed_formats}
        candidates: list[ResourceCandidate] = []

        for pkg in packages:
            title = (pkg.get("title") or "").strip()
            notes = (pkg.get("notes") or "").strip()
            tags = [t.get("name", "") for t in (pkg.get("tags") or []) if isinstance(t, dict)]
            category = classify_dataset(title, notes, tags)
            if not include_other_categories and category not in TARGET_CATEGORIES:
                continue

            org = pkg.get("organization") or {}
            pkg_meta_mod = pkg.get("metadata_modified") or ""
            pkg_candidates: list[ResourceCandidate] = []

            for rs in pkg.get("resources") or []:
                url = (rs.get("url") or "").strip()
                if not url or not url.startswith(("http://", "https://")):
                    continue
                fmt = infer_format(rs)
                if fmt not in allowed:
                    continue

                rs_name = (rs.get("name") or rs.get("description") or "").strip()
                year_be = extract_year_be(f"{rs_name} {title} {unquote(url)}")
                is_detail_page = "resource-detail?" in url.lower()

                pkg_candidates.append(
                    ResourceCandidate(
                        catalog=catalog_name,
                        dataset_id=pkg.get("id") or "",
                        dataset_name=pkg.get("name") or "",
                        dataset_title=title,
                        organization_slug=org.get("name") or "",
                        organization_title=org.get("title") or "",
                        category=category,
                        resource_id=rs.get("id") or "",
                        resource_name=rs_name,
                        format=fmt,
                        url=url,
                        year_be=year_be,
                        last_modified=rs.get("last_modified") or rs.get("created") or "",
                        metadata_modified=pkg_meta_mod,
                        host_preference=_host_preference(url),
                        is_resource_detail_page=is_detail_page,
                        status="discovered_landing_page" if is_detail_page else "discovered",
                    )
                )

            if not pkg_candidates:
                continue

            pkg_candidates.sort(
                key=lambda c: (
                    c.is_resource_detail_page,
                    c.host_preference,
                    -(c.year_be or 0),
                    FORMAT_PRIORITY.get(c.format, 99),
                    -(int(c.last_modified[:4]) if c.last_modified[:4].isdigit() else 0),
                )
            )
            if latest_only_per_dataset:
                # Deduplicate same-year duplicate formats (prefer CSV over XLSX for the same year_be).
                picked: list[ResourceCandidate] = []
                seen_years: set[int | None] = set()
                for c in pkg_candidates:
                    if c.year_be in seen_years:
                        continue
                    seen_years.add(c.year_be)
                    picked.append(c)
                    if len(picked) >= max(1, latest_n_per_dataset):
                        break
                candidates.extend(picked)
            else:
                candidates.extend(pkg_candidates)

        # Global prioritization: working direct hosts first, core categories first, newest first.
        cat_order = {
            "aadt": 0,
            "weight_station": 1,
            "highway_network": 2,
            "congestion_index": 3,
            "travel_volume": 4,
            "motorway_traffic": 5,
            "border_traffic": 6,
            "truck_stop": 7,
            "weight_limit": 8,
            "other": 9,
        }
        candidates.sort(
            key=lambda c: (
                c.is_resource_detail_page,
                c.host_preference,
                cat_order.get(c.category, 9),
                -(c.year_be or 0),
                FORMAT_PRIORITY.get(c.format, 99),
            )
        )
        return candidates

    def download_candidate(self, candidate: ResourceCandidate) -> ResourceCandidate:
        """Download one candidate resource politely with caching and integrity checks."""
        if candidate.is_resource_detail_page:
            candidate.status = "landing_page_only"
            candidate.error = "Next.js resource-detail page requires browser/API resolution"
            return candidate

        try:
            resp = self.http.get(
                candidate.url,
                headers={"Accept": "*/*"},
                namespace="open_data_files",
                cache_errors=False,
            )
            candidate.content_type = resp.content_type
            candidate.from_cache = resp.from_cache

            if not resp.ok:
                candidate.status = "stale_link" if resp.status_code in (404, 410) else "http_error"
                candidate.error = f"HTTP {resp.status_code}"
                logger.warning(
                    "Resource [%s] %s returned HTTP %s: %s",
                    candidate.category,
                    candidate.resource_name[:40],
                    resp.status_code,
                    candidate.url,
                )
                return candidate

            valid, reason = _is_valid_tabular_or_geo_payload(
                candidate.format, resp.content, resp.is_html()
            )
            if not valid:
                candidate.status = "stale_link"
                candidate.error = reason
                logger.warning("Skipping invalid payload (%s): %s", reason, candidate.url)
                return candidate

            cat_dir = self.output_dir / candidate.category
            cat_dir.mkdir(parents=True, exist_ok=True)
            fname = sanitize_filename(
                f"{candidate.dataset_title}_{candidate.resource_name}",
                candidate.format,
                candidate.resource_id or candidate.dataset_id,
            )
            # Prefix with short hash of URL to avoid collisions across years/catalogs.
            short_hash = hashlib.sha256(candidate.url.encode("utf-8")).hexdigest()[:8]
            out_path = cat_dir / f"{short_hash}_{fname}"
            tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
            tmp_path.write_bytes(resp.content)
            tmp_path.replace(out_path)

            candidate.local_path = str(out_path)
            candidate.bytes_downloaded = len(resp.content)
            candidate.sha256 = hashlib.sha256(resp.content).hexdigest()
            candidate.status = "downloaded"
            candidate.scraped_at = utc_now_iso()
            logger.info(
                "Saved [%s] %s (%d bytes, cache=%s) -> %s",
                candidate.category,
                candidate.format,
                candidate.bytes_downloaded,
                candidate.from_cache,
                out_path.name,
            )
        except PermissionError as exc:
            candidate.status = "blocked_robots"
            candidate.error = str(exc)
            logger.warning("robots.txt blocked %s", candidate.url)
        except Exception as exc:
            candidate.status = "error"
            candidate.error = f"{type(exc).__name__}: {exc}"
            logger.warning("Download error for %s: %s", candidate.url, exc)

        return candidate

    def harvest(
        self,
        dry_run: bool = False,
        max_downloads: int = 8,
        include_mot_catalog: bool = True,
        include_arcgis: bool = True,
        include_supplemental_keywords: bool = False,
        download_stale_attempts: int = 12,
        include_other_categories: bool = False,
    ) -> dict[str, Any]:
        """Run end-to-end CKAN discovery, filtering, and resource download."""
        started_at = utc_now_iso()
        all_packages: dict[str, list[dict[str, Any]]] = {}
        all_candidates: list[ResourceCandidate] = []

        # 0. Official DOH public dataset HTML pages (respects robots.txt: no /api/ call on opendata.doh.go.th).
        # Discovers direct CSV/XLSX download links (e.g., full nationwide aadt-68.csv, aadt-67.csv, aadt-66.csv).
        from backend.config import OPENDATA_DOH_DATASET_PAGES
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin
        for page_cfg in OPENDATA_DOH_DATASET_PAGES:
            try:
                page_url = page_cfg["url"]
                resp = self.http.get(page_url, namespace="opendata_doh_pages")
                if not resp.ok:
                    continue
                soup = BeautifulSoup(resp.content.decode("utf-8", errors="replace"), "lxml")
                found_cands: list[ResourceCandidate] = []
                for a in soup.find_all("a", href=True):
                    href = urljoin(page_url, a["href"].strip())
                    if "/download/" not in href:
                        continue
                    ext_fmt = "CSV" if href.lower().endswith(".csv") else ("XLSX" if href.lower().endswith(".xlsx") else "")
                    if not ext_fmt:
                        continue
                    yr = extract_year_be(unquote(href))
                    found_cands.append(
                        ResourceCandidate(
                            catalog="opendata_doh_html",
                            dataset_id=page_cfg["dataset_id"],
                            dataset_name=page_cfg["dataset_id"],
                            dataset_title=page_cfg["title"],
                            organization_slug=DOH_ORG_SLUG,
                            organization_title=DOH_ORG_DISPLAY,
                            category=page_cfg["category"],
                            resource_id=href.split("/resource/")[-1].split("/")[0] if "/resource/" in href else href,
                            resource_name=Path(unquote(urlparse(href).path)).name,
                            format=ext_fmt,
                            url=href,
                            year_be=yr,
                            last_modified="",
                            metadata_modified="",
                            host_preference=0,
                        )
                    )
                found_cands.sort(key=lambda c: (-(c.year_be or 0), FORMAT_PRIORITY.get(c.format, 99)))
                seen_yrs: set[int | None] = set()
                for c in found_cands:
                    if c.year_be in seen_yrs:
                        continue
                    seen_yrs.add(c.year_be)
                    all_candidates.append(c)
                    if len(seen_yrs) >= 3:
                        break
            except Exception as exc:
                logger.warning("opendata.doh.go.th HTML page crawl failed for %s: %s", page_cfg["url"], exc)

        # 1. Primary national catalog: data.go.th (organization:doh)
        if "data_go_th" in self.catalogs:
            pkgs = self.search_ckan_packages(
                "data_go_th",
                self.catalogs["data_go_th"],
                filter_query=f"organization:{DOH_ORG_SLUG}",
                doh_only=True,
            )
            if include_supplemental_keywords:
                seen_ids = {p.get("id") for p in pkgs}
                for kw in ("ปริมาณจราจร กรมทางหลวง", "สถานีตรวจสอบน้ำหนัก", "โครงข่ายทางหลวง"):
                    extra = self.search_ckan_packages(
                        "data_go_th",
                        self.catalogs["data_go_th"],
                        query=kw,
                        filter_query=None,
                        max_packages=25,
                        doh_only=True,
                    )
                    for p in extra:
                        if p.get("id") not in seen_ids:
                            seen_ids.add(p.get("id"))
                            pkgs.append(p)
            all_packages["data_go_th"] = pkgs
            all_candidates.extend(
                self.extract_candidates(
                    "data_go_th",
                    pkgs,
                    include_other_categories=include_other_categories,
                )
            )

        # 2. Secondary catalog: datagov.mot.go.th (newer metadata timestamps)
        if include_mot_catalog and "mot_datagov" in self.catalogs:
            try:
                mot_pkgs = self.search_ckan_packages(
                    "mot_datagov",
                    self.catalogs["mot_datagov"],
                    filter_query=f"organization:{DOH_ORG_SLUG}",
                    doh_only=True,
                )
                all_packages["mot_datagov"] = mot_pkgs
                all_candidates.extend(
                    self.extract_candidates(
                        "mot_datagov",
                        mot_pkgs,
                        include_other_categories=include_other_categories,
                    )
                )
            except Exception as exc:
                logger.warning("MOT CKAN catalog failed (continuing): %s", exc)
                all_packages["mot_datagov"] = []

        # 3. DOH ArcGIS Enterprise portal GIS item search
        arcgis_items: list[dict[str, Any]] = []
        if include_arcgis:
            arcgis_items = self.discover_arcgis_layers(query="highway", num=10)

        # Deduplicate candidates by URL while preserving priority ordering.
        seen_urls: set[str] = set()
        unique_candidates: list[ResourceCandidate] = []
        for c in all_candidates:
            if c.url not in seen_urls:
                seen_urls.add(c.url)
                unique_candidates.append(c)

        # 4. Download up to max_downloads working direct resources (bounding stale attempts).
        downloaded_count = 0
        attempts = 0
        if not dry_run:
            for cand in unique_candidates:
                if downloaded_count >= max_downloads:
                    break
                if cand.is_resource_detail_page:
                    continue
                if attempts >= download_stale_attempts and downloaded_count == 0:
                    break
                attempts += 1
                self.download_candidate(cand)
                if cand.status == "downloaded":
                    downloaded_count += 1
                if attempts >= max_downloads + download_stale_attempts:
                    break

        manifest = {
            "module": "open_data_harvester",
            "started_at": started_at,
            "finished_at": utc_now_iso(),
            "dry_run": dry_run,
            "catalog_package_counts": {k: len(v) for k, v in all_packages.items()},
            "candidate_count": len(unique_candidates),
            "downloaded_count": downloaded_count,
            "cache_stats": self.http.cache.stats(),
            "datasets": [
                {
                    "catalog": cat,
                    "id": pkg.get("id"),
                    "name": pkg.get("name"),
                    "title": pkg.get("title"),
                    "category": classify_dataset(
                        pkg.get("title") or "",
                        pkg.get("notes") or "",
                        [t.get("name", "") for t in (pkg.get("tags") or []) if isinstance(t, dict)],
                    ),
                    "organization": (pkg.get("organization") or {}).get("title"),
                    "metadata_modified": pkg.get("metadata_modified"),
                    "num_resources": len(pkg.get("resources") or []),
                }
                for cat, pkg_list in all_packages.items()
                for pkg in pkg_list
            ],
            "resources": [asdict(c) for c in unique_candidates],
            "arcgis_items": arcgis_items,
        }

        if not dry_run:
            manifest_path = self.config.manifest_dir / "open_data_manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            manifest["manifest_path"] = str(manifest_path)

        return manifest
