"use client";

import type { ExecutiveBriefResponse } from "@/types/api";

interface ExecutiveBriefPanelProps {
  brief: ExecutiveBriefResponse | null;
  onSelectRoute: (routeId: string) => void;
}

const REGIME_TH: Record<string, { label: string; color: string }> = {
  EXPANSIONARY: { label: "ขยายตัวต่อเนื่อง", color: "text-pos border-pos/30 bg-pos/5" },
  "MIXED / WATCH": {
    label: "ทรงตัว · เฝ้าระวัง",
    color: "text-warn border-warn/30 bg-warn/5",
  },
  "CONTRACTION RISK": {
    label: "เสี่ยงชะลอตัว",
    color: "text-neg border-neg/30 bg-neg/5",
  },
};

const CLS_TH: Record<string, string> = {
  TRUE_ECONOMIC_SLOWDOWN: "ไม่พบงานซ่อมทาง",
  MAINTENANCE_DISRUPTION: "ผลจากซ่อมบำรุง",
  WEATHER_DISRUPTION: "ผลจากภัยธรรมชาติ",
};

export default function ExecutiveBriefPanel({
  brief,
  onSelectRoute,
}: ExecutiveBriefPanelProps) {
  if (!brief) {
    return (
      <div className="flex h-[560px] flex-col rounded-lg border border-rule bg-surface p-5">
        <h2 className="text-[14px] font-semibold text-ink">
          บทสรุปการค้าชายแดนและเศรษฐกิจเงา
        </h2>
        <div className="flex flex-1 items-center justify-center text-xs text-subtle">
          กำลังประมวลผลบทสรุป…
        </div>
      </div>
    );
  }

  const regimeMeta = REGIME_TH[brief.regime] ?? {
    label: brief.regime_th ?? brief.regime,
    color: "text-accent border-accent/30 bg-accentSoft",
  };

  return (
    <aside className="flex h-[560px] flex-col overflow-hidden rounded-lg border border-rule bg-surface">
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-rule px-5 py-3">
        <h2 className="text-[14px] font-semibold text-ink">
          บทสรุปการค้าชายแดนและเศรษฐกิจเงา
        </h2>
        <span
          className={`shrink-0 rounded border px-2 py-0.5 text-[10px] font-semibold ${regimeMeta.color}`}
        >
          {brief.regime_th ?? regimeMeta.label}
        </span>
      </div>

      {/* Scrollable editorial memo */}
      <div className="flex-1 divide-y divide-rule overflow-y-auto px-5">
        {/* Executive lead */}
        <div className="py-4">
          <p className="text-[13px] leading-relaxed text-ink">
            {brief.headline_th ?? brief.headline}
          </p>
        </div>

        {/* Anomaly breakdown ledger */}
        <div className="grid grid-cols-3 divide-x divide-rule py-3 text-center">
          <div className="pr-2">
            <span className="block text-[10px] text-muted">ชะลอตัวจริง</span>
            <span className="font-mono text-xl font-semibold text-neg tabular-nums">
              {brief.stats.true_economic_slowdowns.toLocaleString("th-TH")}
            </span>
          </div>
          <div className="px-2">
            <span className="block text-[10px] text-muted">จากซ่อมบำรุง</span>
            <span className="font-mono text-xl font-semibold text-warn tabular-nums">
              {brief.stats.maintenance_disruptions.toLocaleString("th-TH")}
            </span>
          </div>
          <div className="pl-2">
            <span className="block text-[10px] text-muted">จากภัยธรรมชาติ</span>
            <span className="font-mono text-xl font-semibold text-accent tabular-nums">
              {brief.stats.weather_disruptions.toLocaleString("th-TH")}
            </span>
          </div>
        </div>

        {/* Priority gateway notes */}
        <div className="py-3.5">
          <h3 className="mb-2 text-[11px] font-semibold text-muted">
            ภาพรวม 4 ด่านและเส้นทางยุทธศาสตร์
          </h3>
          <ul className="space-y-2">
            {brief.gateway_notes.map((g) => (
              <li key={g.route_id}>
                <button
                  type="button"
                  onClick={() => onSelectRoute(g.route_id)}
                  className="-mx-2 w-[calc(100%+16px)] rounded px-2 py-1.5 text-left text-[12px] leading-snug text-[#2E3540] transition hover:bg-paper"
                >
                  {g.note_th ?? g.note}
                </button>
              </li>
            ))}
          </ul>
        </div>

        {/* Top priority anomalies */}
        {brief.top_priority_anomalies.length > 0 && (
          <div className="py-3.5">
            <h3 className="mb-2 text-[11px] font-semibold text-muted">
              จุดที่ปริมาณรถหนักลดลงมากที่สุดในสายทางหลัก
            </h3>
            <div className="divide-y divide-rule/70">
              {brief.top_priority_anomalies.map((a) => (
                <button
                  key={a.anomaly_hash}
                  type="button"
                  onClick={() => onSelectRoute(a.route_id)}
                  className="flex w-full items-center justify-between gap-3 py-2 text-left transition hover:bg-paper/70"
                >
                  <div className="min-w-0">
                    <p className="truncate text-[12px] font-medium text-ink tabular-nums">
                      ทล.{a.route_id}
                      {a.control_section ? ` · ตอน ${a.control_section}` : ""}
                      {a.survey_point ? ` (กม. ${a.survey_point})` : ""}
                    </p>
                    <p className="truncate text-[11px] text-subtle">
                      {CLS_TH[a.classification] ?? a.classification}
                      {a.matched_event_count > 0
                        ? ` · เชื่อมโยงประกาศ ${a.matched_event_count} รายการ`
                        : ""}
                    </p>
                  </div>
                  <span className="shrink-0 font-mono text-xs font-semibold text-neg tabular-nums">
                    {a.heavy_change_pct !== null
                      ? `${a.heavy_change_pct.toFixed(1)}%`
                      : "—"}
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Analyst actions */}
        <div className="py-3.5">
          <h3 className="mb-2 text-[11px] font-semibold text-muted">
            ข้อเสนอแนะสำหรับนักวิเคราะห์
          </h3>
          <ol className="list-decimal space-y-1.5 pl-4 text-[12px] leading-relaxed text-[#2E3540]">
            {(brief.recommended_actions_th ?? brief.recommended_actions).map(
              (act, idx) => (
                <li key={idx}>{act}</li>
              )
            )}
          </ol>
        </div>
      </div>
    </aside>
  );
}
