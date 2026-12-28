#!/usr/bin/env python3
"""Read public TPSO construction material prices with HTTP 429 retry/backoff, local caching,
and CGD-aligned multi-province cascade (local province -> adjacent provinces -> central 10).

Backward-compatible with original CLI flags; preserves all source fields verbatim.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import pathlib
import subprocess
import sys
import time
import unicodedata
from typing import Any

BASE = "https://index-api.tpso.go.th"
DEFAULT_CACHE_DIR = pathlib.Path.home() / ".cache" / "tpso_cmiprice"


def norm(s: Any) -> str:
    return "".join(unicodedata.normalize("NFC", str(s)).casefold().split())


def vat_status(row: dict[str, Any]) -> str:
    pc, pv = row.get("priceCur"), row.get("priceVAT")
    if pc is None and pv is None:
        return "NO_PRICE"
    if pv is None:
        return "PRICE_VAT_NULL_CHECK_SOURCE"
    if pc is not None and abs(float(pv) - float(pc)) < 0.005:
        return "PRICE_EQ_PRICEVAT_CHECK_VAT"
    return "EXCL_AND_INCL_PRESENT"


def _fetch_http(path: str, payload: dict[str, Any] | None = None, max_retries: int = 4) -> Any:
    cmd = [
        "curl", "--silent", "--show-error", "--connect-timeout", "15", "--max-time", "60",
        "-w", "\n%{http_code}", BASE + path,
    ]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "--data", json.dumps(payload)]

    last_err = ""
    for attempt in range(max_retries):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            last_err = r.stderr[:300]
            time.sleep(min(2 ** (attempt + 1), 16))
            continue
        body, _, status_s = r.stdout.rpartition("\n")
        status = int(status_s) if status_s.strip().isdigit() else 0
        if status == 429 or status >= 500:
            last_err = f"HTTP {status}: {body[:200]}"
            wait_s = min(2 ** (attempt + 1) * 1.5, 20.0)
            time.sleep(wait_s)
            continue
        if status < 200 or status >= 300:
            raise ValueError(f"TPSO HTTP {status}: {body[:300]}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise ValueError(f"TPSO returned non-JSON response: {exc}") from exc
    raise ValueError(f"TPSO request failed after {max_retries} retries: {last_err}")


def fetch_cached(
    cache_key: str,
    path: str,
    payload: dict[str, Any] | None = None,
    cache_dir: pathlib.Path = DEFAULT_CACHE_DIR,
    ttl_hours: float = 24.0,
    refresh: bool = False,
) -> tuple[Any, bool]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    fp = cache_dir / f"{cache_key}.json"
    if not refresh and fp.exists():
        age_h = (time.time() - fp.stat().st_mtime) / 3600.0
        if age_h <= ttl_hours:
            return json.loads(fp.read_text(encoding="utf-8")), True
    data = _fetch_http(path, payload)
    fp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data, False


def resolve_province(master: dict[str, Any], raw_name: str) -> dict[str, Any]:
    name = raw_name.removeprefix("จังหวัด").removeprefix("จ.").strip()
    if name in ("กรุงเทพมหานคร", "กรุงเทพ", "กทม.", "กทม"):
        name = "ส่วนกลาง"
    choices = [x for x in master["types"] if norm(name) in (norm(x["code"]), norm(x["name"]))]
    if len(choices) != 1:
        raise ValueError(f"Province {raw_name!r} not uniquely matched; inspect master.json")
    return choices[0]


def fetch_province_month(
    master: dict[str, Any],
    prov_name: str,
    year: int | None = None,
    month: int | None = None,
    cache_dir: pathlib.Path = DEFAULT_CACHE_DIR,
    ttl_hours: float = 24.0,
    refresh: bool = False,
    sleep_s: float = 0.0,
) -> dict[str, Any]:
    province = resolve_province(master, prov_name)
    latest = year is None
    if latest:
        periods = [x for x in master["dataAvailablePeriods"] if x.get("periodType") == "month"]
        end = max(periods, key=lambda x: (x["endYear"], x["endPeriod"]))
        y, m = int(end["endYear"]), int(end["endPeriod"])
    else:
        y = int(year + 543 if year < 2400 else year)
        m = int(month or 1)

    attempts = []
    rows: list[dict[str, Any]] = []
    from_cache = False
    for step in range(12 if latest else 1):
        if step > 0 and sleep_s > 0:
            time.sleep(sleep_s)
        payload = {"year": y, "month": m, "type": int(province["code"])}
        data, hit = fetch_cached(
            f"cmi_{province['code']}_{y}_{m:02d}",
            "/OpenApi/CmiPrice/Month",
            payload,
            cache_dir=cache_dir,
            ttl_hours=ttl_hours,
            refresh=refresh,
        )
        from_cache = from_cache or hit
        if not isinstance(data, list):
            raise ValueError("Unexpected prices schema: expected array")
        attempts.append({"request": payload, "count": len(data), "cached": hit})
        if data:
            required = {"commodityCode", "commodityNameTH", "unitName", "curYear", "curMonth", "type", "priceCur", "priceVAT"}
            for r in data:
                if not isinstance(r, dict) or not required <= r.keys():
                    raise ValueError("Unexpected row schema")
                if str(r["type"]) != province["code"] or int(r["curYear"]) != y or int(r["curMonth"]) != m:
                    raise ValueError("Response province/period mismatch")
            rows = data
            break
        if not latest:
            break
        m -= 1
        if m == 0:
            y -= 1
            m = 12

    return {"province": province, "year": y, "month": m, "attempts": attempts, "rows": rows, "cached": from_cache}


def match_rows(rows: list[dict[str, Any]], queries: list[str], codes: list[str]) -> list[dict[str, Any]]:
    if not queries and not codes:
        return rows
    code_set = {str(c).strip() for c in codes if str(c).strip()}
    q_list = [q.split() for q in queries if q.strip()]
    out = []
    for r in rows:
        nm = norm(r.get("commodityNameTH", ""))
        if str(r.get("commodityCode", "")) in code_set or any(all(norm(w) in nm for w in qw) for qw in q_list):
            out.append(r)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--province", help="Primary province name or TPSO type code")
    p.add_argument("--fallback-provinces", help="Comma-separated adjacent/fallback provinces (e.g. 'นครราชสีมา,ขอนแก่น,ส่วนกลาง')")
    p.add_argument("--cgd-cascade", action="store_true", help="Also check ส่วนกลาง (10) after primary & fallback provinces")
    p.add_argument("--year", type=int, help="Buddhist or Gregorian year")
    p.add_argument("--month", type=int)
    p.add_argument("--query", action="append", default=[], help="Repeat for OR search; words within each query use AND")
    p.add_argument("--code", action="append", default=[], help="Exact commodity code; repeat for OR")
    p.add_argument("--master", action="store_true")
    p.add_argument("--cache-dir", type=pathlib.Path, default=DEFAULT_CACHE_DIR)
    p.add_argument("--cache-ttl-hours", type=float, default=24.0)
    p.add_argument("--refresh", action="store_true", help="Bypass local cache and fetch live")
    p.add_argument("--sleep", type=float, default=0.6, help="Delay (s) between uncached multi-province requests")
    p.add_argument("--out", required=True)
    a = p.parse_args()

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    master, m_hit = fetch_cached(
        "master_data", "/OpenApi/CmiPrice/Month/MasterData",
        cache_dir=a.cache_dir, ttl_hours=a.cache_ttl_hours, refresh=a.refresh,
    )
    if not isinstance(master, dict) or not isinstance(master.get("types"), list):
        raise ValueError("Unexpected master schema")
    (out / "master.json").write_text(json.dumps(master, ensure_ascii=False, indent=2), encoding="utf-8")
    if a.master:
        print(json.dumps(master, ensure_ascii=False))
        return
    if not a.province:
        p.error("--province is required")
    if (a.year is None) != (a.month is None):
        p.error("Supply both --year and --month, or neither for latest")
    if a.month is not None and not 1 <= a.month <= 12:
        p.error("month must be 1..12")

    prov_list = [a.province]
    if a.fallback_provinces:
        prov_list.extend(x.strip() for x in a.fallback_provinces.split(",") if x.strip())
    if a.cgd_cascade:
        prov_list.append("ส่วนกลาง")

    # Dedupe preserving order
    seen_codes: set[str] = set()
    ordered_provs: list[tuple[str, str]] = []
    for idx, pn in enumerate(prov_list):
        pr = resolve_province(master, pn)
        if pr["code"] in seen_codes:
            continue
        seen_codes.add(pr["code"])
        tier = "LOCAL_PROVINCE" if idx == 0 else ("CENTRAL_10" if pr["code"] == "10" else "ADJACENT_PROVINCE")
        ordered_provs.append((pr["name"], tier))

    all_rows: list[dict[str, Any]] = []
    selected: list[dict[str, Any]] = []
    prov_reports: list[dict[str, Any]] = []

    for i, (pn, tier) in enumerate(ordered_provs):
        if i > 0 and a.sleep > 0:
            time.sleep(a.sleep)
        res = fetch_province_month(
            master, pn, year=a.year, month=a.month,
            cache_dir=a.cache_dir, ttl_hours=a.cache_ttl_hours,
            refresh=a.refresh, sleep_s=a.sleep,
        )
        mrows = match_rows(res["rows"], a.query, a.code)
        for r in mrows:
            rec = dict(r)
            rec["source_tier"] = tier
            rec["vat_status"] = vat_status(r)
            selected.append(rec)
        all_rows.extend(res["rows"])
        prov_reports.append({
            "province": res["province"],
            "tier": tier,
            "year": res["year"],
            "month": res["month"],
            "cached": res["cached"],
            "total_rows": len(res["rows"]),
            "matched_rows": len(mrows),
            "attempts": res["attempts"],
        })

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    first = prov_reports[0]
    meta = {
        "source": BASE + "/OpenApi/CmiPrice/Month",
        "fetched_at_utc": now,
        "province": first["province"],
        "year": first["year"],
        "month": first["month"],
        "latest_requested": a.year is None,
        "master_cached": m_hit,
        "provinces_checked": prov_reports,
        "total_rows": first["total_rows"],
        "total_rows_all_provinces": len(all_rows),
        "matched_rows": len(selected),
        "queries": a.query,
        "codes": a.code,
    }
    (out / "raw.json").write_text(json.dumps({"metadata": meta, "rows": all_rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "results.json").write_text(json.dumps({"metadata": meta, "rows": selected}, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["source_tier", "typeName", "commodityCode", "commodityNameTH", "unitName", "priceCur", "priceVAT", "vat_status", "curMonth", "curYear", "createdAt"]
    with (out / "results.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(selected)

    def cell(x: Any) -> str:
        return str(x).replace("|", "\\|").replace("\n", " ")

    def price(x: Any) -> str:
        return "ไม่มีข้อมูล" if x is None else format(x, ",.2f")

    lines = [
        f"จังหวัดหลัก: {first['province']['name']} | เดือน {first['month']}/{first['year']} | ตรวจ {len(prov_reports)} พื้นที่ | ดึงข้อมูล {now}",
        f"พบ {len(selected)} รายการ (รวมทุกพื้นที่ที่ตรวจ)",
        "",
        "| ระดับแหล่ง | จังหวัด | รหัส | รายการตาม TPSO | หน่วย | priceCur | priceVAT | สถานะ VAT |",
        "|---|---|---|---|---|---:|---:|---|",
    ]
    lines += [
        "| " + " | ".join([
            r["source_tier"], cell(r["typeName"]), cell(r["commodityCode"]), cell(r["commodityNameTH"]),
            cell(r["unitName"]), price(r["priceCur"]), price(r["priceVAT"]), r["vat_status"],
        ]) + " |"
        for r in selected
    ]
    if not selected:
        lines += ["", "ไม่พบรายการที่ตรงเงื่อนไข"]
    (out / "table.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
