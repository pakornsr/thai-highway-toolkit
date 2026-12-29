"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useState } from "react";
import { ArrowUpRight, Loader2, RefreshCw } from "lucide-react";
import EconomicsView from "@/components/EconomicsView";
import HighwayShield from "@/components/HighwayShield";
import MiniSparkline from "@/components/MiniSparkline";
import type {
  CorridorMonthlyIndicator,
  CorridorPulse,
  EconomicsReport,
  ExecutiveBriefResponse,
  Live2569Response,
  MapLayersResponse,
  RoadworkAlertPoint,
  ScraperStatusResponse,
} from "@/types/api";

const ThailandSupplyMap = dynamic(
  () => import("@/components/ThailandSupplyMap"),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-full items-center justify-center bg-[#EDEDE8] text-xs text-muted">
        กำลังโหลดแผนที่...
      </div>
    ),
  }
);

type AppView = "map" | "economics";
type RailTab = "routes" | "alerts" | "sources";

const HUB_TH: Record<string, string> = {
  "212": "มุกดาหาร",
  "2": "หนองคาย",
  "7": "แหลมฉบัง",
  "4": "สะเดา",
};

const SUB_TH: Record<string, string> = {
  "212": "สะพานมิตรภาพฯ แห่งที่ 2",
  "2": "ถนนมิตรภาพ ข้ามไปเวียงจันทน์",
  "7": "มอเตอร์เวย์สาย 7 ไปท่าเรือ",
  "4": "ถนนเพชรเกษม ชายแดนมาเลเซีย",
};

const SOURCE_NAME_TH: Record<string, string> = {
  live_2569: "ข้อมูลรายวันและรายเดือน 2569",
  roadwork: "เหตุการณ์บนถนนและข่าว ทล.",
  gis_xhr: "ด่านชั่งน้ำหนัก",
  open_data: "สถิติจราจรรายปี ทล.",
  weight_reports: "ไฟล์รายงาน PDF และ Excel",
};

const CAT_TH: Record<string, string> = {
  road_closure: "ปิดถนน",
  bridge_repair: "ซ่อมสะพาน",
  lane_diversion: "ปิดเบี่ยง",
  construction: "ก่อสร้าง",
  maintenance: "ซ่อมบำรุง",
  flood: "น้ำท่วม",
  accident: "อุบัติเหตุ",
};

function fmtNum(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toLocaleString("th-TH", { maximumFractionDigits: digits });
}

function cleanPeriod(raw: string): string {
  return raw
    .replace("2569 (ม.ค.-ส.ค.69)", "ม.ค.–ส.ค. 69")
    .replace(" 2569", " 69")
    .replace(" 2568", " 68");
}

function fmtThaiDate(isoOrDate: string | null | undefined): string {
  if (!isoOrDate) return "–";
  try {
    const dt =
      isoOrDate.length === 10
        ? new Date(`${isoOrDate}T00:00:00+07:00`)
        : new Date(isoOrDate);
    return dt.toLocaleDateString("th-TH", {
      day: "numeric",
      month: "short",
    });
  } catch {
    return isoOrDate;
  }
}

