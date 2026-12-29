"""Economic Research & Applied Logistics Analytics built on DuckDB.

Computes 5 empirical analyses strictly from verified official Thai datasets in DuckDB:
1. Nong Khai & Mukdahan Value-to-Volume Divergence (trade value vs loaded trucks / AADT)
2. First Thai-Lao Friendship Bridge Empty Backhaul Ratio (Oct 2565 - Sep 2569)
3. High-Frequency Heavy Traffic (>4-wheel) Pulse & Laem Chabang TEU 24-month cycle
4. Highway Fleet Composition Economics (4w / 6w / 10w / trailer shift: 2562 vs 2568)
5. Weigh Station Regulatory Avoidance Check & Material Slowdown Screening
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from backend.config import DEFAULT_DB_PATH
from backend.etl_pipeline import get_db_lock

THAI_WEEKDAY_SHORT = {0: "จ.", 1: "อ.", 2: "พ.", 3: "พฤ.", 4: "ศ.", 5: "ส.", 6: "อา."}
THAI_MONTH_SHORT = {
    1: "ม.ค.",
    2: "ก.พ.",
    3: "มี.ค.",
    4: "เม.ย.",
    5: "พ.ค.",
    6: "มิ.ย.",
    7: "ก.ค.",
    8: "ส.ค.",
    9: "ก.ย.",
    10: "ต.ค.",
    11: "พ.ย.",
    12: "ธ.ค.",
}


def _clean_num(val: Any, digits: int = 2) -> float | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    return round(float(val), digits)


def _short_period(yr_be: int, mo: int) -> str:
    return f"{THAI_MONTH_SHORT.get(int(mo), str(mo))} {str(int(yr_be))[-2:]}"


def compute_economics_report(db_path: Path = DEFAULT_DB_PATH) -> dict[str, Any]:
    lock = get_db_lock(db_path)
    with lock, duckdb.connect(str(db_path)) as conn:
        # --- 1. Nong Khai Value-to-Volume Divergence ---
        trade_df = conn.execute(
            """
            SELECT year_be, month_num, period_label, value, yoy_pct, source_url
            FROM corridor_monthly_indicators
            WHERE route_id = '2' AND indicator_code = 'nongkhai_trade_monthly'
            ORDER BY year_be, month_num
            """
        ).df()

        trucks_df = conn.execute(
            """
            SELECT year_be, month_num, period_label,
                   loaded_in, loaded_out, empty_in, empty_out,
                   total_loaded, total_empty,
                   inbound_empty_pct, outbound_empty_pct, total_empty_pct,
                   source_url
            FROM border_bridge_trucks_detail
            WHERE route_id = '2'
            ORDER BY year_be, month_num
            """
        ).df()

        nk_divergence: list[dict[str, Any]] = []
        nk_backhaul: list[dict[str, Any]] = []
        nk_trade_source = trade_df["source_url"].iloc[0] if not trade_df.empty else None
        nk_truck_source = trucks_df["source_url"].iloc[0] if not trucks_df.empty else None

        if not trade_df.empty and not trucks_df.empty:
            merged = pd.merge(
                trade_df[["year_be", "month_num", "value", "yoy_pct"]],
                trucks_df[["year_be", "month_num", "total_loaded", "loaded_in", "loaded_out"]],
                on=["year_be", "month_num"],
                how="inner",
            ).sort_values(["year_be", "month_num"])
            merged["v_per_truck"] = merged["value"] / merged["total_loaded"].where(merged["total_loaded"] > 0)
            for r in merged.tail(36).itertuples():
                nk_divergence.append(
                    {
                        "period": _short_period(int(r.year_be), int(r.month_num)),
                        "year_be": int(r.year_be),
                        "month_num": int(r.month_num),
                        "trade_m_thb": _clean_num(r.value, 1),
                        "trade_yoy_pct": _clean_num(r.yoy_pct, 1),
                        "loaded_trucks": _clean_num(r.total_loaded, 0),
                        "value_per_truck_m_thb": _clean_num(r.v_per_truck, 3),
                    }
                )

        # Latest vs same-month-prior-year implied value per truck
        nk_vpt_summary: dict[str, Any] = {}
        if len(nk_divergence) >= 13:
            latest = nk_divergence[-1]
            prev = next(
                (
                    x
                    for x in nk_divergence
                    if x["year_be"] == latest["year_be"] - 1 and x["month_num"] == latest["month_num"]
                ),
                None,
            )
            if prev and prev["value_per_truck_m_thb"] and latest["value_per_truck_m_thb"]:
                vpt_yoy = (
                    (latest["value_per_truck_m_thb"] - prev["value_per_truck_m_thb"])
                    / prev["value_per_truck_m_thb"]
                ) * 100.0
                trk_yoy = (
                    (latest["loaded_trucks"] - prev["loaded_trucks"]) / prev["loaded_trucks"]
                ) * 100.0
                nk_vpt_summary = {
                    "latest_period": latest["period"],
                    "latest_vpt_m_thb": latest["value_per_truck_m_thb"],
                    "prev_vpt_m_thb": prev["value_per_truck_m_thb"],
                    "vpt_yoy_pct": round(vpt_yoy, 1),
                    "trade_yoy_pct": latest["trade_yoy_pct"],
                    "trucks_yoy_pct": round(trk_yoy, 1),
                }

        for r in trucks_df.tail(36).itertuples():
            nk_backhaul.append(
                {
                    "period": _short_period(int(r.year_be), int(r.month_num)),
                    "year_be": int(r.year_be),
                    "month_num": int(r.month_num),
                    "loaded_in": _clean_num(r.loaded_in, 0),
                    "loaded_out": _clean_num(r.loaded_out, 0),
                    "empty_in": _clean_num(r.empty_in, 0),
                    "empty_out": _clean_num(r.empty_out, 0),
                    "inbound_empty_pct": _clean_num(r.inbound_empty_pct, 1),
                    "outbound_empty_pct": _clean_num(r.outbound_empty_pct, 1),
                    "total_empty_pct": _clean_num(r.total_empty_pct, 1),
                }
            )

        backhaul_summary: dict[str, Any] = {}
        if nk_backhaul:
            last12 = nk_backhaul[-12:]
            latest_bh = nk_backhaul[-1]
            backhaul_summary = {
                "latest_period": latest_bh["period"],
                "latest_inbound_empty_pct": latest_bh["inbound_empty_pct"],
                "latest_outbound_empty_pct": latest_bh["outbound_empty_pct"],
                "latest_total_empty_pct": latest_bh["total_empty_pct"],
                "avg_12m_inbound_empty_pct": round(
                    sum(x["inbound_empty_pct"] or 0 for x in last12) / len(last12), 1
                ),
                "avg_12m_outbound_empty_pct": round(
                    sum(x["outbound_empty_pct"] or 0 for x in last12) / len(last12), 1
                ),
            }

        # --- 2. Mukdahan Transit Trade (2561-2569) vs Route 212 AADT Heavy ---
        mdh_df = conn.execute(
            """
            SELECT year_be, month_num, period_label, value, yoy_pct, is_ytd_partial, source_url
            FROM corridor_monthly_indicators
            WHERE route_id = '212' AND indicator_code = 'mukdahan_transit_trade'
            ORDER BY year_be, COALESCE(month_num, 12)
            """
        ).df()
        r212_aadt = conn.execute(
            """
            SELECT year_be,
                   SUM(COALESCE(heavy_truck,0) + COALESCE(semi_trailer,0) + COALESCE(full_trailer,0)) AS heavy_sum,
                   COUNT(*) AS sections
            FROM aadt_traffic_counts
            WHERE route_id = '212'
            GROUP BY year_be
            ORDER BY year_be
            """
        ).df()
        r212_map = {int(r.year_be): float(r.heavy_sum) for r in r212_aadt.itertuples()}
        mukdahan_series = []
        for r in mdh_df.itertuples():
            yr = int(r.year_be)
            mukdahan_series.append(
                {
                    "period": r.period_label.replace("2569 (ม.ค.-ส.ค.69)", "ม.ค.–ส.ค. 69").replace("ทั้งปี ", "ปี "),
                    "year_be": yr,
                    "transit_m_thb": _clean_num(r.value, 0),
                    "yoy_pct": _clean_num(r.yoy_pct, 1),
                    "is_partial": bool(r.is_ytd_partial),
                    "heavy_aadt": _clean_num(r212_map.get(yr), 0),
                }
            )

        # --- 3. High-Frequency EXAT (>4-wheel) + Laem Chabang 24M TEU ---
        exat_df = conn.execute(
            """
            SELECT obs_date, all_vehicles, four_wheel_vehicles, heavy_other_vehicles, source_url
            FROM daily_road_traffic_2569
            WHERE metric_group = 'exat_expressways' AND all_vehicles > 0
            ORDER BY obs_date DESC LIMIT 28
            """
        ).df()
        exat_daily = []
        wkday_heavy: list[float] = []
        wkend_heavy: list[float] = []
        if not exat_df.empty:
            exat_df = exat_df.sort_values("obs_date")
            for r in exat_df.itertuples():
                d = pd.to_datetime(r.obs_date)
                wd = int(d.weekday())
                is_we = wd >= 5
                hv = float(r.heavy_other_vehicles or 0)
                if is_we:
                    wkend_heavy.append(hv)
                else:
                    wkday_heavy.append(hv)
                exat_daily.append(
                    {
                        "date": d.strftime("%Y-%m-%d"),
                        "label": f"{d.day} {THAI_MONTH_SHORT[d.month]}",
                        "weekday": THAI_WEEKDAY_SHORT[wd],
                        "is_weekend": is_we,
                        "all_vehicles": _clean_num(r.all_vehicles, 0),
                        "heavy_other": _clean_num(hv, 0),
                        "heavy_share_pct": round((hv / float(r.all_vehicles)) * 100.0, 2)
                        if r.all_vehicles and r.all_vehicles > 0
                        else None,
                    }
                )

        lcb_df = conn.execute(
            """
            SELECT year_be, month_num, value, yoy_pct, source_url
            FROM corridor_monthly_indicators
            WHERE route_id = '7' AND indicator_code = 'lcb_teu_monthly'
            ORDER BY year_be, month_num
            """
        ).df()
        lcb_series = [
            {
                "period": _short_period(int(r.year_be), int(r.month_num)),
                "year_be": int(r.year_be),
                "month_num": int(r.month_num),
                "teu": _clean_num(r.value, 0),
                "yoy_pct": _clean_num(r.yoy_pct, 1),
            }
            for r in lcb_df.tail(24).itertuples()
        ]

        # --- 4. Fleet Composition Economics (2562 pre-COVID vs 2568 latest) ---
        fleet_df = conn.execute(
            """
            SELECT
                CASE WHEN route_id IN ('212', '2', 'M7', '7', '4') THEN
                    CASE WHEN route_id = 'M7' THEN '7' ELSE route_id END
                ELSE 'OTHER' END AS grp,
                year_be,
                SUM(COALESCE(light_truck, 0)) AS w4,
                SUM(COALESCE(medium_truck, 0)) AS w6,
                SUM(COALESCE(heavy_truck, 0)) AS w10,
                SUM(COALESCE(semi_trailer, 0) + COALESCE(full_trailer, 0)) AS trailers
            FROM aadt_traffic_counts
            WHERE year_be IN (2562, 2568)
            GROUP BY 1, 2
            """
        ).df()
        nat_df = conn.execute(
            """
            SELECT year_be,
                   SUM(COALESCE(light_truck, 0)) AS w4,
                   SUM(COALESCE(medium_truck, 0)) AS w6,
                   SUM(COALESCE(heavy_truck, 0)) AS w10,
                   SUM(COALESCE(semi_trailer, 0) + COALESCE(full_trailer, 0)) AS trailers
            FROM aadt_traffic_counts
            WHERE year_be IN (2562, 2568)
            GROUP BY 1
            """
        ).df()

        def _share_dict(row: pd.Series) -> dict[str, float]:
            tot = float(row["w4"] + row["w6"] + row["w10"] + row["trailers"])
            if tot <= 0:
                return {"w4_pct": 0.0, "w6_pct": 0.0, "w10_pct": 0.0, "trailer_pct": 0.0, "total_trucks": 0.0}
            return {
                "w4_pct": round((float(row["w4"]) / tot) * 100.0, 1),
                "w6_pct": round((float(row["w6"]) / tot) * 100.0, 1),
                "w10_pct": round((float(row["w10"]) / tot) * 100.0, 1),
                "trailer_pct": round((float(row["trailers"]) / tot) * 100.0, 1),
                "total_trucks": round(tot, 0),
            }

        labels_th = {
            "7": "ทล.7 / M7 แหลมฉบัง",
            "2": "ทล.2 หนองคาย",
            "4": "ทล.4 สะเดา",
            "212": "ทล.212 มุกดาหาร",
            "ALL": "ค่าเฉลี่ยทั้งประเทศ",
        }
        fleet_comparison: list[dict[str, Any]] = []
        for code in ["7", "2", "4", "212", "ALL"]:
            sub = nat_df if code == "ALL" else fleet_df[fleet_df["grp"] == code]
            r68 = sub[sub["year_be"] == 2568]
            r62 = sub[sub["year_be"] == 2562]
            if r68.empty:
                continue
            s68 = _share_dict(r68.iloc[0])
            s62 = _share_dict(r62.iloc[0]) if not r62.empty else None
            fleet_comparison.append(
                {
                    "code": code,
                    "label_th": labels_th[code],
                    "y2568": s68,
                    "y2562": s62,
                    "trailer_delta_pp": round(s68["trailer_pct"] - s62["trailer_pct"], 1) if s62 else None,
                }
            )

        # --- 5. Weigh Station Comparison & Material Slowdowns ---
        ws_comp_df = conn.execute(
            """
            SELECT
                CASE WHEN COALESCE(weight_station_count, 0) > 0 THEN 'with_station' ELSE 'no_station' END AS bucket,
                COUNT(*) AS route_count,
                ROUND(AVG(heavy_share_latest_pct), 2) AS avg_heavy_share_pct,
                ROUND(MEDIAN(heavy_share_latest_pct), 2) AS median_heavy_share_pct,
                ROUND(MEDIAN(freight_momentum_pct), 2) AS median_momentum_pct,
                ROUND(AVG(heavy_latest_total), 0) AS avg_heavy_volume
            FROM corridor_pulse_scores
            WHERE heavy_latest_total IS NOT NULL AND heavy_latest_total >= 100
            GROUP BY 1
            """
        ).df()
        weigh_station_check = []
        for r in ws_comp_df.itertuples():
            weigh_station_check.append(
                {
                    "bucket": r.bucket,
                    "label_th": "สายทางที่มีด่านชั่งน้ำหนัก" if r.bucket == "with_station" else "สายทางที่ไม่มีด่านชั่ง (หรือสายรอง)",
                    "route_count": int(r.route_count),
                    "avg_heavy_share_pct": _clean_num(r.avg_heavy_share_pct, 1),
                    "median_heavy_share_pct": _clean_num(r.median_heavy_share_pct, 1),
                    "median_momentum_pct": _clean_num(r.median_momentum_pct, 1),
                    "avg_heavy_volume": _clean_num(r.avg_heavy_volume, 0),
                }
            )

        material_drops_df = conn.execute(
            """
            SELECT route_id, corridor_name_en, latest_year_be, heavy_baseline_avg, heavy_latest,
                   heavy_change_pct, classification
            FROM traffic_anomalies
            WHERE scope = 'corridor' AND heavy_baseline_avg >= 1000
            ORDER BY heavy_change_pct ASC
            LIMIT 8
            """
        ).df()
        material_drops = [
            {
                "route_id": r.route_id,
                "name": r.corridor_name_en,
                "year_be": int(r.latest_year_be),
                "heavy_baseline_avg": _clean_num(r.heavy_baseline_avg, 0),
                "heavy_latest": _clean_num(r.heavy_latest, 0),
                "heavy_change_pct": _clean_num(r.heavy_change_pct, 1),
                "classification": r.classification,
            }
            for r in material_drops_df.itertuples()
        ]

    # Build sparkline maps for main workbench cards (latest 12 months)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "nongkhai_divergence": {
            "summary": nk_vpt_summary,
            "series": nk_divergence,
            "trade_source_url": nk_trade_source,
            "truck_source_url": nk_truck_source,
        },
        "nongkhai_empty_backhaul": {
            "summary": backhaul_summary,
            "series": nk_backhaul,
            "source_url": nk_truck_source,
        },
        "mukdahan_divergence": {
            "series": mukdahan_series,
            "source_url": mdh_df["source_url"].iloc[0] if not mdh_df.empty else None,
        },
        "high_freq_pulse": {
            "weekday_avg_heavy": round(sum(wkday_heavy) / len(wkday_heavy), 0) if wkday_heavy else None,
            "weekend_avg_heavy": round(sum(wkend_heavy) / len(wkend_heavy), 0) if wkend_heavy else None,
            "exat_daily_28d": exat_daily,
            "lcb_teu_24m": lcb_series,
            "lcb_source_url": lcb_df["source_url"].iloc[0] if not lcb_df.empty else None,
        },
        "fleet_composition": {
            "corridors": fleet_comparison,
        },
        "weigh_station_check": {
            "buckets": weigh_station_check,
            "material_slowdowns": material_drops,
        },
    }
