"""Document & Report Link Crawler for Thailand DOH bureau pages.

Crawls Bureau of Highway Safety (bhs.doh.go.th) and Office of Highway Weight Control
(highwayweigh.go.th) pages for downloadable .xlsx, .xls, .csv, and .pdf traffic/freight
summary tables, downloads them politely (cached), and parses tables using pandas and pdfplumber.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import pandas as pd
import pdfplumber
from bs4 import BeautifulSoup
from charset_normalizer import from_bytes

from backend.config import REPORT_SOURCES, REPORTS_DIR, ScraperConfig
from backend.scrapers.http_client import PoliteHTTPClient, RawCache, utc_now_iso
from backend.scrapers.open_data_harvester import extract_year_be, sanitize_filename

logger = logging.getLogger(__name__)

DOC_EXTENSIONS = (".xlsx", ".xls", ".csv", ".pdf")
HEADER_HINT_TOKENS = (
    "สายทาง",
    "ทางหลวง",
    "ตอนควบคุม",
    "route",
    "control",
    "aadt",
    "adt",
    "ปริมาณจราจร",
    "จุดสำรวจ",
    "จังหวัด",
    "province",
    "pcu",
    "ปี",
    "ระยะทาง",
    "สถานี",
    "รถยนต์",
    "รถบรรทุก",
    "รวมทั้งสิ้น",
    "รวม",
    "km",
    "กม",
)


@dataclass
class ReportLink:
    source_name: str
    page_url: str
    agency: str
    category: str
    link_text: str
    file_url: str
    file_ext: str
    series_key: str
    year_be: int | None
    priority_score: int
    status: str = "discovered"
    local_path: str | None = None
    bytes_downloaded: int = 0
    sha256: str | None = None
    from_cache: bool = False
    tables_extracted: int = 0
    rows_extracted: int = 0
    extracted_preview_paths: list[str] = field(default_factory=list)
    error: str | None = None
    scraped_at: str = field(default_factory=utc_now_iso)


def decode_text_bytes(raw: bytes) -> tuple[str, str]:
    """Decode Thai/English text bytes robustly (UTF-8-SIG -> UTF-8 -> CP874/TIS-620 -> auto)."""
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    for enc in ("cp874", "tis-620"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    best = from_bytes(raw).best()
    if best is not None:
        return str(best), best.encoding or "detected"
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).replace("\u200b", "").replace("\ufeff", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _dedupe_columns(cols: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    out: list[str] = []
    for idx, c in enumerate(cols):
        name = _clean_cell(c)
        if not name or name.lower().startswith("unnamed:"):
            name = f"col_{idx + 1}"
        if name in counts:
            counts[name] += 1
            out.append(f"{name}_{counts[name]}")
        else:
            counts[name] = 0
            out.append(name)
    return out


def detect_header_row(rows: list[list[Any]], scan_rows: int = 12) -> int:
    """Heuristically identify the true header row in Thai government Excel/PDF tables."""
    best_idx = 0
    best_score = -1.0
    for idx, row in enumerate(rows[:scan_rows]):
        cells = [_clean_cell(v) for v in row]
        non_empty = [c for c in cells if c]
        if len(non_empty) < 2:
            continue
        blob = " ".join(non_empty).lower()
        keyword_hits = sum(1 for tok in HEADER_HINT_TOKENS if tok in blob)
        numeric_cells = sum(
            1 for c in non_empty if re.fullmatch(r"[\d,.\-+]+", c)
        )
        # Prefer rows with multiple descriptive text cells & Thai highway keywords.
        score = (keyword_hits * 3.0) + len(non_empty) - (numeric_cells * 1.5)
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def _infer_series_key(file_url: str, link_text: str) -> str:
    stem = Path(unquote(urlparse(file_url).path)).stem.lower()
    # Strip trailing 2-digit or 4-digit year numbers to group multi-year reports.
    series = re.sub(r"(25[4-7]\d|20[0-3]\d|\d{2})(?:final\d*)?$", "", stem).strip("_- ")
    if not series or len(series) < 2:
        series = re.sub(r"\d+", "", link_text.lower()).strip()[:24] or "report"
    return series


def _verify_document_magic(ext: str, content: bytes, is_html: bool) -> tuple[bool, str]:
    if not content:
        return False, "empty file"
    if is_html:
        return False, "received HTML instead of document"
    low = ext.lower()
    if low == ".pdf" and not content.lstrip().startswith(b"%PDF-"):
        return False, "missing %PDF- magic header"
    if low == ".xlsx" and not content.startswith(b"PK\x03\x04"):
        return False, "missing XLSX zip header"
    if low == ".xls" and not (
        content.startswith(b"\xd0\xcf\x11\xe0") or content.startswith(b"PK\x03\x04")
    ):
        return False, "missing XLS header"
    return True, "ok"


def parse_csv_bytes(raw: bytes) -> list[tuple[str, pd.DataFrame]]:
    text, encoding = decode_text_bytes(raw)
    logger.debug("Decoded CSV using encoding=%s", encoding)
    df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    df.columns = _dedupe_columns([str(c) for c in df.columns])
    return [("csv_table", df)]


def parse_excel_file(path: Path, max_rows_per_sheet: int = 50000) -> list[tuple[str, pd.DataFrame]]:
    """Read multi-sheet Excel report with smart Thai header-row detection."""
    engine = "openpyxl" if path.suffix.lower() == ".xlsx" else "xlrd"
    tables: list[tuple[str, pd.DataFrame]] = []
    with pd.ExcelFile(path, engine=engine) as xls:
        for sheet_name in xls.sheet_names:
            raw_df = xls.parse(sheet_name=sheet_name, header=None, dtype=str)
            if raw_df.empty:
                continue
            preview_rows = raw_df.head(15).fillna("").values.tolist()
            hdr_idx = detect_header_row(preview_rows)
            header_vals = [_clean_cell(v) for v in raw_df.iloc[hdr_idx].fillna("").tolist()]
            data_df = raw_df.iloc[hdr_idx + 1 : hdr_idx + 1 + max_rows_per_sheet].copy()
            data_df.columns = _dedupe_columns(header_vals)
            # Clean cells and drop wholly empty rows.
            data_df = data_df.map(_clean_cell)
            non_empty_mask = data_df.apply(lambda r: any(v != "" for v in r), axis=1)
            data_df = data_df.loc[non_empty_mask].reset_index(drop=True)
            if not data_df.empty:
                tables.append((sheet_name, data_df))
    return tables


def parse_pdf_tables(
    path: Path,
    max_pages: int = 12,
) -> list[tuple[int, int, pd.DataFrame]]:
    """Extract tables from a PDF using pdfplumber (bordered strategy + text fallback)."""
    extracted: list[tuple[int, int, pd.DataFrame]] = []
    with pdfplumber.open(path) as pdf:
        pages_to_scan = pdf.pages[:max_pages]
        for page_idx, page in enumerate(pages_to_scan, start=1):
            raw_tables = page.extract_tables() or []
            if not raw_tables:
                # Fallback for borderless Thai government summary tables.
                raw_tables = (
                    page.extract_tables(
                        table_settings={
                            "vertical_strategy": "text",
                            "horizontal_strategy": "text",
                            "snap_tolerance": 3,
                        }
                    )
                    or []
                )
            for t_idx, rows in enumerate(raw_tables, start=1):
                cleaned_rows = [[_clean_cell(c) for c in (r or [])] for r in rows]
                cleaned_rows = [r for r in cleaned_rows if any(c for c in r)]
                # Skip tiny spurious layout artifacts (e.g., 1-column text boxes).
                if len(cleaned_rows) < 2:
                    continue
                max_cols = max(len(r) for r in cleaned_rows)
                if max_cols < 2:
                    continue
                padded = [r + [""] * (max_cols - len(r)) for r in cleaned_rows]
                hdr_idx = detect_header_row(padded, scan_rows=min(6, len(padded)))
                cols = _dedupe_columns(padded[hdr_idx])
                body = padded[hdr_idx + 1 :]
                if not body:
                    continue
                df = pd.DataFrame(body, columns=cols)
                extracted.append((page_idx, t_idx, df))
    return extracted


class ReportPDFExtractor:
    """Crawls DOH bureau report pages, downloads spreadsheets/PDFs, and extracts tables."""

    def __init__(
        self,
        config: ScraperConfig | None = None,
        http_client: PoliteHTTPClient | None = None,
        sources: list[dict[str, Any]] | None = None,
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
        self.sources = sources if sources is not None else list(REPORT_SOURCES)
        self.output_dir: Path = self.config.reports_dir

    def discover_links_from_html(
        self,
        html: str,
        source: dict[str, Any],
        extensions: tuple[str, ...] = DOC_EXTENSIONS,
    ) -> list[ReportLink]:
        """Parse an HTML page and return prioritized downloadable document links."""
        page_url = str(source["url"])
        source_name = str(source["name"])
        agency = str(source.get("agency", "doh"))
        category = str(source.get("category", "report"))
        prio_kw = tuple(k.lower() for k in source.get("priority_keywords", ()))
        excl_kw = tuple(k.lower() for k in source.get("exclude_keywords", ()))

        soup = BeautifulSoup(html, "lxml")
        seen_urls: set[str] = set()
        links: list[ReportLink] = []

        for a in soup.find_all("a", href=True):
            abs_url = urljoin(page_url, a["href"].strip())
            parsed = urlparse(abs_url)
            if parsed.scheme not in ("http", "https"):
                continue
            path_low = unquote(parsed.path).lower()
            matched_ext = next((ext for ext in extensions if path_low.endswith(ext)), None)
            if not matched_ext:
                continue
            if abs_url in seen_urls:
                continue
            seen_urls.add(abs_url)

            link_text = " ".join(a.get_text(" ").split())
            haystack = f"{link_text} {unquote(abs_url)}".lower()
            if excl_kw and any(k in haystack for k in excl_kw):
                continue

            # Compute relevance priority score (spreadsheets boosted for machine-readability).
            score = 0
            if matched_ext in (".xlsx", ".csv"):
                score += 20
            elif matched_ext == ".xls":
                score += 15
            elif matched_ext == ".pdf":
                score += 5
            score += sum(5 for k in prio_kw if k in haystack)

            year_be = extract_year_be(f"{link_text} {unquote(parsed.path)}")
            if year_be:
                score += max(0, year_be - 2550)

            series_key = _infer_series_key(abs_url, link_text)
            links.append(
                ReportLink(
                    source_name=source_name,
                    page_url=page_url,
                    agency=agency,
                    category=category,
                    link_text=link_text or Path(unquote(parsed.path)).name,
                    file_url=abs_url,
                    file_ext=matched_ext,
                    series_key=series_key,
                    year_be=year_be,
                    priority_score=score,
                )
            )

        links.sort(
            key=lambda rl: (
                -rl.priority_score,
                -(rl.year_be or 0),
                rl.file_ext,
            )
        )
        return links

    def crawl_source(
        self,
        source: dict[str, Any],
        extensions: tuple[str, ...] = DOC_EXTENSIONS,
    ) -> list[ReportLink]:
        url = str(source["url"])
        logger.info("Crawling report page [%s]: %s", source["name"], url)
        resp = self.http.get(url, namespace="report_pages")
        if not resp.ok:
            logger.warning("Report page HTTP %s: %s", resp.status_code, url)
            return []
        html, _ = decode_text_bytes(resp.content)
        links = self.discover_links_from_html(html, source, extensions=extensions)
        logger.info("Discovered %d matching report links on [%s]", len(links), source["name"])
        return links

    def download_and_extract(
        self,
        link: ReportLink,
        max_pdf_pages: int = 12,
        save_extracted_csv: bool = True,
    ) -> tuple[ReportLink, list[dict[str, Any]]]:
        """Download a report file, verify its format, and extract structured tables."""
        parsed_tables_meta: list[dict[str, Any]] = []
        try:
            resp = self.http.get(
                link.file_url,
                headers={"Accept": "*/*"},
                namespace="report_files",
            )
            link.from_cache = resp.from_cache
            if not resp.ok:
                link.status = "http_error"
                link.error = f"HTTP {resp.status_code}"
                return link, parsed_tables_meta

            ok, reason = _verify_document_magic(link.file_ext, resp.content, resp.is_html())
            if not ok:
                link.status = "invalid_payload"
                link.error = reason
                return link, parsed_tables_meta

            src_dir = self.output_dir / link.source_name
            src_dir.mkdir(parents=True, exist_ok=True)
            short_hash = hashlib.sha256(link.file_url.encode("utf-8")).hexdigest()[:8]
            stem = Path(unquote(urlparse(link.file_url).path)).name
            fname = sanitize_filename(stem, link.file_ext, short_hash)
            out_path = src_dir / f"{short_hash}_{fname}"
            tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
            tmp_path.write_bytes(resp.content)
            tmp_path.replace(out_path)

            link.local_path = str(out_path)
            link.bytes_downloaded = len(resp.content)
            link.sha256 = hashlib.sha256(resp.content).hexdigest()
            link.status = "downloaded"
            link.scraped_at = utc_now_iso()

            extracted_dir = src_dir / "extracted"
            if save_extracted_csv:
                extracted_dir.mkdir(parents=True, exist_ok=True)

            if link.file_ext == ".csv":
                sheets = parse_csv_bytes(resp.content)
                for idx, (sheet_name, df) in enumerate(sheets, start=1):
                    csv_path = None
                    if save_extracted_csv and not df.empty:
                        csv_path = extracted_dir / f"{short_hash}_table_{idx}.csv"
                        df.to_csv(csv_path, index=False, encoding="utf-8-sig")
                        link.extracted_preview_paths.append(str(csv_path))
                    parsed_tables_meta.append(
                        {
                            "document_title": link.link_text,
                            "source_url": link.file_url,
                            "file_ext": link.file_ext,
                            "page_or_sheet": sheet_name,
                            "table_index": idx,
                            "row_count": len(df),
                            "columns": list(df.columns),
                            "extracted_csv_path": str(csv_path) if csv_path else None,
                            "year_be": link.year_be,
                            "category": link.category,
                        }
                    )
                    link.rows_extracted += len(df)
                link.tables_extracted = len(sheets)

            elif link.file_ext in (".xlsx", ".xls"):
                sheets = parse_excel_file(out_path)
                for idx, (sheet_name, df) in enumerate(sheets, start=1):
                    csv_path = None
                    if save_extracted_csv and not df.empty:
                        safe_sheet = re.sub(r"[^a-zA-Z0-9ก-๙_-]+", "_", sheet_name)[:25]
                        csv_path = extracted_dir / f"{short_hash}_{idx}_{safe_sheet}.csv"
                        df.to_csv(csv_path, index=False, encoding="utf-8-sig")
                        link.extracted_preview_paths.append(str(csv_path))
                    parsed_tables_meta.append(
                        {
                            "document_title": link.link_text,
                            "source_url": link.file_url,
                            "file_ext": link.file_ext,
                            "page_or_sheet": sheet_name,
                            "table_index": idx,
                            "row_count": len(df),
                            "columns": list(df.columns),
                            "extracted_csv_path": str(csv_path) if csv_path else None,
                            "year_be": link.year_be,
                            "category": link.category,
                        }
                    )
                    link.rows_extracted += len(df)
                link.tables_extracted = len(sheets)

            elif link.file_ext == ".pdf":
                pdf_tables = parse_pdf_tables(out_path, max_pages=max_pdf_pages)
                for page_no, t_idx, df in pdf_tables:
                    csv_path = None
                    if save_extracted_csv and not df.empty:
                        csv_path = extracted_dir / f"{short_hash}_p{page_no}_t{t_idx}.csv"
                        df.to_csv(csv_path, index=False, encoding="utf-8-sig")
                        link.extracted_preview_paths.append(str(csv_path))
                    parsed_tables_meta.append(
                        {
                            "document_title": link.link_text,
                            "source_url": link.file_url,
                            "file_ext": link.file_ext,
                            "page_or_sheet": f"page_{page_no}",
                            "table_index": t_idx,
                            "row_count": len(df),
                            "columns": list(df.columns),
                            "extracted_csv_path": str(csv_path) if csv_path else None,
                            "year_be": link.year_be,
                            "category": link.category,
                        }
                    )
                    link.rows_extracted += len(df)
                link.tables_extracted = len(pdf_tables)

            link.status = "extracted"
            logger.info(
                "Extracted [%s] %s (%d bytes, %d tables, %d rows, cache=%s)",
                link.source_name,
                out_path.name,
                link.bytes_downloaded,
                link.tables_extracted,
                link.rows_extracted,
                link.from_cache,
            )
        except Exception as exc:
            link.status = "error"
            link.error = f"{type(exc).__name__}: {exc}"
            logger.warning("Report extraction failed for %s: %s", link.file_url, exc)

        return link, parsed_tables_meta

    def crawl_and_extract(
        self,
        dry_run: bool = False,
        max_files: int = 3,
        latest_per_series: int = 1,
        include_pdf: bool = True,
        max_pdf_pages: int = 10,
    ) -> dict[str, Any]:
        """Crawl configured DOH bureau pages, select latest reports, download and parse."""
        started_at = utc_now_iso()
        extensions = DOC_EXTENSIONS if include_pdf else (".xlsx", ".xls", ".csv")
        all_discovered: list[ReportLink] = []
        selected: list[ReportLink] = []

        for source in self.sources:
            try:
                links = self.crawl_source(source, extensions=extensions)
            except Exception as exc:
                logger.warning("Failed crawling source [%s]: %s", source["name"], exc)
                continue
            all_discovered.extend(links)

            # Pick latest N per series_key to avoid downloading dozens of legacy annual files.
            per_series_counts: dict[str, int] = {}
            for rl in links:
                cnt = per_series_counts.get(rl.series_key, 0)
                if cnt >= latest_per_series:
                    continue
                per_series_counts[rl.series_key] = cnt + 1
                selected.append(rl)

        selected.sort(key=lambda r: (-r.priority_score, -(r.year_be or 0)))

        if dry_run:
            return {
                "module": "report_pdf_extractor",
                "started_at": started_at,
                "finished_at": utc_now_iso(),
                "dry_run": True,
                "discovered_count": len(all_discovered),
                "selected_count": len(selected[:max_files]),
                "links": [asdict(r) for r in selected[: max(max_files, 12)]],
                "extracted_tables": [],
                "cache_stats": self.http.cache.stats(),
            }

        extracted_tables: list[dict[str, Any]] = []
        processed: list[ReportLink] = []
        for link in selected[:max_files]:
            updated_link, tables_meta = self.download_and_extract(
                link, max_pdf_pages=max_pdf_pages
            )
            processed.append(updated_link)
            extracted_tables.extend(tables_meta)

        manifest = {
            "module": "report_pdf_extractor",
            "started_at": started_at,
            "finished_at": utc_now_iso(),
            "dry_run": False,
            "discovered_count": len(all_discovered),
            "processed_count": len(processed),
            "total_tables_extracted": len(extracted_tables),
            "total_rows_extracted": sum(t["row_count"] for t in extracted_tables),
            "links": [asdict(r) for r in processed],
            "extracted_tables": extracted_tables,
            "cache_stats": self.http.cache.stats(),
        }
        manifest_path = self.config.manifest_dir / "reports_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        manifest["manifest_path"] = str(manifest_path)
        return manifest
