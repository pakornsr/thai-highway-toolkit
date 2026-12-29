"use client";

import { useState } from "react";
import { ChevronDown, ChevronUp, ExternalLink, Loader2, Terminal } from "lucide-react";
import type { ScrapeLogEntry } from "@/types/api";

interface LogTerminalDrawerProps {
  open: boolean;
  onToggle: () => void;
  logs: ScrapeLogEntry[];
  activeSyncJobs: string[];
  clientEvents: Array<{ id: string; ts: string; line: string }>;
}

const LOG_STATUS_META: Record<string, { label: string; color: string }> = {
  Changed: { label: "พบข้อมูลใหม่", color: "text-emerald-400" },
  Success: { label: "สำเร็จ", color: "text-sky-300" },
  Failed: { label: "ล้มเหลว", color: "text-rose-400" },
};

const FILTER_TABS: Array<{ key: "ALL" | "Changed" | "Success" | "Failed"; label: string }> = [
  { key: "ALL", label: "ทั้งหมด" },
  { key: "Changed", label: "พบข้อมูลใหม่" },
  { key: "Success", label: "สำเร็จ" },
  { key: "Failed", label: "ล้มเหลว" },
];

function shortTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString("th-TH", {
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return iso;
  }
}

export default function LogTerminalDrawer({
  open,
  onToggle,
  logs,
  activeSyncJobs,
  clientEvents,
}: LogTerminalDrawerProps) {
  const [filter, setFilter] = useState<"ALL" | "Changed" | "Success" | "Failed">("ALL");

  const filteredLogs =
    filter === "ALL" ? logs : logs.filter((l) => l.status === filter);

  return (
    <div className="fixed inset-x-0 bottom-0 z-[1000] border-t border-rule bg-surface shadow-[0_-4px_20px_rgba(20,24,31,0.06)]">
      {/* Minimal light bar */}
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-center justify-between px-5 py-2.5 text-left text-xs transition hover:bg-paper"
      >
        <div className="flex items-center gap-2.5">
          <Terminal className="h-3.5 w-3.5 text-accent" />
          <span className="font-semibold text-ink">
            บันทึกการทำงานของตัวดึงข้อมูล
          </span>
          <span className="font-mono text-[11px] text-subtle tabular-nums">
            ({logs.length} รอบ)
          </span>
          {activeSyncJobs.length > 0 && (
            <span className="inline-flex items-center gap-1 rounded bg-accentSoft px-2 py-0.5 text-[11px] font-medium text-accent">
              <Loader2 className="h-3 w-3 animate-spin" />
              กำลังทำงาน: {activeSyncJobs.join(", ")}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5 text-[11px] text-muted">
          <span>{open ? "ซ่อน" : "เปิดดู"}</span>
          {open ? (
            <ChevronDown className="h-4 w-4" />
          ) : (
            <ChevronUp className="h-4 w-4" />
          )}
        </div>
      </button>

      {open && (
        <div className="border-t border-rule bg-[#14181F] px-5 pb-4 pt-3 text-slate-200">
          <div className="mb-2.5 flex flex-wrap items-center gap-1.5">
            {FILTER_TABS.map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setFilter(tab.key)}
                className={`rounded px-2.5 py-0.5 text-[11px] font-medium transition ${
                  filter === tab.key
                    ? "bg-white/15 text-white"
                    : "text-slate-400 hover:bg-white/5 hover:text-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="h-44 overflow-y-auto rounded-md border border-slate-800 bg-[#0D1016] p-3 font-mono text-[11px] leading-relaxed tabular-nums">
            {clientEvents.map((ev) => (
              <div key={ev.id} className="text-sky-300">
                <span className="text-slate-500">[{ev.ts}]</span>{" "}
                <span className="text-slate-400">[UI]</span> {ev.line}
              </div>
            ))}

            {filteredLogs.length === 0 && clientEvents.length === 0 && (
              <p className="text-slate-500">
                ยังไม่มีประวัติในตัวกรองนี้ กด “ซิงก์ตอนนี้” เพื่อเริ่มดึงข้อมูลล่าสุด
              </p>
            )}

            {filteredLogs.map((log) => {
              const sm = LOG_STATUS_META[log.status] ?? {
                label: log.status,
                color: "text-slate-300",
              };
              return (
                <div
                  key={log.log_id}
                  className="flex flex-wrap items-baseline gap-x-2 border-b border-slate-800/70 py-1 last:border-b-0"
                >
                  <span className="text-slate-500">
                    [{shortTime(log.finished_at)}]
                  </span>
                  <span className="text-slate-200">{log.job_name}</span>
                  <span className="text-slate-500">({log.trigger_type})</span>
                  <span className={`font-semibold ${sm.color}`}>
                    {sm.label}
                  </span>
                  {log.http_status_code !== null && (
                    <span className="text-slate-300">
                      HTTP {log.http_status_code}
                    </span>
                  )}
                  <span className="text-emerald-400">+{log.rows_added} แถว</span>
                  <span className="text-slate-500">
                    {Math.round(log.duration_ms)} ms
                  </span>
                  {log.source_url && log.source_url.startsWith("http") && (
                    <a
                      href={log.source_url.split("|")[0].trim()}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-0.5 truncate text-slate-400 hover:text-white hover:underline"
                    >
                      {log.source_url.slice(0, 64)}
                      <ExternalLink className="h-2.5 w-2.5 shrink-0" />
                    </a>
                  )}
                  {log.error_message && (
                    <span className="w-full pl-4 text-rose-400">
                      ↳ {log.error_message}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
