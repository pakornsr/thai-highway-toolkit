"use client";

import { useEffect, useRef, useState } from "react";
import L from "leaflet";
import { X } from "lucide-react";
import type { MapLayersResponse } from "@/types/api";

interface ThailandSupplyMapProps {
  layers: MapLayersResponse | null;
  selectedRouteId: string | null;
  focusPoint: { lat: number; lon: number; zoom?: number; key: number } | null;
  onSelectRoute: (routeId: string | null) => void;
}

const HUB_TH: Record<string, string> = {
  "212": "มุกดาหาร",
  "2": "หนองคาย",
  "7": "แหลมฉบัง",
  "4": "สะเดา",
  "1": "พหลโยธิน",
  "9": "วงแหวนฯ",
};

const CAT_TH: Record<string, string> = {
  road_closure: "ปิดถนน",
  bridge_repair: "ซ่อมสะพาน",
  lane_diversion: "ปิดเบี่ยงจราจร",
  construction: "ก่อสร้าง",
  maintenance: "ซ่อมบำรุง",
  flood: "น้ำท่วม",
  accident: "อุบัติเหตุ",
};

function escapeHtml(raw: string | null | undefined): string {
  if (!raw) return "";
  return String(raw)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function lineColor(routeId: string, signal: string, isPriority: boolean): string {
  if (!isPriority) return "#9CA3AF";
  if (signal === "SLOWDOWN") return "#B91C1C";
  if (signal === "MAINTENANCE_MASKED") return "#B45309";
  if (routeId === "7") return "#1D4ED8";
  return "#006B3F";
}

export default function ThailandSupplyMap({
  layers,
  selectedRouteId,
  focusPoint,
  onSelectRoute,
}: ThailandSupplyMapProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const groupRef = useRef<L.LayerGroup | null>(null);

  const [showRoutes, setShowRoutes] = useState(true);
  const [showGateways, setShowGateways] = useState(true);
  const [showStations, setShowStations] = useState(true);
  const [showCameras, setShowCameras] = useState(false);
  const [showAlerts, setShowAlerts] = useState(true);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const map = L.map(containerRef.current, {
      center: [13.45, 101.35],
      zoom: 6,
      minZoom: 5,
      maxZoom: 17,
      zoomControl: false,
      preferCanvas: true,
    });
    L.control.zoom({ position: "bottomright" }).addTo(map);

    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution:
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      maxZoom: 19,
      className: "thai-map-tiles",
    }).addTo(map);

    groupRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      groupRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const group = groupRef.current;
    if (!map || !group || !layers) return;

    group.clearLayers();

    if (showRoutes) {
      for (const line of layers.corridors) {
        const isSelected = selectedRouteId === line.route_id;
        const dimmed = selectedRouteId !== null && !isSelected;
        const color = lineColor(line.route_id, line.signal, line.is_priority);

        if (!dimmed) {
          L.polyline(line.coords, {
            color: "#FFFFFF",
            weight: isSelected ? 9 : line.is_priority ? 6.5 : 3.5,
            opacity: 0.9,
            lineCap: "round",
            lineJoin: "round",
            interactive: false,
          }).addTo(group);
        }

        const poly = L.polyline(line.coords, {
          color,
          weight: isSelected ? 5 : line.is_priority ? 3.5 : 1.75,
          opacity: dimmed ? 0.18 : line.is_priority ? 0.95 : 0.6,
          dashArray: line.is_priority ? undefined : "5 5",
          lineCap: "round",
          lineJoin: "round",
        }).addTo(group);

        const pctStr =
          line.freight_momentum_pct !== null
            ? `${line.freight_momentum_pct >= 0 ? "+" : ""}${line.freight_momentum_pct.toFixed(1)}%`
            : "—";
        poly.bindPopup(
          `<div style="min-width:205px;font-size:12px;line-height:1.5">
            <div style="font-weight:700;color:#18181b">ทล.${escapeHtml(line.route_id)} · ${escapeHtml(HUB_TH[line.route_id] ?? "")}</div>
            <div style="color:#52525b;font-size:11px;margin-bottom:6px">${escapeHtml(line.name_th)}</div>
            <div style="display:grid;grid-template-columns:1fr auto;gap:2px 12px;font-size:11px;border-top:1px solid #e5e5de;padding-top:5px">
              <span style="color:#71717a">เทียบฐานปีก่อน</span><span style="font-family:monospace;font-weight:600;color:${color}">${pctStr}</span>
              <span style="color:#71717a">สัดส่วนรถหนัก</span><span style="font-family:monospace">${line.heavy_share_latest_pct !== null ? line.heavy_share_latest_pct.toFixed(1) + "%" : "—"}</span>
              <span style="color:#71717a">ด่านชั่ง</span><span style="font-family:monospace">${line.weight_station_count} แห่ง</span>
              <span style="color:#71717a">ฐาน AADT รายปี</span><span style="font-family:monospace">ปี ${line.latest_year_be ?? "—"}</span>
            </div>
          </div>`
        );
        poly.on("click", () => onSelectRoute(line.route_id));
      }
    }

    if (showStations) {
      for (const ws of layers.weight_stations) {
        const norm =
          ws.route_id && ws.route_id.startsWith("M")
            ? ws.route_id.slice(1)
            : ws.route_id;
        const dimmed = selectedRouteId !== null && norm !== selectedRouteId;

        const m = L.circleMarker([ws.latitude, ws.longitude], {
          radius: dimmed ? 2.5 : 4,
          fillColor: "#18181B",
          color: "#FFFFFF",
          weight: 1.2,
          opacity: dimmed ? 0.2 : 0.9,
          fillOpacity: dimmed ? 0.15 : 0.8,
        }).addTo(group);

        m.bindPopup(
          `<div style="min-width:215px;font-size:12px;line-height:1.5">
            <div style="font-size:10px;color:#006b3f;font-weight:600">ด่านชั่งน้ำหนัก · กรมทางหลวง</div>
            <div style="font-weight:600;color:#18181b;margin-top:1px">${escapeHtml(ws.station_name)}</div>
            <div style="margin-top:5px;border-top:1px solid #e5e5de;padding-top:4px;font-size:11px;color:#52525b">
              <div>สายทาง <b>${escapeHtml(ws.route_id ?? "—")}</b>${ws.km_post !== null ? ` · กม.${ws.km_post}` : ""}</div>
              <div>${escapeHtml(ws.direction ?? "—")} · จ.${escapeHtml(ws.province ?? "—")}</div>
            </div>
          </div>`
        );
      }
    }

    if (showCameras && layers.cameras) {
      for (const cam of layers.cameras) {
        const norm =
          cam.route_id && cam.route_id.startsWith("M")
            ? cam.route_id.slice(1)
            : cam.route_id;
        const dimmed =
          selectedRouteId !== null && norm !== null && norm !== selectedRouteId;

        const m = L.circleMarker([cam.latitude, cam.longitude], {
          radius: dimmed ? 2.2 : 3.6,
          fillColor: "#0369A1",
          color: "#FFFFFF",
          weight: 1,
          opacity: dimmed ? 0.2 : 0.9,
          fillOpacity: dimmed ? 0.15 : 0.85,
        }).addTo(group);

        const cleanUrl = (u: string | null) =>
          u && !u.includes("X.X.X.X") ? escapeHtml(u) : "";
        const safeStream = cleanUrl(cam.stream_url);
        const safeImg = cleanUrl(cam.image_url);
        const safeLink = safeStream || safeImg || cleanUrl(cam.link_url);
        const linkLabel = safeStream ? "เปิดสตรีมสด (.m3u8)" : "เปิดภาพจากกล้อง";
        m.bindPopup(
          `<div style="min-width:215px;font-size:12px;line-height:1.5">
            <div style="font-size:10px;color:#0369a1;font-weight:600">กล้อง CCTV · กรมทางหลวง</div>
            <div style="font-weight:600;color:#18181b;margin-top:1px">${escapeHtml(cam.title)}</div>
            <div style="margin-top:4px;font-size:11px;color:#52525b">
              ${cam.route_id ? `ทล.${escapeHtml(cam.route_id)} · ` : ""}รหัส ${escapeHtml(cam.cam_id)}
            </div>
            ${
              safeLink
                ? `<a href="${safeLink}" target="_blank" rel="noreferrer" style="display:inline-block;margin-top:5px;font-size:11px;color:#0369a1;text-decoration:underline">${linkLabel}</a>`
                : ""
            }
          </div>`
        );
      }
    }

    if (showGateways) {
      for (const gw of layers.gateways) {
        const isBorder = gw.kind === "border_gateway";
        const bg = isBorder ? "#006B3F" : "#1D4ED8";
        const icon = L.divIcon({
          className: "",
          html: `<div style="width:16px;height:16px;display:flex;align-items:center;justify-content:center;">
            <span style="width:11px;height:11px;background:${bg};border:2px solid #FFFFFF;box-shadow:0 1px 4px rgba(0,0,0,0.35);${
              isBorder ? "transform:rotate(45deg);border-radius:2px;" : "border-radius:999px;"
            }"></span>
          </div>`,
          iconSize: [16, 16],
          iconAnchor: [8, 8],
        });
        const m = L.marker([gw.lat, gw.lon], { icon }).addTo(group);
        m.bindTooltip(escapeHtml(gw.name_th), { direction: "top", offset: [0, -8] });
        m.bindPopup(
          `<div style="min-width:200px;font-size:12px;line-height:1.5">
            <div style="font-size:10px;color:${bg};font-weight:600">${
              isBorder ? "ด่านพรมแดน" : "ท่าเรือ / ย่านอุตสาหกรรม"
            }</div>
            <div style="font-weight:700;color:#18181b">${escapeHtml(gw.name_th)}</div>
            <div style="font-size:11px;color:#52525b;margin-top:2px">ทล.${escapeHtml(gw.route_id)} · ${escapeHtml(gw.partner)}</div>
          </div>`
        );
        m.on("click", () => onSelectRoute(gw.route_id));
      }
    }

    if (showAlerts) {
      for (const alert of layers.roadwork_alerts) {
        const isAccident = alert.event_category === "accident";
        const isSevere =
          alert.event_category === "road_closure" ||
          alert.event_category === "flood";
        const bg = isAccident || isSevere ? "#B91C1C" : "#B45309";
        const glyph = isAccident ? "×" : "!";
        const icon = L.divIcon({
          className: "",
          html: `<div style="width:18px;height:18px;border-radius:999px;background:${bg};border:2px solid #FFFFFF;color:#FFFFFF;font-size:11px;font-weight:700;display:flex;align-items:center;justify-content:center;box-shadow:0 1px 5px rgba(0,0,0,0.35);">${glyph}</div>`,
          iconSize: [18, 18],
          iconAnchor: [9, 9],
        });

        const kmText =
          alert.km_start !== null
            ? alert.km_end !== null && alert.km_end !== alert.km_start
              ? `กม.${alert.km_start}–${alert.km_end}`
              : `กม.${alert.km_start}`
            : "";

        const m = L.marker([alert.lat, alert.lon], { icon }).addTo(group);
        m.bindPopup(
          `<div style="min-width:240px;max-width:280px;font-size:12px;line-height:1.5">
            <div style="font-size:10px;color:${bg};font-weight:700">${escapeHtml(CAT_TH[alert.event_category] ?? alert.event_category)}${kmText ? ` · ${escapeHtml(kmText)}` : ""}</div>
            <div style="font-weight:600;color:#18181b;margin-top:2px">${escapeHtml(alert.title)}</div>
            <div style="font-size:11px;color:#52525b;margin-top:4px">${escapeHtml(alert.body_text.slice(0, 140))}${alert.body_text.length > 140 ? "…" : ""}</div>
            ${alert.source_url ? `<a href="${escapeHtml(alert.source_url)}" target="_blank" rel="noreferrer" style="display:inline-block;margin-top:5px;font-size:11px;color:#006b3f;text-decoration:underline">ดูต้นทาง</a>` : ""}
          </div>`
        );
      }
    }
  }, [
    layers,
    selectedRouteId,
    showRoutes,
    showGateways,
    showStations,
    showCameras,
    showAlerts,
    onSelectRoute,
  ]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !layers) return;
    if (!selectedRouteId) {
      map.flyTo([13.45, 101.35], 6, { duration: 0.5 });
      return;
    }
    const target = layers.corridors.find((c) => c.route_id === selectedRouteId);
    if (target && target.coords.length >= 2) {
      map.flyToBounds(L.latLngBounds(target.coords), {
        padding: [60, 60],
        duration: 0.55,
        maxZoom: 9,
      });
    }
  }, [selectedRouteId, layers]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !focusPoint) return;
    map.flyTo([focusPoint.lat, focusPoint.lon], focusPoint.zoom ?? 12, {
      duration: 0.55,
    });
  }, [focusPoint]);

  const wsCount = layers?.weight_stations.length ?? 0;
  const camCount = layers?.cameras?.length ?? 0;
  const alertCount = layers?.roadwork_alerts.length ?? 0;

  return (
    <div className="relative h-full w-full">
      <div ref={containerRef} className="h-full w-full" />

      {/* Active route focus chip (top-left) */}
      {selectedRouteId && (
        <div className="absolute left-3 top-3 z-[400]">
          <button
            type="button"
            onClick={() => onSelectRoute(null)}
            className="inline-flex items-center gap-1.5 rounded border border-[#D4D4CC] bg-white px-2.5 py-1.5 text-xs font-medium text-ink shadow-sm hover:bg-paper"
          >
            กำลังดู ทล.{selectedRouteId} {HUB_TH[selectedRouteId] ?? ""}
            <X className="h-3.5 w-3.5 text-subtle" />
          </button>
        </div>
      )}

      {/* Compact map layer toggles (top-right) */}
      <div className="absolute right-3 top-3 z-[400] flex flex-wrap items-center gap-1 rounded border border-[#D4D4CC] bg-white p-1 shadow-sm text-[11px]">
        <button
          type="button"
          onClick={() => setShowRoutes((v) => !v)}
          className={`rounded-sm px-2 py-1 font-medium transition ${
            showRoutes ? "bg-ink text-white" : "text-muted hover:bg-paper"
          }`}
        >
          เส้นทาง
        </button>
        <button
          type="button"
          onClick={() => setShowGateways((v) => !v)}
          className={`rounded-sm px-2 py-1 font-medium transition ${
            showGateways ? "bg-ink text-white" : "text-muted hover:bg-paper"
          }`}
        >
          ด่านชายแดน
        </button>
        <button
          type="button"
          onClick={() => setShowStations((v) => !v)}
          className={`rounded-sm px-2 py-1 font-medium tabular-nums transition ${
            showStations ? "bg-ink text-white" : "text-muted hover:bg-paper"
          }`}
        >
          ด่านชั่ง {wsCount}
        </button>
        {camCount > 0 && (
          <button
            type="button"
            onClick={() => setShowCameras((v) => !v)}
            className={`rounded-sm px-2 py-1 font-medium tabular-nums transition ${
              showCameras ? "bg-[#0369A1] text-white" : "text-muted hover:bg-paper"
            }`}
          >
            กล้อง {camCount}
          </button>
        )}
        <button
          type="button"
          onClick={() => setShowAlerts((v) => !v)}
          className={`rounded-sm px-2 py-1 font-medium tabular-nums transition ${
            showAlerts
              ? "bg-roadwork text-white"
              : "text-muted hover:bg-paper"
          }`}
        >
          เหตุการณ์ {alertCount}
        </button>
      </div>

      {/* Tiny inline legend (bottom-left) */}
      <div className="pointer-events-none absolute bottom-3 left-3 z-[400] flex flex-wrap items-center gap-x-3 gap-y-1 rounded border border-[#D4D4CC] bg-white/95 px-2.5 py-1.5 text-[11px] text-muted shadow-sm">
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rotate-45 bg-doh" /> ด่านชายแดน
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-full bg-motorway" /> ท่าเรือ/EEC
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-full bg-ink" /> ด่านชั่ง
        </span>
        {showCameras && camCount > 0 && (
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-[#0369A1]" /> กล้อง ทล.
          </span>
        )}
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-full bg-roadwork" /> ปิดทาง/ซ่อม
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-full bg-alert" /> อุบัติเหตุ
        </span>
      </div>
    </div>
  );
}
