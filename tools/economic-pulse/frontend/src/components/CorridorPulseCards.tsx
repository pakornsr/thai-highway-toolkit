"use client";

import type { CorridorPulse } from "@/types/api";

interface CorridorPulseCardsProps {
  corridors: CorridorPulse[];
  selectedRouteId: string | null;
  onSelectRoute: (routeId: string | null) => void;
}

const HUB_TH: Record<string, string> = {
  "212": "มุกดาหาร",
  "2": "หนองคาย",
  "7": "แหลมฉบัง · EEC",
  "4": "สะเดา",
};

const SUB_TH: Record<string, string> = {
  "212": "สะพานมิตรภาพไทย–ลาว แห่งที่ 2",
  "2": "ถนนมิตรภาพ · ด่านหนองคาย",
  "7": "มอเตอร์เวย์สาย 7 · ท่าเรือแหลมฉบัง",
  "4": "ถนนเพชรเกษม · ด่านชายแดนมาเลเซีย",
};

const SIGNAL_META: Record<
  string,
  { label: string; color: string; bar: string }
> = {
  EXPANSION: { label: "ขยายตัว", color: "text-pos", bar: "bg-pos" },
  STABLE: { label: "ทรงตัว", color: "text-accent", bar: "bg-accent" },
  MAINTENANCE_MASKED: {
    label: "ผลจากซ่อมทาง",
    color: "text-warn",
    bar: "bg-warn",
  },
  WEATHER_DISRUPTION: {
    label: "ผลจากภัยธรรมชาติ",
    color: "text-accent",
    bar: "bg-accent",
  },
  SLOWDOWN: { label: "ชะลอตัว", color: "text-neg", bar: "bg-neg" },
};

function fmtNum(v: number | null): string {
  if (v === null || Number.isNaN(v)) return "—";
  return v.toLocaleString("th-TH", { maximumFractionDigits: 0 });
}

export default function CorridorPulseCards({
  corridors,
  selectedRouteId,
  onSelectRoute,
}: CorridorPulseCardsProps) {
  return (
    <section
      aria-label="ดัชนีการขนส่งสายทางหลัก"
      className="overflow-hidden rounded-lg border border-rule bg-surface"
    >
      <div className="grid grid-cols-1 divide-y divide-rule sm:grid-cols-2 sm:divide-x sm:divide-y-0 lg:grid-cols-4">
        {corridors.map((c, idx) => {
          const meta = SIGNAL_META[c.signal] ?? SIGNAL_META.STABLE;
          const pct = c.freight_momentum_pct;
          const score = c.momentum_score ?? 50;
          const isSelected = selectedRouteId === c.route_id;
          const hubName = HUB_TH[c.route_id] ?? c.hub ?? `ทล.${c.route_id}`;
          const subText = SUB_TH[c.route_id] ?? c.corridor_name_th;

          return (
            <button
              key={c.route_id}
              type="button"
              onClick={() => onSelectRoute(isSelected ? null : c.route_id)}
              className={`group relative flex flex-col justify-between px-5 py-4 text-left transition-colors ${
                idx >= 2 ? "border-t border-rule lg:border-t-0" : ""
              } ${
                isSelected ? "bg-accentSoft/70" : "hover:bg-[#FAFBFA]"
              }`}
            >
              {/* Crisp top active rule instead of neon border */}
              <span
                className={`absolute inset-x-0 top-0 h-[3px] transition-opacity ${
                  isSelected
                    ? "bg-accent opacity-100"
                    : "bg-accent opacity-0 group-hover:opacity-30"
                }`}
              />

              <div>
                <div className="flex items-baseline justify-between gap-2">
                  <div className="flex items-baseline gap-2 min-w-0">
                    <span className="font-mono text-xs font-semibold text-accent">
                      ทล.{c.route_id}
                    </span>
                    <span className="truncate text-[15px] font-semibold text-ink">
                      {hubName}
                    </span>
                  </div>
                  <span
                    className={`shrink-0 text-[11px] font-medium ${meta.color}`}
                  >
                    {meta.label}
                  </span>
                </div>
                <p className="mt-0.5 truncate text-xs text-muted">{subText}</p>
              </div>

              <div className="mt-4 flex items-baseline justify-between gap-3">
                <div>
                  <span
                    className={`font-mono text-[28px] font-semibold leading-none tracking-tight tabular-nums ${meta.color}`}
                  >
                    {pct === null
                      ? "—"
                      : `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`}
                  </span>
                  <span className="ml-1.5 text-[11px] text-subtle">
                    เทียบฐาน
                  </span>
                </div>
                <div className="text-right">
                  <span className="block text-[10px] text-subtle">
                    สัดส่วนรถหนัก
                  </span>
                  <span className="font-mono text-sm font-medium text-ink tabular-nums">
                    {c.heavy_share_latest_pct !== null
                      ? `${c.heavy_share_latest_pct.toFixed(1)}%`
                      : "—"}
                  </span>
                </div>
              </div>

              {/* Minimal 2px hairline meter */}
              <div className="mt-3">
                <div className="h-[3px] w-full overflow-hidden rounded-full bg-[#E9ECE7]">
                  <div
                    className={`h-full rounded-full transition-all duration-500 ${meta.bar}`}
                    style={{ width: `${Math.max(4, Math.min(100, score))}%` }}
                  />
                </div>
                <div className="mt-2 flex items-center justify-between text-[11px] text-muted tabular-nums">
                  <span>รถหนัก {fmtNum(c.heavy_latest_total)} คัน/วัน</span>
                  <span>
                    ด่านชั่ง {c.weight_station_count} · ปี {c.latest_year_be ?? "—"}
                  </span>
                </div>
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
