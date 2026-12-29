"use client";

import { useState } from "react";
import { ArrowUpRight } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import HighwayShield from "@/components/HighwayShield";
import type { EconomicsReport } from "@/types/api";

interface EconomicsViewProps {
  data: EconomicsReport | null;
  loading: boolean;
  onJumpToRoute: (routeId: string) => void;
}

function fmtNum(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toLocaleString("th-TH", { maximumFractionDigits: digits });
}

function fmtPct(v: number | null | undefined, showPlus = true): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const sign = showPlus && v > 0 ? "+" : "";
  return `${sign}${v.toFixed(1)}%`;
}

function SourceNote({ url, text }: { url: string | null | undefined; text: string }) {
  if (!url) return <span className="text-[11px] text-subtle">ที่มา: {text}</span>;
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-0.5 text-[11px] text-subtle underline decoration-[#D4D4CC] underline-offset-2 transition hover:text-ink"
    >
      ที่มา: {text}
      <ArrowUpRight className="h-3 w-3" />
    </a>
  );
}

const TOOLTIP_STYLE = {
  backgroundColor: "#FFFFFF",
  border: "1px solid #18181B",
  borderRadius: "0px",
  fontSize: "12px",
  boxShadow: "none",
  color: "#18181B",
};

export default function EconomicsView({
  data,
  loading,
  onJumpToRoute,
}: EconomicsViewProps) {
  const [nkMode, setNkMode] = useState<"dual" | "vpt">("dual");

  if (loading && !data) {
    return (
      <div className="mx-auto max-w-[1160px] px-6 py-20 text-sm text-muted">
        กำลังโหลดตัวเลขจากฐานข้อมูล...
      </div>
    );
  }
  if (!data) {
    return (
      <div className="mx-auto max-w-[1160px] px-6 py-20 text-sm text-alert">
        โหลดข้อมูลไม่สำเร็จ ลองกดรีเฟรชอีกครั้ง
      </div>
    );
  }

  const nkSum = data.nongkhai_divergence.summary;
  const nkLatest =
    data.nongkhai_divergence.series[data.nongkhai_divergence.series.length - 1];
  const bhSum = data.nongkhai_empty_backhaul.summary;
  const mdhLatest =
    data.mukdahan_divergence.series[data.mukdahan_divergence.series.length - 1];
  const mdhPrev =
    data.mukdahan_divergence.series.length >= 2
      ? data.mukdahan_divergence.series[data.mukdahan_divergence.series.length - 2]
      : null;

  const wsWith = data.weigh_station_check.buckets.find((b) => b.bucket === "with_station");
  const wsWithout = data.weigh_station_check.buckets.find((b) => b.bucket === "no_station");
  const latestLcb =
    data.high_freq_pulse.lcb_teu_24m[data.high_freq_pulse.lcb_teu_24m.length - 1];
  const latestExat =
    data.high_freq_pulse.exat_daily_28d[data.high_freq_pulse.exat_daily_28d.length - 1];

  const fleetChartData = data.fleet_composition.corridors.map((c) => ({
    name: c.label_th.replace("ทล.7 / M7 แหลมฉบัง", "M7 แหลมฉบัง"),
    "4 ล้อ": c.y2568.w4_pct,
    "6 ล้อ": c.y2568.w6_pct,
    "10 ล้อ": c.y2568.w10_pct,
    "กึ่งพ่วงและพ่วง": c.y2568.trailer_pct,
  }));

  const mdhChartData = data.mukdahan_divergence.series.map((d) => ({
    ...d,
    period: d.period.replace("2569 (ม.ค.-ส.ค.69)", "ม.ค.–ส.ค. 69"),
  }));

  const nkSeries = data.nongkhai_divergence.series;
  const bhSeries = data.nongkhai_empty_backhaul.series;

  return (
    <div className="mx-auto w-full max-w-[1180px] bg-white px-5 py-8 sm:px-8 lg:py-10">
      {/* Masthead */}
      <div className="border-t-2 border-ink pt-4">
        <p className="text-[11.5px] font-medium text-subtle">
          ตัวเลขขนส่งและการค้าชายแดน
        </p>
        <h2 className="mt-1.5 text-[28px] font-bold leading-tight tracking-tight text-ink sm:text-[32px]">
          สถิติรถบรรทุกกับเศรษฐกิจไทย
        </h2>
        <p className="mt-2 max-w-[680px] text-[14px] leading-relaxed text-muted">
          รวมข้อมูลจากกรมทางหลวง กระทรวงคมนาคม การท่าเรือฯ และสำนักงานจังหวัด
          {latestExat ? ` ชุดรายวันล่าสุดถึง ${latestExat.label} 69` : ""}
          {latestLcb ? ` ชุดรายเดือนถึง ${latestLcb.period}` : ""}
        </p>
      </div>

      {/* Flat open key numbers strip — hairlines only, zero boxes */}
      <div className="mt-7 grid grid-cols-2 gap-y-5 border-y border-rule py-5 lg:grid-cols-4 lg:divide-x lg:divide-rule">
        <div className="pr-4">
          <div className="text-[11.5px] text-subtle">
            มูลค่าการค้าต่อรถ 1 คัน (หนองคาย)
          </div>
          <div className="mt-1.5 font-mono text-[26px] font-semibold leading-none text-ink tabular-nums">
            {nkSum.latest_vpt_m_thb !== undefined
              ? nkSum.latest_vpt_m_thb.toFixed(2)
              : "–"}
            <span className="ml-1.5 font-sans text-[12px] font-normal text-muted">
              ลบ.
            </span>
          </div>
          <div className="mt-1.5 text-[11.5px] text-muted tabular-nums">
            {nkSum.latest_period ?? ""} เทียบปีก่อน{" "}
            <span className="font-mono font-semibold text-doh">
              {fmtPct(nkSum.vpt_yoy_pct)}
            </span>
          </div>
        </div>

        <div className="pr-4 lg:pl-6">
          <div className="text-[11.5px] text-subtle">
            รถขาเข้าวิ่งเปล่า (สะพานหนองคาย)
          </div>
          <div className="mt-1.5 font-mono text-[26px] font-semibold leading-none text-alert tabular-nums">
            {bhSum.latest_inbound_empty_pct !== undefined
              ? `${bhSum.latest_inbound_empty_pct.toFixed(1)}%`
              : "–"}
          </div>
          <div className="mt-1.5 text-[11.5px] text-muted tabular-nums">
            {bhSum.latest_period ?? ""} ขาออกวิ่งเปล่า{" "}
            <span className="font-mono text-ink">
              {bhSum.latest_outbound_empty_pct?.toFixed(1) ?? "–"}%
            </span>
          </div>
        </div>

        <div className="pr-4 lg:pl-6">
          <div className="text-[11.5px] text-subtle">
            ค่ากลางการโตบนถนนมีด่านชั่ง
          </div>
          <div className="mt-1.5 font-mono text-[26px] font-semibold leading-none text-ink tabular-nums">
            {fmtPct(wsWith?.median_momentum_pct)}
          </div>
          <div className="mt-1.5 text-[11.5px] text-muted tabular-nums">
            ถนนไม่มีด่านชั่งอยู่ที่{" "}
            <span className="font-mono font-semibold text-doh">
              {fmtPct(wsWithout?.median_momentum_pct)}
            </span>
          </div>
        </div>

        <div className="lg:pl-6">
          <div className="text-[11.5px] text-subtle">
            ตู้สินค้าแหลมฉบัง ({latestLcb?.period ?? ""})
          </div>
          <div className="mt-1.5 font-mono text-[26px] font-semibold leading-none text-motorway tabular-nums">
            {latestLcb?.teu ? fmtNum(latestLcb.teu, 0) : "–"}
          </div>
          <div className="mt-1.5 text-[11.5px] text-muted tabular-nums">
            TEU เทียบเดือนเดียวกันปีก่อน{" "}
            <span className="font-mono font-semibold text-motorway">
              {fmtPct(latestLcb?.yoy_pct)}
            </span>
          </div>
        </div>
      </div>

      {/* SECTION 1: Full-width hero chart (Nong Khai divergence) */}
      <section className="py-8">
        <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <HighwayShield routeId="2" size="sm" />
              <h3 className="text-[19px] font-bold tracking-tight text-ink">
                มูลค่าการค้าหนองคายเพิ่ม แต่จำนวนรถบรรทุกแทบไม่ขยับ
              </h3>
            </div>
            <p className="mt-1 text-[13px] text-muted tabular-nums">
              {nkLatest
                ? `เดือน ${nkLatest.period} มูลค่าการค้ารวม ${fmtNum(nkLatest.trade_m_thb, 0)} ลบ. (${fmtPct(nkSum.trade_yoy_pct)} จากปีก่อน) แต่รถมีสินค้าข้ามสะพานอยู่ที่ ${fmtNum(nkLatest.loaded_trucks, 0)} คัน (${fmtPct(nkSum.trucks_yoy_pct)})`
                : "เปรียบเทียบมูลค่าการค้าชายแดนและผ่านแดนกับจำนวนรถบรรทุกมีสินค้าย้อนหลัง 36 เดือน"}
            </p>
          </div>

          <div className="flex items-center gap-4 border-b border-rule text-[12px]">
            <button
              type="button"
              onClick={() => setNkMode("dual")}
              className={`-mb-px border-b-2 pb-1.5 font-medium transition ${
                nkMode === "dual"
                  ? "border-ink text-ink"
                  : "border-transparent text-subtle hover:text-ink"
              }`}
            >
              มูลค่ากับจำนวนรถ
            </button>
            <button
              type="button"
              onClick={() => setNkMode("vpt")}
              className={`-mb-px border-b-2 pb-1.5 font-medium transition ${
                nkMode === "vpt"
                  ? "border-ink text-ink"
                  : "border-transparent text-subtle hover:text-ink"
              }`}
            >
              เฉลี่ยต่อคัน
            </button>
          </div>
        </div>

        <div className="h-[300px] w-full">
          <ResponsiveContainer width="100%" height="100%">
            {nkMode === "dual" ? (
              <ComposedChart
                data={nkSeries}
                margin={{ top: 8, right: 24, left: -8, bottom: 4 }}
              >
                <CartesianGrid stroke="#EAEAE4" vertical={false} />
                <XAxis
                  dataKey="period"
                  tick={{ fontSize: 11, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={{ stroke: "#18181B" }}
                  interval={3}
                />
                <YAxis
                  yAxisId="left"
                  tick={{ fontSize: 11, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
                />
                <YAxis
                  yAxisId="right"
                  orientation="right"
                  tick={{ fontSize: 11, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(val, name) => [
                    name === "มูลค่าการค้า (ลบ.)"
                      ? `${fmtNum(Number(val), 0)} ลบ.`
                      : `${fmtNum(Number(val), 0)} คัน`,
                    String(name),
                  ]}
                />
                <Legend wrapperStyle={{ fontSize: "11.5px", paddingTop: "8px" }} />
                <Bar
                  yAxisId="left"
                  dataKey="trade_m_thb"
                  name="มูลค่าการค้า (ลบ.)"
                  fill="#BFDBFE"
                  barSize={18}
                />
                <Line
                  yAxisId="right"
                  type="monotone"
                  dataKey="loaded_trucks"
                  name="รถมีสินค้า (คัน)"
                  stroke="#006B3F"
                  strokeWidth={2.2}
                  dot={false}
                />
              </ComposedChart>
            ) : (
              <LineChart
                data={nkSeries}
                margin={{ top: 8, right: 24, left: -8, bottom: 4 }}
              >
                <CartesianGrid stroke="#EAEAE4" vertical={false} />
                <XAxis
                  dataKey="period"
                  tick={{ fontSize: 11, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={{ stroke: "#18181B" }}
                  interval={3}
                />
                <YAxis
                  tick={{ fontSize: 11, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${Number(v).toFixed(1)}`}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(val) => [
                    `${Number(val).toFixed(3)} ล้านบาท/คัน`,
                    "มูลค่าเฉลี่ยต่อคัน",
                  ]}
                />
                <Line
                  type="monotone"
                  dataKey="value_per_truck_m_thb"
                  name="ล้านบาทต่อคัน"
                  stroke="#006B3F"
                  strokeWidth={2.3}
                  dot={false}
                />
              </LineChart>
            )}
          </ResponsiveContainer>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <SourceNote
            url={data.nongkhai_divergence.trade_source_url}
            text="สำนักงานจังหวัดหนองคาย (มูลค่าการค้าและสถิติรถผ่านสะพาน)"
          />
          <button
            type="button"
            onClick={() => onJumpToRoute("2")}
            className="text-[11.5px] font-medium text-ink underline decoration-[#D4D4CC] underline-offset-2 hover:text-doh"
          >
            ดู ทล.2 บนแผนที่
          </button>
        </div>
      </section>

      {/* SECTION 2: 2-column split separated by thin vertical divider */}
      <section className="grid grid-cols-1 gap-8 border-t border-rule py-8 lg:grid-cols-2 lg:gap-0 lg:divide-x lg:divide-rule">
        <div className="lg:pr-8">
          <h3 className="text-[17px] font-bold tracking-tight text-ink">
            รถขาเข้าจากลาววิ่งเปล่ากว่า 3 ใน 4
          </h3>
          <p className="mt-1 text-[12.5px] text-muted tabular-nums">
            เฉลี่ย 12 เดือนที่ผ่านมา ขาเข้าวิ่งเปล่า{" "}
            <strong className="font-mono text-alert">
              {bhSum.avg_12m_inbound_empty_pct?.toFixed(1) ?? "–"}%
            </strong>{" "}
            ขาออกวิ่งเปล่า{" "}
            <strong className="font-mono text-doh">
              {bhSum.avg_12m_outbound_empty_pct?.toFixed(1) ?? "–"}%
            </strong>
          </p>

          <div className="mt-4 h-[250px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart
                data={bhSeries}
                margin={{ top: 8, right: 24, left: -14, bottom: 0 }}
              >
                <CartesianGrid stroke="#EAEAE4" vertical={false} />
                <XAxis
                  dataKey="period"
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={{ stroke: "#18181B" }}
                  interval={5}
                />
                <YAxis
                  domain={[0, 100]}
                  ticks={[0, 25, 50, 75, 100]}
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${v}%`}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(val, name) => [`${Number(val).toFixed(1)}%`, String(name)]}
                />
                <Legend wrapperStyle={{ fontSize: "11px" }} />
                <Line
                  type="monotone"
                  dataKey="inbound_empty_pct"
                  name="ขาเข้า (ลาวไปไทย)"
                  stroke="#B91C1C"
                  strokeWidth={2}
                  dot={false}
                />
                <Line
                  type="monotone"
                  dataKey="total_empty_pct"
                  name="เฉลี่ยรวม"
                  stroke="#71717A"
                  strokeWidth={1.4}
                  strokeDasharray="4 3"
                  dot={false}
                />
                <Line
                  type="monotone"
                  dataKey="outbound_empty_pct"
                  name="ขาออก (ไทยไปลาว)"
                  stroke="#006B3F"
                  strokeWidth={2}
                  dot={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2.5">
            <SourceNote
              url={data.nongkhai_empty_backhaul.source_url}
              text="สำนักงานจังหวัดหนองคาย"
            />
          </div>
        </div>

        <div className="border-t border-rule pt-8 lg:border-t-0 lg:pl-8 lg:pt-0">
          <div className="flex items-center gap-2">
            <HighwayShield routeId="212" size="sm" />
            <h3 className="text-[17px] font-bold tracking-tight text-ink">
              มุกดาหารผ่านแดนโตเกินทั้งปีก่อนแล้ว
            </h3>
          </div>
          <p className="mt-1 text-[12.5px] text-muted tabular-nums">
            {mdhLatest && mdhPrev
              ? `ช่วง ม.ค.–ส.ค. 69 รวม ${fmtNum(mdhLatest.transit_m_thb, 0)} ลบ. เทียบทั้งปี 2568 (${fmtNum(mdhPrev.transit_m_thb, 0)} ลบ.) แม้รถหนักเฉลี่ย ทล.212 ลดลง`
              : "เปรียบเทียบมูลค่าสินค้าผ่านแดนกับปริมาณรถหนักเฉลี่ยบน ทล.212"}
          </p>

          <div className="mt-4 h-[250px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart
                data={mdhChartData}
                margin={{ top: 8, right: 8, left: -6, bottom: 0 }}
              >
                <CartesianGrid stroke="#EAEAE4" vertical={false} />
                <XAxis
                  dataKey="period"
                  tick={{ fontSize: 10, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={{ stroke: "#18181B" }}
                />
                <YAxis
                  yAxisId="left"
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
                />
                <YAxis
                  yAxisId="right"
                  orientation="right"
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(val, name) => [
                    name === "สินค้าผ่านแดน (ลบ.)"
                      ? `${fmtNum(Number(val), 0)} ลบ.`
                      : `${fmtNum(Number(val), 0)} คัน/วัน`,
                    String(name),
                  ]}
                />
                <Legend wrapperStyle={{ fontSize: "11px" }} />
                <Bar yAxisId="left" dataKey="transit_m_thb" name="สินค้าผ่านแดน (ลบ.)">
                  {mdhChartData.map((entry, idx) => (
                    <Cell
                      key={idx}
                      fill={entry.is_partial ? "#006B3F" : "#D4D4CE"}
                    />
                  ))}
                </Bar>
                <Line
                  yAxisId="right"
                  type="monotone"
                  dataKey="heavy_aadt"
                  name="รถหนัก ทล.212 (AADT)"
                  stroke="#B91C1C"
                  strokeWidth={2}
                  connectNulls
                  dot={{ r: 2.5, fill: "#B91C1C" }}
                />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2.5 flex items-center justify-between">
            <SourceNote
              url={data.mukdahan_divergence.source_url}
              text="สำนักงานพาณิชย์จังหวัดมุกดาหาร"
            />
            <button
              type="button"
              onClick={() => onJumpToRoute("212")}
              className="text-[11.5px] font-medium text-ink underline decoration-[#D4D4CC] underline-offset-2 hover:text-doh"
            >
              ดู ทล.212 บนแผนที่
            </button>
          </div>
        </div>
      </section>

      {/* SECTION 3: Full-width daily EXAT heavy traffic */}
      <section className="border-t border-rule py-8">
        <div className="mb-4 flex flex-wrap items-end justify-between gap-2">
          <div>
            <h3 className="text-[17px] font-bold tracking-tight text-ink">
              รถใหญ่ (เกิน 4 ล้อ) รายวันบนทางด่วน กทพ.
            </h3>
            <p className="mt-1 text-[12.5px] text-muted tabular-nums">
              28 วันล่าสุด{latestExat ? `ถึง ${latestExat.label} 69` : ""} วันทำงานเฉลี่ย{" "}
              <strong className="font-mono text-doh">
                {fmtNum(data.high_freq_pulse.weekday_avg_heavy)}
              </strong>{" "}
              คัน เสาร์อาทิตย์เฉลี่ย{" "}
              <strong className="font-mono text-ink">
                {fmtNum(data.high_freq_pulse.weekend_avg_heavy)}
              </strong>{" "}
              คัน
            </p>
          </div>
          <div className="flex items-center gap-4 text-[11px] text-muted">
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 bg-doh" /> วันทำงาน
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 bg-[#D4D4CE]" /> เสาร์อาทิตย์
            </span>
          </div>
        </div>

        <div className="h-[230px] w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart
              data={data.high_freq_pulse.exat_daily_28d}
              margin={{ top: 6, right: 8, left: -12, bottom: 0 }}
            >
              <CartesianGrid stroke="#EAEAE4" vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 10.5, fill: "#71717A" }}
                tickLine={false}
                axisLine={{ stroke: "#18181B" }}
                interval={3}
              />
              <YAxis
                tick={{ fontSize: 10.5, fill: "#71717A" }}
                tickLine={false}
                axisLine={false}
                tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
              />
              <Tooltip
                contentStyle={TOOLTIP_STYLE}
                formatter={(val) => [`${fmtNum(Number(val), 0)} คัน`, "รถเกิน 4 ล้อ"]}
                labelFormatter={(lbl, payload) => {
                  const row = payload?.[0]?.payload as { weekday?: string } | undefined;
                  return `${lbl} (${row?.weekday ?? ""})`;
                }}
              />
              <Bar dataKey="heavy_other">
                {data.high_freq_pulse.exat_daily_28d.map((d, idx) => (
                  <Cell key={idx} fill={d.is_weekend ? "#D4D4CE" : "#006B3F"} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div className="mt-2.5">
          <SourceNote url={null} text="สำนักงานปลัดกระทรวงคมนาคม (passengers69.xlsx)" />
        </div>
      </section>

      {/* SECTION 4: 2-column split (LCB 24M + Fleet Composition) */}
      <section className="grid grid-cols-1 gap-8 border-t border-rule py-8 lg:grid-cols-2 lg:gap-0 lg:divide-x lg:divide-rule">
        <div className="lg:pr-8">
          <div className="flex items-center gap-2">
            <HighwayShield routeId="7" size="sm" />
            <h3 className="text-[17px] font-bold tracking-tight text-ink">
              ตู้สินค้าท่าเรือแหลมฉบัง 24 เดือน
            </h3>
          </div>
          <p className="mt-1 text-[12.5px] text-muted tabular-nums">
            {latestLcb
              ? `ล่าสุด ${latestLcb.period} อยู่ที่ ${fmtNum(latestLcb.teu, 0)} TEU (${fmtPct(latestLcb.yoy_pct)} เทียบปีก่อน)`
              : "ปริมาณตู้สินค้ารายเดือน (TEU)"}
          </p>

          <div className="mt-4 h-[230px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart
                data={data.high_freq_pulse.lcb_teu_24m}
                margin={{ top: 8, right: 20, left: -8, bottom: 0 }}
              >
                <CartesianGrid stroke="#EAEAE4" vertical={false} />
                <XAxis
                  dataKey="period"
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={{ stroke: "#18181B" }}
                  interval={4}
                />
                <YAxis
                  domain={["dataMin - 40000", "dataMax + 30000"]}
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(val) => [`${fmtNum(Number(val), 0)} TEU`, "ตู้สินค้ารวม"]}
                />
                <Line
                  type="monotone"
                  dataKey="teu"
                  stroke="#1D4ED8"
                  strokeWidth={2.2}
                  dot={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2.5 flex items-center justify-between">
            <SourceNote
              url={data.high_freq_pulse.lcb_source_url}
              text="การท่าเรือแห่งประเทศไทย"
            />
            <button
              type="button"
              onClick={() => onJumpToRoute("7")}
              className="text-[11.5px] font-medium text-ink underline decoration-[#D4D4CC] underline-offset-2 hover:text-motorway"
            >
              ดู M7 บนแผนที่
            </button>
          </div>
        </div>

        <div className="border-t border-rule pt-8 lg:border-t-0 lg:pl-8 lg:pt-0">
          <h3 className="text-[17px] font-bold tracking-tight text-ink">
            สัดส่วนขนาดรถบรรทุก (ปี 2568)
          </h3>
          <p className="mt-1 text-[12.5px] text-muted">
            ทล.2 มีรถพ่วงและกึ่งพ่วงสูงถึง 27.8% ส่วน ทล.212 เป็นรถ 4 ล้อถึง 62.9%
          </p>

          <div className="mt-4 h-[230px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={fleetChartData}
                layout="vertical"
                margin={{ top: 4, right: 16, left: 6, bottom: 0 }}
              >
                <CartesianGrid stroke="#EAEAE4" horizontal={false} />
                <XAxis
                  type="number"
                  domain={[0, 100]}
                  ticks={[0, 25, 50, 75, 100]}
                  allowDataOverflow
                  tick={{ fontSize: 10.5, fill: "#71717A" }}
                  tickFormatter={(v) => `${v}%`}
                  axisLine={{ stroke: "#18181B" }}
                  tickLine={false}
                />
                <YAxis
                  type="category"
                  dataKey="name"
                  width={112}
                  tick={{ fontSize: 11, fill: "#18181B" }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(val, name) => [`${Number(val).toFixed(1)}%`, String(name)]}
                />
                <Legend wrapperStyle={{ fontSize: "11px" }} />
                <Bar dataKey="4 ล้อ" stackId="a" fill="#DCDBD5" />
                <Bar dataKey="6 ล้อ" stackId="a" fill="#8C8C84" />
                <Bar dataKey="10 ล้อ" stackId="a" fill="#1D4ED8" />
                <Bar dataKey="กึ่งพ่วงและพ่วง" stackId="a" fill="#006B3F" />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2.5 text-[11px] text-subtle">
            ที่มา: กรมทางหลวง (AADT ปี 2568 เทียบปี 2562)
          </div>
        </div>
      </section>

      {/* SECTION 5: Weigh stations & major slowdown table */}
      <section className="grid grid-cols-1 gap-8 border-t border-rule pt-8 pb-6 lg:grid-cols-5 lg:gap-10">
        <div className="lg:col-span-2">
          <h3 className="text-[17px] font-bold tracking-tight text-ink">
            ถนนที่มีด่านชั่งโตช้ากว่าถนนไม่มีด่านชั่ง
          </h3>
          <p className="mt-1.5 text-[12.5px] leading-relaxed text-muted">
            นับเฉพาะสายทางที่มีรถหนักเฉลี่ยตั้งแต่ 100 คัน/วันขึ้นไป เทียบค่ากลางการเติบโตของรถหนักปีล่าสุดกับปีก่อนหน้า
          </p>

          <div className="mt-5 divide-y divide-rule border-y border-rule">
            {data.weigh_station_check.buckets.map((b) => {
              const isWith = b.bucket === "with_station";
              return (
                <div
                  key={b.bucket}
                  className="flex items-baseline justify-between gap-4 py-3.5"
                >
                  <div>
                    <div className="text-[13px] font-semibold text-ink">
                      {isWith ? "มีด่านชั่งน้ำหนัก" : "ไม่มีด่านชั่ง"}
                    </div>
                    <div className="mt-0.5 text-[11.5px] text-subtle tabular-nums">
                      {fmtNum(b.route_count)} สายทาง สัดส่วนรถหนักเฉลี่ย{" "}
                      {b.avg_heavy_share_pct?.toFixed(1) ?? "–"}%
                    </div>
                  </div>
                  <div
                    className={`font-mono text-[22px] font-semibold tabular-nums ${
                      isWith ? "text-ink" : "text-doh"
                    }`}
                  >
                    {fmtPct(b.median_momentum_pct)}
                  </div>
                </div>
              );
            })}
          </div>
          <p className="mt-3 text-[11.5px] leading-relaxed text-subtle">
            ตัวเลขนี้เป็นเพียงข้อสังเกตเบื้องต้น ยังสรุปไม่ได้ว่ามาจากการเลี่ยงด่านชั่งอย่างเดียว เพราะถนนสายรองหลายแห่งก็มีโรงงานและชุมชนขยายตัวเพิ่ม
          </p>
        </div>

        <div className="lg:col-span-3">
          <h4 className="text-[15px] font-bold text-ink">
            สายทางใหญ่ที่รถบรรทุกหนักลดลงมากที่สุด
          </h4>
          <p className="mt-0.5 mb-3 text-[12px] text-subtle">
            คัดเฉพาะสายทางที่เคยมีรถหนักเฉลี่ยตั้งแต่ 1,000 คัน/วันขึ้นไป
          </p>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12.5px] tabular-nums">
              <thead>
                <tr className="border-y border-ink text-[11px] font-medium text-ink">
                  <th className="py-2 pr-3">สายทาง</th>
                  <th className="py-2 pr-3 text-right">ปีล่าสุด</th>
                  <th className="py-2 pr-3 text-right">ค่าฐาน (คัน/วัน)</th>
                  <th className="py-2 pr-3 text-right">ล่าสุด (คัน/วัน)</th>
                  <th className="py-2 text-right">เปลี่ยนแปลง</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {data.weigh_station_check.material_slowdowns.map((row) => (
                  <tr
                    key={`${row.route_id}-${row.year_be}`}
                    className="transition hover:bg-[#F8F8F5]"
                  >
                    <td className="py-2.5 pr-3">
                      <div className="flex items-center gap-2">
                        <HighwayShield routeId={row.route_id} size="sm" />
                        <span className="font-medium text-ink">ทล.{row.route_id}</span>
                      </div>
                    </td>
                    <td className="py-2.5 pr-3 text-right font-mono text-muted">
                      {row.year_be}
                    </td>
                    <td className="py-2.5 pr-3 text-right font-mono text-muted">
                      {fmtNum(row.heavy_baseline_avg)}
                    </td>
                    <td className="py-2.5 pr-3 text-right font-mono text-ink">
                      {fmtNum(row.heavy_latest)}
                    </td>
                    <td className="py-2.5 text-right font-mono font-semibold text-alert">
                      {fmtPct(row.heavy_change_pct)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  );
}
