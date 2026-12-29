"use client";

import { Loader2, RefreshCw } from "lucide-react";
import type { ScraperSourceStatus } from "@/types/api";

interface ScraperControlPanelProps {
  sources: ScraperSourceStatus[];
  syncingJobs: Record<string, boolean>;
  onSyncNow: (jobName: string) => void;
  schedulerRunning: boolean;
  lightweightIntervalHours: number;
}

const SOURCE_LABELS_TH: Record<
  ScraperSourceStatus["id"],
  { title: string; subtitle: string }
> = {
  live_2569: {
    title: "ข้อมูลสด & รายเดือน 2569",
    subtitle: "กทพ./ทล. รายวัน · ท่าเรือแหลมฉบัง · ด่านหนองคาย/มุกดาหาร · กล้องสด",
  },
  open_data: {
    title: "ศูนย์ข้อมูลเปิดภาครัฐ",
    subtitle: "data.go.th CKAN API · ปริมาณจราจร AADT และโครงข่ายสายทาง",
  },
  gis_xhr: {
    title: "ข้อมูลพิกัดสถานีน้ำหนักและ GIS",
    subtitle: "highwayweigh.go.th XHR (Playwright) · พิกัดจริงทั่วประเทศ",
  },
  roadwork: {
    title: "ประกาศปิดเบี่ยงและงานซ่อมทาง",
    subtitle: "doh.go.th · แยกสายทางและช่วง กม. ด้วยการวิเคราะห์ข้อความไทย",
  },
  weight_reports: {
    title: "รายงาน Excel และ PDF กรมทางหลวง",
    subtitle: "สำนักอำนวยความปลอดภัย (bhs.doh.go.th)",
  },
};

const STATUS_META: Record<string, { label: string; dot: string; text: string }> =
  {
    Changed: { label: "พบข้อมูลใหม่", dot: "bg-pos", text: "text-pos" },
    Success: { label: "สำเร็จ", dot: "bg-accent", text: "text-accent" },
    Healthy: { label: "พร้อมใช้งาน", dot: "bg-pos", text: "text-pos" },
    Failed: { label: "ล้มเหลว", dot: "bg-neg", text: "text-neg" },
    Idle: { label: "รอซิงก์ครั้งแรก", dot: "bg-subtle", text: "text-muted" },
  };

function formatScheduleTh(tier: ScraperSourceStatus["tier"], hours: number) {
  return tier === "lightweight"
    ? `อัตโนมัติทุก ${hours} ชม.`
    : "อัตโนมัติทุกวันอาทิตย์ 03:00 น.";
}

function formatTsTh(iso: string | null): string {
  if (!iso) return "ยังไม่เคยซิงก์";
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

export default function ScraperControlPanel({
  sources,
  syncingJobs,
  onSyncNow,
  schedulerRunning,
  lightweightIntervalHours,
}: ScraperControlPanelProps) {
  return (
    <section className="overflow-hidden rounded-lg border border-rule bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-rule px-5 py-3">
        <div>
          <h2 className="text-[14px] font-semibold text-ink">
            สถานะการดึงข้อมูลอัตโนมัติ
          </h2>
          <p className="text-[11px] text-muted">
            ควบคุมรอบการซิงก์และตรวจสอบสุขภาพข้อมูลทั้ง 4 แหล่งของกรมทางหลวง
          </p>
        </div>
        <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted">
          <span
            className={`h-2 w-2 rounded-full ${
              schedulerRunning ? "bg-pos" : "bg-warn"
            }`}
          />
          {schedulerRunning
            ? "ตัวตั้งเวลาทำงานอยู่ (APScheduler)"
            : "ตัวตั้งเวลาหยุดชั่วคราว"}
        </span>
      </div>

      {/* Editorial data table — breaks up card-grid monotony */}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] border-collapse text-left text-[13px]">
          <thead>
            <tr className="border-b border-rule bg-[#FAFBFA] text-[11px] font-medium text-muted">
              <th className="px-5 py-2.5">แหล่งข้อมูล</th>
              <th className="px-4 py-2.5">รอบอัปเดต</th>
              <th className="px-4 py-2.5 text-right">จำนวนข้อมูล</th>
              <th className="px-4 py-2.5">สถานะล่าสุด</th>
              <th className="px-4 py-2.5">ซิงก์ล่าสุด</th>
              <th className="px-5 py-2.5 text-right">คำสั่ง</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-rule">
            {sources.map((src) => {
              const copy = SOURCE_LABELS_TH[src.id];
              const isSyncing = Boolean(syncingJobs[src.job_name]);
              const meta = isSyncing
                ? { label: "กำลังซิงก์…", dot: "bg-accent", text: "text-accent" }
                : (STATUS_META[src.status] ?? STATUS_META.Idle);

              return (
                <tr
                  key={src.id}
                  className="transition-colors hover:bg-[#FAFBFA]"
                >
                  <td className="px-5 py-3.5">
                    <div className="font-medium text-ink">
                      {copy?.title ?? src.label}
                    </div>
                    <div className="mt-0.5 text-[11px] text-muted">
                      {copy?.subtitle ?? src.label_th}
                    </div>
                    {src.last_error && (
                      <div className="mt-1 font-mono text-[11px] text-neg">
                        ข้อผิดพลาด: {src.last_error}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3.5 text-[12px] text-muted whitespace-nowrap">
                    {formatScheduleTh(src.tier, lightweightIntervalHours)}
                  </td>
                  <td className="px-4 py-3.5 text-right tabular-nums whitespace-nowrap">
                    <span className="font-mono font-semibold text-ink">
                      {src.record_count.toLocaleString("th-TH")}
                    </span>
                    <span className="ml-1 text-[11px] text-subtle">รายการ</span>
                  </td>
                  <td className="px-4 py-3.5 whitespace-nowrap">
                    <span
                      className={`inline-flex items-center gap-1.5 text-[12px] font-medium ${meta.text}`}
                    >
                      <span className={`h-2 w-2 rounded-full ${meta.dot}`} />
                      {meta.label}
                    </span>
                    {src.http_status_code !== null && (
                      <span className="ml-2 font-mono text-[10px] text-subtle tabular-nums">
                        HTTP {src.http_status_code}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3.5 font-mono text-[12px] text-muted tabular-nums whitespace-nowrap">
                    {formatTsTh(src.last_synced_at)}
                  </td>
                  <td className="px-5 py-3.5 text-right whitespace-nowrap">
                    <button
                      type="button"
                      disabled={isSyncing}
                      onClick={() => onSyncNow(src.job_name)}
                      className="inline-flex items-center gap-1.5 rounded-md border border-rule bg-surface px-3 py-1.5 text-[12px] font-medium text-ink transition hover:border-accent hover:text-accent disabled:cursor-wait disabled:opacity-60"
                    >
                      {isSyncing ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
                      ) : (
                        <RefreshCw className="h-3.5 w-3.5" />
                      )}
                      ซิงก์ตอนนี้
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