function fmtShortTs(iso: string | null): string {
  if (!iso) return "ยังไม่เคยดึง";
  try {
    return new Date(iso).toLocaleString("th-TH", {
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

function pickPrimaryIndicator(
  indicators: CorridorMonthlyIndicator[] | undefined,
  routeId: string
): CorridorMonthlyIndicator | null {
  if (!indicators || indicators.length === 0) return null;
  if (routeId === "7") {
    return indicators.find((i) => i.indicator_code === "lcb_teu_monthly") ?? indicators[0];
  }
  if (routeId === "2") {
    return indicators.find((i) => i.indicator_code === "nongkhai_trade_monthly") ?? indicators[0];
  }
  return indicators[0];
}

function fmtIndicatorShortVal(ind: CorridorMonthlyIndicator): string {
  if (ind.value === null) return "–";
  if (ind.unit_th === "ล้านบาท") {
    return `${fmtNum(ind.value, 0)} ลบ.`;
  }
  return `${fmtNum(ind.value, 0)} ${ind.unit_th ?? ""}`.trim();
}

export default function DashboardClient() {
  const [view, setView] = useState<AppView>("map");
  const [tab, setTab] = useState<RailTab>("routes");
  const [alertFilter, setAlertFilter] = useState<"all" | "roadwork" | "accident" | "drop">("all");

  const [statusData, setStatusData] = useState<ScraperStatusResponse | null>(null);
  const [corridors, setCorridors] = useState<CorridorPulse[]>([]);
  const [mapLayers, setMapLayers] = useState<MapLayersResponse | null>(null);
  const [brief, setBrief] = useState<ExecutiveBriefResponse | null>(null);
  const [live2569, setLive2569] = useState<Live2569Response | null>(null);
  const [economics, setEconomics] = useState<EconomicsReport | null>(null);
  const [econLoading, setEconLoading] = useState(false);

  const [selectedRouteId, setSelectedRouteId] = useState<string | null>(null);
  const [focusPoint, setFocusPoint] = useState<{
    lat: number;
    lon: number;
    zoom?: number;
    key: number;
  } | null>(null);
  const [syncingJobs, setSyncingJobs] = useState<Record<string, boolean>>({});
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [lastTriggerNote, setLastTriggerNote] = useState<string | null>(null);

  const fetchAll = useCallback(async () => {
    try {
      setEconLoading(true);
      const [stRes, corRes, mapRes, brRes, liveRes, econRes] = await Promise.all([
        fetch("/api/scrapers/status?limit=30", { cache: "no-store" }),
        fetch("/api/pulse/corridors?priority_only=true", { cache: "no-store" }),
        fetch("/api/map/layers", { cache: "no-store" }),
        fetch("/api/pulse/brief", { cache: "no-store" }),
        fetch("/api/pulse/live2569", { cache: "no-store" }),
        fetch("/api/pulse/economics", { cache: "no-store" }),
      ]);
      if (!stRes.ok || !corRes.ok || !mapRes.ok || !brRes.ok || !liveRes.ok || !econRes.ok) {
        throw new Error(
          `โหลดข้อมูลไม่สำเร็จ (${stRes.status}/${liveRes.status}/${econRes.status})`
        );
      }
      const [stJson, corJson, mapJson, brJson, liveJson, econJson] = await Promise.all([
        stRes.json() as Promise<ScraperStatusResponse>,
        corRes.json() as Promise<{ corridors: CorridorPulse[] }>,
        mapRes.json() as Promise<MapLayersResponse>,
        brRes.json() as Promise<ExecutiveBriefResponse>,
        liveRes.json() as Promise<Live2569Response>,
        econRes.json() as Promise<EconomicsReport>,
      ]);
      setStatusData(stJson);
      setCorridors(corJson.corridors);
      setMapLayers(mapJson);
      setBrief(brJson);
      setLive2569(liveJson);
      setEconomics(econJson);
      setErrorMsg(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "เชื่อมต่อเซิร์ฟเวอร์ไม่ได้");
    } finally {
      setEconLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchAll();
    const id = setInterval(fetchAll, 45000);
    return () => clearInterval(id);
  }, [fetchAll]);

  const handleSync = useCallback(
    async (jobName: string) => {
      const slowJobs = new Set(["live_2569_pulse", "heavy_open_data", "heavy_reports"]);
      const runBg = slowJobs.has(jobName);
      setSyncingJobs((p) => ({ ...p, [jobName]: true }));
      setLastTriggerNote(
        runBg ? "กำลังอัปเดตข้อมูล (ใช้เวลาไม่เกิน 1 นาที)" : "กำลังดึงข้อมูล..."
      );
      try {
        const res = await fetch("/api/scrapers/trigger", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job_name: jobName, background: runBg }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = (await res.json()) as {
          mode: "sync" | "background";
          results: Array<{
            status: string;
            rows_added: number;
            http_status_code: number | null;
            duration_ms: number;
          }>;
        };
        if (data.mode === "background") {
          setLastTriggerNote("เริ่มดึงข้อมูลแล้ว ระบบจะรีเฟรชตัวเลขให้อัตโนมัติ");
          setTimeout(() => void fetchAll(), 4000);
          setTimeout(() => void fetchAll(), 15000);
          setTimeout(() => void fetchAll(), 35000);
        } else {
          const r = data.results[0];
          if (r) {
            setLastTriggerNote(
              r.status === "Changed"
                ? `อัปเดตแล้ว เพิ่ม ${r.rows_added} รายการ`
                : r.status === "Success"
                ? "ตรวจสอบแล้ว ไม่มีรายการใหม่"
                : `ดึงไม่สำเร็จ (HTTP ${r.http_status_code ?? "-"})`
            );
          }
          await fetchAll();
        }
      } catch (err) {
        setLastTriggerNote(
          `ดึงไม่สำเร็จ: ${err instanceof Error ? err.message : "error"}`
        );
      } finally {
        setSyncingJobs((p) => {
          const n = { ...p };
          delete n[jobName];
          return n;
        });
      }
    },
    [fetchAll]
  );

  const liveAlerts: RoadworkAlertPoint[] = mapLayers?.roadwork_alerts ?? [];
  const filteredLiveAlerts = liveAlerts.filter((a) => {
    if (alertFilter === "roadwork") return a.is_maintenance_related || a.is_weather_related;
    if (alertFilter === "accident") return a.event_category === "accident";
    if (alertFilter === "drop") return false;
    return true;
  });
  const dropAnomalies = brief?.top_priority_anomalies ?? [];
  const showDrops = alertFilter === "all" || alertFilter === "drop";

  const exatLatest = live2569?.daily_road_latest?.find(
    (d) => d.metric_group === "exat_expressways"
  );
  const dohDailyLatest = live2569?.daily_road_latest?.find(
    (d) => d.metric_group === "doh_10_points"
  );
  const trafficIdx = live2569?.traffic_index;

  const sparkForRoute = (routeId: string): { vals: number[]; color: string } | null => {
    if (!economics) return null;
    if (routeId === "7") {
      const vals = economics.high_freq_pulse.lcb_teu_24m
        .slice(-12)
        .map((x) => x.teu)
        .filter((v): v is number => v !== null);
      return vals.length >= 2 ? { vals, color: "#1D4ED8" } : null;
    }
    if (routeId === "2") {
      const vals = economics.nongkhai_divergence.series
        .slice(-12)
        .map((x) => x.trade_m_thb)
        .filter((v): v is number => v !== null);
      return vals.length >= 2 ? { vals, color: "#006B3F" } : null;
    }
    if (routeId === "212") {
      const vals = economics.mukdahan_divergence.series
        .map((x) => x.transit_m_thb)
        .filter((v): v is number => v !== null);
      return vals.length >= 2 ? { vals, color: "#006B3F" } : null;
    }
    return null;
  };

  return (
    <div className="flex h-[100dvh] flex-col overflow-hidden bg-white">
      {/* Flat editorial top bar (48px, zero icon boxes, zero pill toggles) */}
      <header className="flex h-[48px] shrink-0 items-center justify-between gap-4 border-b border-[#D8D8D2] bg-white px-4 sm:px-6">
        <div className="flex h-full items-center gap-6 min-w-0">
          <h1 className="shrink-0 text-[15px] font-bold tracking-tight text-ink">
            ทางหลวงไทย
          </h1>
          <nav className="flex h-full items-stretch gap-5 text-[13px]">
            <button
              type="button"
              onClick={() => setView("map")}
              className={`border-b-2 pt-0.5 font-medium transition ${
                view === "map"
                  ? "border-ink text-ink"
                  : "border-transparent text-subtle hover:text-ink"
              }`}
            >
              แผนที่
            </button>
            <button
              type="button"
              onClick={() => setView("economics")}
              className={`border-b-2 pt-0.5 font-medium transition ${
                view === "economics"
                  ? "border-ink text-ink"
                  : "border-transparent text-subtle hover:text-ink"
              }`}
            >
              ตัวเลขเศรษฐกิจ
            </button>
          </nav>
        </div>

        <div className="flex items-center gap-4 text-[11.5px] text-muted tabular-nums">
          {trafficIdx && (
            <span className="hidden sm:inline">
              อัปเดต {fmtShortTs(trafficIdx.observed_at)}
            </span>
          )}
          {trafficIdx && (
            <span className="hidden md:inline border-l border-rule pl-4">
              ดัชนีรถติด{" "}
              <strong className="font-mono font-semibold text-ink">
                {trafficIdx.index_value.toFixed(1)}
              </strong>
            </span>
          )}
          <button
            type="button"
            onClick={() => fetchAll()}
            title="รีเฟรชข้อมูล"
            className="inline-flex items-center gap-1 text-muted transition hover:text-ink"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">รีเฟรช</span>
          </button>
        </div>
      </header>

      {errorMsg && (
        <div className="shrink-0 border-b border-alert/25 bg-alertSoft px-5 py-1.5 text-[11.5px] text-alert">
          {errorMsg}
        </div>
      )}

      {/* VIEW 1: MAP WORKBENCH */}
      {view === "map" && (
        <div className="flex flex-1 min-h-0 flex-col md:flex-row">
          <aside className="flex h-[46dvh] w-full shrink-0 flex-col border-b border-[#D8D8D2] bg-white md:h-full md:w-[392px] md:border-b-0 md:border-r lg:w-[412px]">
            {/* Minimal plain summary lines */}
            <div className="border-b border-rule px-5 py-3 text-[11.5px] text-muted tabular-nums">
              <div className="flex items-baseline justify-between gap-2">
                <span>
                  ดัชนีรถติด{" "}
                  <strong className="font-mono text-[13px] font-semibold text-ink">
                    {trafficIdx ? `${trafficIdx.index_value.toFixed(1)}/10` : "–"}
                  </strong>
                </span>
                <span>
                  ทางด่วน กทพ. {exatLatest ? fmtThaiDate(exatLatest.obs_date) : ""}{" "}
                  <strong className="font-mono text-ink">
                    {fmtNum(exatLatest?.all_vehicles)}
                  </strong>{" "}
                  คัน
                </span>
              </div>
              {dohDailyLatest && (
                <div className="mt-1 flex items-baseline justify-between text-[11px] text-subtle">
                  <span>ทางหลวง 10 จุด ({fmtThaiDate(dohDailyLatest.obs_date)})</span>
                  <span>
                    {fmtNum(dohDailyLatest.all_vehicles)} คัน (รถใหญ่{" "}
                    {fmtNum(dohDailyLatest.heavy_other_vehicles)})
                  </span>
                </div>
              )}
            </div>

            {/* Underline rail tabs */}
            <nav className="flex border-b border-rule px-5 text-[12.5px]">
              {(
                [
                  ["routes", "เส้นทางหลัก"],
                  ["alerts", `เหตุการณ์ ${liveAlerts.length}`],
                  ["sources", "ข้อมูล"],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setTab(key)}
                  className={`-mb-px mr-5 border-b-2 pb-2 pt-2.5 font-medium transition tabular-nums ${
                    tab === key
                      ? "border-doh text-ink"
                      : "border-transparent text-subtle hover:text-ink"
                  }`}
                >
                  {label}
                </button>
              ))}
            </nav>

            <div className="flex-1 overflow-y-auto">
              {/* TAB 1: ROUTES */}
              {tab === "routes" && (
                <div className="divide-y divide-rule">
                  {corridors.map((c) => {
                    const isSelected = selectedRouteId === c.route_id;
                    const routeInds = live2569?.corridor_indicators?.[c.route_id] ?? [];
                    const primaryInd = pickPrimaryIndicator(routeInds, c.route_id);
                    const extraInds = routeInds.filter(
                      (i) =>
                        primaryInd &&
                        i.indicator_code !== primaryInd.indicator_code &&
                        i.indicator_code !== "lcb_cargo_tons_monthly"
                    );
                    const headlinePct = primaryInd
                      ? primaryInd.yoy_pct
                      : c.freight_momentum_pct;
                    const pctPositive = (headlinePct ?? 0) >= 0;
                    const spark = sparkForRoute(c.route_id);
                    const matchingDrops = (brief?.top_priority_anomalies ?? []).filter(
                      (a) => a.route_id === c.route_id
                    );

                    return (
                      <div
                        key={c.route_id}
                        className={isSelected ? "bg-[#F6F8F6]" : "bg-white"}
                      >
                        <button
                          type="button"
                          onClick={() =>
                            setSelectedRouteId(isSelected ? null : c.route_id)
                          }
                          className="w-full px-5 py-3.5 text-left transition hover:bg-[#FAFBF9]"
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex items-start gap-2.5 min-w-0">
                              <HighwayShield routeId={c.route_id} />
                              <div className="min-w-0">
                                <div className="truncate text-[14px] font-bold text-ink">
                                  {HUB_TH[c.route_id] ?? c.hub}
                                </div>
                                <div className="truncate text-[11px] text-muted">
                                  {SUB_TH[c.route_id] ?? c.corridor_name_th}
                                </div>
                              </div>
                            </div>

                            <div className="shrink-0 text-right">
                              <div
                                className={`font-mono text-[16px] font-semibold leading-none tabular-nums ${
                                  pctPositive ? "text-doh" : "text-alert"
                                }`}
                              >
                                {headlinePct === null
                                  ? "–"
                                  : `${headlinePct >= 0 ? "+" : ""}${headlinePct.toFixed(1)}%`}
                              </div>
                              <div className="mt-1 text-[10px] text-subtle">
                                {primaryInd
                                  ? primaryInd.is_ytd_partial
                                    ? "เทียบทั้งปี 68"
                                    : "เทียบปีก่อน"
                                  : "เฉลี่ยปี 68"}
                              </div>
                            </div>
                          </div>

                          {primaryInd ? (
                            <div className="mt-2.5 flex items-end justify-between gap-3">
                              <div className="min-w-0 text-[11.5px] text-ink tabular-nums">
                                <div className="text-muted">
                                  {cleanPeriod(primaryInd.period_label)}{" "}
                                  {c.route_id === "7"
                                    ? "ตู้แหลมฉบัง"
                                    : c.route_id === "2"
                                    ? "การค้าชายแดน"
                                    : "สินค้าผ่านแดน"}
                                </div>
                                <div className="mt-0.5 font-mono text-[14px] font-semibold text-ink">
                                  {fmtIndicatorShortVal(primaryInd)}
                                </div>
                                {extraInds.map((ex) => (
                                  <div
                                    key={ex.indicator_code}
                                    className="mt-0.5 text-[10.5px] text-subtle"
                                  >
                                    {cleanPeriod(ex.period_label)}{" "}
                                    <span className="font-mono">
                                      {fmtIndicatorShortVal(ex)}
                                      {ex.yoy_pct !== null
                                        ? ` (${ex.yoy_pct >= 0 ? "+" : ""}${ex.yoy_pct.toFixed(1)}%)`
                                        : ""}
                                    </span>
                                  </div>
                                ))}
                              </div>
                              {spark && (
                                <MiniSparkline
                                  values={spark.vals}
                                  color={spark.color}
                                  width={72}
                                  height={24}
                                />
                              )}
                            </div>
                          ) : (
                            <div className="mt-2 text-[11px] text-muted">
                              ยังไม่มีสถิติรายเดือนปี 2569 ของด่านสะเดาใน data.go.th แสดงค่าเฉลี่ยปี 2568 แทน
                            </div>
                          )}

                          <div className="mt-2 flex items-center justify-between border-t border-rule/60 pt-1.5 text-[10.5px] text-subtle tabular-nums">
                            <span>
                              ปี {c.latest_year_be ?? "–"} รถหนักเฉลี่ยวันละ{" "}
                              <span className="font-mono text-muted">
                                {fmtNum(c.heavy_latest_total)}
                              </span>{" "}
                              คัน ({c.heavy_share_latest_pct?.toFixed(1) ?? "–"}%)
                            </span>
                            <span>ด่านชั่ง {c.weight_station_count}</span>
                          </div>
                        </button>

                        {isSelected && (
                          <div className="border-t border-rule/80 bg-white px-5 py-2.5 text-[11px]">
                            {primaryInd && (
                              <div className="mb-2 flex items-center justify-between gap-2 text-muted">
                                <span className="truncate">
                                  ที่มา: {primaryInd.source_org_th}
                                </span>
                                <a
                                  href={primaryInd.source_url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inline-flex shrink-0 items-center gap-0.5 text-ink underline decoration-[#D4D4CC] hover:text-doh"
                                >
                                  ไฟล์ต้นฉบับ <ArrowUpRight className="h-3 w-3" />
                                </a>
                              </div>
                            )}
                            <div className="mb-1.5 flex items-center justify-between text-subtle tabular-nums">
                              <span>
                                เทียบฐานปีก่อนๆ{" "}
                                {c.freight_momentum_pct !== null
                                  ? `${c.freight_momentum_pct >= 0 ? "+" : ""}${c.freight_momentum_pct.toFixed(1)}%`
                                  : "–"}
                              </span>
                              <span>{c.matched_sections_count} ตอน</span>
                            </div>
                            {matchingDrops.length > 0 ? (
                              <div className="space-y-1">
                                <div className="font-medium text-ink">
                                  ช่วงที่รถหนักลดลง (ปี {c.latest_year_be})
                                </div>
                                {matchingDrops.map((a) => (
                                  <div
                                    key={a.anomaly_hash}
                                    className="flex items-center justify-between text-muted tabular-nums"
                                  >
                                    <span className="truncate">
                                      {a.control_section
                                        ? `ตอน ${a.control_section}`
                                        : "ทั้งสายทาง"}
                                      {a.survey_point ? ` (กม.${a.survey_point})` : ""}
                                    </span>
                                    <span className="font-mono font-medium text-alert">
                                      {a.heavy_change_pct?.toFixed(1)}%
                                    </span>
                                  </div>
                                ))}
                              </div>
                            ) : (
                              <div className="text-muted">
                                ไม่มีตอนควบคุมที่รถหนักลดลงแรงบนสายนี้
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}

                  <div className="px-5 py-3.5">
                    <button
                      type="button"
                      onClick={() => setView("economics")}
                      className="text-[12.5px] font-medium text-ink underline decoration-[#C8C8C0] underline-offset-4 transition hover:text-doh"
                    >
                      ดูกราฟและรายละเอียด →
                    </button>
                  </div>
                </div>
              )}

              {/* TAB 2: ALERTS */}
              {tab === "alerts" && (
                <div>
                  <div className="flex gap-4 border-b border-rule px-5 py-2 text-[11.5px]">
                    {(
                      [
                        ["all", "ทั้งหมด"],
                        ["roadwork", "ปิดทางและซ่อม"],
                        ["accident", "อุบัติเหตุ"],
                        ["drop", "รถลดลง"],
                      ] as const
                    ).map(([k, lbl]) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setAlertFilter(k)}
                        className={`font-medium transition ${
                          alertFilter === k
                            ? "text-ink underline decoration-2 underline-offset-4"
                            : "text-subtle hover:text-ink"
                        }`}
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>

                  <div className="divide-y divide-rule">
                    {filteredLiveAlerts.map((ev) => {
                      const isAcc = ev.event_category === "accident";
                      return (
                        <button
                          key={ev.event_hash}
                          type="button"
                          onClick={() =>
                            setFocusPoint({
                              lat: ev.lat,
                              lon: ev.lon,
                              zoom: 13,
                              key: Date.now(),
                            })
                          }
                          className="w-full px-5 py-3 text-left transition hover:bg-[#FAFBF9]"
                        >
                          <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span
                              className={`font-semibold ${
                                isAcc ? "text-alert" : "text-roadwork"
                              }`}
                            >
                              {CAT_TH[ev.event_category] ?? ev.event_category}
                              {ev.route_id ? ` ทล.${ev.route_id}` : ""}
                            </span>
                            <span className="font-mono text-[10px] text-subtle tabular-nums">
                              {fmtShortTs(ev.scraped_at)}
                            </span>
                          </div>
                          <div className="mt-0.5 text-[13px] font-medium text-ink">
                            {ev.title}
                          </div>
                          <div className="mt-0.5 line-clamp-2 text-[11px] text-muted">
                            {ev.body_text}
                          </div>
                        </button>
                      );
                    })}

                    {showDrops &&
                      dropAnomalies.map((a) => (
                        <button
                          key={a.anomaly_hash}
                          type="button"
                          onClick={() => setSelectedRouteId(a.route_id)}
                          className="flex w-full items-center justify-between gap-3 px-5 py-3 text-left transition hover:bg-[#FAFBF9]"
                        >
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <HighwayShield routeId={a.route_id} size="sm" />
                              <span className="truncate text-[12px] font-medium text-ink tabular-nums">
                                {a.control_section
                                  ? `ตอน ${a.control_section}`
                                  : "ทั้งสายทาง"}
                                {a.survey_point ? ` (กม.${a.survey_point})` : ""}
                              </span>
                            </div>
                            <div className="mt-1 text-[11px] text-subtle">
                              ปี {a.latest_year_be}{" "}
                              {a.classification === "MAINTENANCE_DISRUPTION"
                                ? "ตรงช่วงซ่อมทาง"
                                : a.classification === "WEATHER_DISRUPTION"
                                ? "ตรงช่วงน้ำท่วม"
                                : "ไม่พบงานซ่อม"}
                            </div>
                          </div>
                          <span className="font-mono text-[13px] font-semibold text-alert tabular-nums">
                            {a.heavy_change_pct?.toFixed(1)}%
                          </span>
                        </button>
                      ))}

                    {filteredLiveAlerts.length === 0 && !showDrops && (
                      <p className="px-5 py-6 text-center text-xs text-subtle">
                        ยังไม่มีรายการในหมวดนี้
                      </p>
                    )}
                  </div>
                </div>
              )}

              {/* TAB 3: DATA SOURCES */}
              {tab === "sources" && (
                <div className="divide-y divide-rule">
                  {lastTriggerNote && (
                    <div className="bg-[#F6F8F6] px-5 py-2 text-[11.5px] text-doh">
                      {lastTriggerNote}
                    </div>
                  )}

                  {(statusData?.sources ?? []).map((src) => {
                    const busy = Boolean(syncingJobs[src.job_name]);
                    return (
                      <div key={src.id} className="px-5 py-3.5">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="text-[13px] font-semibold text-ink">
                              {SOURCE_NAME_TH[src.id] ?? src.label}
                            </div>
                            <div className="mt-0.5 text-[11px] text-muted tabular-nums">
                              {fmtNum(src.record_count)} รายการ อัปเดตล่าสุด{" "}
                              {fmtShortTs(src.last_synced_at)}
                            </div>
                          </div>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleSync(src.job_name)}
                            className="inline-flex shrink-0 items-center gap-1 border border-[#C8C8C0] bg-white px-2.5 py-1 text-[11px] font-medium text-ink transition hover:border-ink disabled:opacity-60"
                          >
                            {busy && <Loader2 className="h-3 w-3 animate-spin" />}
                            {busy ? "กำลังดึง" : "ดึงใหม่"}
                          </button>
                        </div>
                      </div>
                    );
                  })}

                  <div className="px-5 py-3.5">
                    <div className="mb-2 text-[11px] font-semibold text-ink">
                      ประวัติการดึงล่าสุด
                    </div>
                    <div className="divide-y divide-rule/70 border-y border-rule font-mono text-[10.5px] tabular-nums">
                      {(statusData?.recent_logs ?? []).slice(0, 8).map((log) => (
                        <div key={log.log_id} className="py-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-medium text-ink">
                              {log.job_name}
                            </span>
                            <span
                              className={
                                log.status === "Failed"
                                  ? "text-alert"
                                  : log.status === "Changed"
                                  ? "text-doh"
                                  : "text-muted"
                              }
                            >
                              {log.status === "Changed"
                                ? `+${log.rows_added}`
                                : log.status === "Failed"
                                ? `ERR ${log.http_status_code ?? ""}`
                                : "OK"}
                            </span>
                          </div>
                          <div className="mt-0.5 flex items-center justify-between text-[10px] text-subtle">
                            <span>
                              {fmtShortTs(log.finished_at)} HTTP{" "}
                              {log.http_status_code ?? "-"} {Math.round(log.duration_ms)}ms
                            </span>
                            {log.source_url?.startsWith("http") && (
                              <a
                                href={log.source_url.split("|")[0].trim()}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-0.5 text-ink underline decoration-[#D4D4CC] hover:text-doh"
                              >
                                ต้นทาง <ArrowUpRight className="h-2.5 w-2.5" />
                              </a>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </div>
          </aside>

          {/* Full-bleed map */}
          <main className="relative flex-1 min-h-[54dvh] md:h-full">
            <ThailandSupplyMap
              layers={mapLayers}
              selectedRouteId={selectedRouteId}
              focusPoint={focusPoint}
              onSelectRoute={(rid) => {
                setSelectedRouteId(rid);
                if (rid) setTab("routes");
              }}
            />
          </main>
        </div>
      )}

      {/* VIEW 2: BROADSHEET ECONOMICS PAGE */}
      {view === "economics" && (
        <main className="flex-1 overflow-y-auto bg-white">
          <EconomicsView
            data={economics}
            loading={econLoading}
            onJumpToRoute={(rid) => {
              setSelectedRouteId(rid);
              setTab("routes");
              setView("map");
            }}
          />
        </main>
      )}
    </div>
  );
}
