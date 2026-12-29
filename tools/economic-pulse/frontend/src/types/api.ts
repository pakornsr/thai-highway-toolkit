export interface ScraperSourceStatus {
  id: "live_2569" | "open_data" | "gis_xhr" | "roadwork" | "weight_reports";
  label: string;
  label_th: string;
  job_name: string;
  tier: "lightweight" | "heavy" | "analytics";
  endpoint_url: string;
  status: "Healthy" | "Success" | "Changed" | "Failed" | "Idle";
  record_count: number;
  secondary_metric: string;
  last_synced_at: string | null;
  http_status_code: number | null;
  schedule: string | null;
  next_run_at: string | null;
  last_error: string | null;
  last_rows_added: number;
}

export interface ScrapeLogEntry {
  log_id: string;
  job_name: string;
  job_tier: string;
  trigger_type: string;
  status: "Success" | "Failed" | "Changed";
  rows_added: number;
  http_status_code: number | null;
  payload_sha256: string | null;
  started_at: string;
  finished_at: string;
  duration_ms: number;
  source_url: string;
  error_message: string | null;
  details?: Record<string, unknown>;
}

export interface ScraperStatusResponse {
  scheduler_running: boolean;
  timezone: string;
  lightweight_interval_hours: number;
  heavy_schedule: string;
  status_counts: Record<string, number>;
  sources: ScraperSourceStatus[];
  jobs: Array<{
    job_name: string;
    tier: string;
    description: string;
    schedule: string;
    next_run_at: string | null;
    last_run: ScrapeLogEntry | null;
  }>;
  recent_logs: ScrapeLogEntry[];
}

export interface CorridorPulse {
  corridor_key: string;
  route_id: string;
  priority_rank: number | null;
  is_priority_corridor: boolean;
  corridor_name_en: string;
  corridor_name_th: string;
  hub: string | null;
  corridor_type: string;
  border_or_port: string | null;
  latest_year_be: number | null;
  latest_year_ce: number | null;
  baseline_years: number[];
  matched_sections_count: number;
  total_latest_sections: number;
  aadt_latest_total: number | null;
  aadt_baseline_avg_total: number | null;
  aadt_change_pct: number | null;
  heavy_latest_total: number | null;
  heavy_baseline_avg_total: number | null;
  freight_momentum_pct: number | null;
  heavy_share_latest_pct: number | null;
  heavy_share_baseline_pct: number | null;
  heavy_share_delta_pp: number | null;
  momentum_score: number | null;
  weight_station_count: number;
  active_roadwork_count: number;
  active_weather_count: number;
  segment_anomaly_count: number;
  signal: string;
  attribution_reason: string;
  baseline_method: string;
  computed_at: string;
}

export interface MapCorridorLine {
  route_id: string;
  name: string;
  name_th: string;
  is_priority: boolean;
  priority_rank: number | null;
  hub: string | null;
  latest_year_be: number | null;
  aadt_latest_total: number | null;
  heavy_latest_total: number | null;
  heavy_share_latest_pct: number | null;
  freight_momentum_pct: number | null;
  momentum_score: number | null;
  weight_station_count: number;
  active_roadwork_count: number;
  signal: string;
  coords: [number, number][];
}

export interface StrategicGateway {
  id: string;
  name: string;
  name_th: string;
  kind: "border_gateway" | "industrial_hub";
  route_id: string;
  lat: number;
  lon: number;
  partner: string;
}

export interface WeightStationPoint {
  station_id: string;
  station_name: string;
  route_id: string | null;
  km_post: number | null;
  direction: string | null;
  province: string | null;
  highway_office: string | null;
  latitude: number;
  longitude: number;
  source_url: string | null;
  scraped_at: string | null;
}

export interface RoadworkAlertPoint {
  event_hash: string;
  route_id: string | null;
  route_id_raw: string | null;
  km_start: number | null;
  km_end: number | null;
  km_mid: number | null;
  event_category: string;
  severity: string;
  is_maintenance_related: boolean;
  is_weather_related: boolean;
  title: string;
  body_text: string;
  date_range_text: string | null;
  matched_keywords: string[];
  confidence: number;
  source_url: string;
  scraped_at: string;
  lat: number;
  lon: number;
}

export interface CameraPoint {
  cam_id: string;
  title: string;
  organization: string | null;
  route_id: string | null;
  latitude: number;
  longitude: number;
  image_url: string | null;
  stream_url: string | null;
  link_url: string | null;
  is_doh: boolean;
  source_url: string | null;
  scraped_at: string | null;
}

export interface MapLayersResponse {
  generated_at: string;
  corridors: MapCorridorLine[];
  gateways: StrategicGateway[];
  weight_stations: WeightStationPoint[];
  cameras?: CameraPoint[];
  roadwork_alerts: RoadworkAlertPoint[];
  roadwork_unmapped_count: number;
}

export interface CorridorMonthlyIndicator {
  record_hash: string;
  route_id: string;
  hub: string | null;
  indicator_code: string;
  indicator_name_th: string | null;
  year_be: number;
  month_num: number | null;
  period_label: string;
  value: number | null;
  prev_year_value: number | null;
  yoy_pct: number | null;
  unit_th: string | null;
  is_ytd_partial: boolean;
  source_org_th: string | null;
  source_url: string;
  scraped_at: string;
}

export interface DailyRoadTrafficRow {
  obs_date: string;
  agency: string;
  metric_group: string;
  all_vehicles: number | null;
  four_wheel_vehicles: number | null;
  heavy_other_vehicles: number | null;
  unit: string | null;
  source_url: string;
  scraped_at: string;
}

export interface Live2569Response {
  generated_at: string;
  traffic_index: {
    source_name: string;
    index_value: number;
    observed_at: string;
    source_url: string;
    scraped_at: string;
  } | null;
  cameras_summary: {
    total: number;
    doh_count: number;
    last_synced_at: string | null;
  };
  daily_road_latest: DailyRoadTrafficRow[];
  exat_14d_trend: Array<{
    obs_date: string;
    all_vehicles: number | null;
    four_wheel_vehicles: number | null;
    heavy_other_vehicles: number | null;
  }>;
  corridor_indicators: Record<string, CorridorMonthlyIndicator[]>;
  corridors_missing_2569_open_data: string[];
}

export interface EconomicsReport {
  generated_at: string;
  nongkhai_divergence: {
    summary: {
      latest_period?: string;
      latest_vpt_m_thb?: number;
      prev_vpt_m_thb?: number;
      vpt_yoy_pct?: number;
      trade_yoy_pct?: number;
      trucks_yoy_pct?: number;
    };
    series: Array<{
      period: string;
      year_be: number;
      month_num: number;
      trade_m_thb: number | null;
      trade_yoy_pct: number | null;
      loaded_trucks: number | null;
      value_per_truck_m_thb: number | null;
    }>;
    trade_source_url: string | null;
    truck_source_url: string | null;
  };
  nongkhai_empty_backhaul: {
    summary: {
      latest_period?: string;
      latest_inbound_empty_pct?: number;
      latest_outbound_empty_pct?: number;
      latest_total_empty_pct?: number;
      avg_12m_inbound_empty_pct?: number;
      avg_12m_outbound_empty_pct?: number;
    };
    series: Array<{
      period: string;
      year_be: number;
      month_num: number;
      loaded_in: number | null;
      loaded_out: number | null;
      empty_in: number | null;
      empty_out: number | null;
      inbound_empty_pct: number | null;
      outbound_empty_pct: number | null;
      total_empty_pct: number | null;
    }>;
    source_url: string | null;
  };
  mukdahan_divergence: {
    series: Array<{
      period: string;
      year_be: number;
      transit_m_thb: number | null;
      yoy_pct: number | null;
      is_partial: boolean;
      heavy_aadt: number | null;
    }>;
    source_url: string | null;
  };
  high_freq_pulse: {
    weekday_avg_heavy: number | null;
    weekend_avg_heavy: number | null;
    exat_daily_28d: Array<{
      date: string;
      label: string;
      weekday: string;
      is_weekend: boolean;
      all_vehicles: number | null;
      heavy_other: number | null;
      heavy_share_pct: number | null;
    }>;
    lcb_teu_24m: Array<{
      period: string;
      year_be: number;
      month_num: number;
      teu: number | null;
      yoy_pct: number | null;
    }>;
    lcb_source_url: string | null;
  };
  fleet_composition: {
    corridors: Array<{
      code: string;
      label_th: string;
      y2568: {
        w4_pct: number;
        w6_pct: number;
        w10_pct: number;
        trailer_pct: number;
        total_trucks: number;
      };
      y2562: {
        w4_pct: number;
        w6_pct: number;
        w10_pct: number;
        trailer_pct: number;
        total_trucks: number;
      } | null;
      trailer_delta_pp: number | null;
    }>;
  };
  weigh_station_check: {
    buckets: Array<{
      bucket: string;
      label_th: string;
      route_count: number;
      avg_heavy_share_pct: number | null;
      median_heavy_share_pct: number | null;
      median_momentum_pct: number | null;
      avg_heavy_volume: number | null;
    }>;
    material_slowdowns: Array<{
      route_id: string;
      name: string;
      year_be: number;
      heavy_baseline_avg: number | null;
      heavy_latest: number | null;
      heavy_change_pct: number | null;
      classification: string;
    }>;
  };
}

export interface AnomalyItem {
  anomaly_hash: string;
  scope: "corridor" | "segment";
  route_id: string;
  control_section: string | null;
  survey_point: string | null;
  corridor_name_en: string;
  is_priority_corridor: boolean;
  km_start: number | null;
  km_end: number | null;
  latest_year_be: number;
  baseline_years: number[];
  heavy_latest: number | null;
  heavy_baseline_avg: number | null;
  heavy_change_pct: number | null;
  aadt_latest: number | null;
  aadt_change_pct: number | null;
  classification: "MAINTENANCE_DISRUPTION" | "WEATHER_DISRUPTION" | "TRUE_ECONOMIC_SLOWDOWN";
  is_maintenance_explained: boolean;
  matched_event_count: number;
  summary_text: string;
  detected_at: string;
}

export interface ExecutiveBriefResponse {
  generated_at: string;
  regime: string;
  regime_th?: string;
  avg_priority_momentum_score: number;
  headline: string;
  headline_th?: string;
  stats: {
    corridors_tracked: number;
    aadt_records: number;
    weight_stations_tracked: number;
    active_roadwork_notices: number;
    anomalies_total: number;
    true_economic_slowdowns: number;
    maintenance_disruptions: number;
    weather_disruptions: number;
  };
  gateway_notes: Array<{
    route_id: string;
    hub: string | null;
    hub_th?: string;
    name: string;
    signal: string;
    momentum_pct: number | null;
    heavy_share_pct: number | null;
    latest_year_be: number | null;
    weight_stations: number;
    active_roadworks: number;
    note: string;
    note_th?: string;
  }>;
  top_priority_anomalies: AnomalyItem[];
  top_corridor_slowdowns: AnomalyItem[];
  recommended_actions: string[];
  recommended_actions_th?: string[];
}
