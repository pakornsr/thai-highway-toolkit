"""Map geometry, corridor interpolation, and automated brief helpers for the Dashboard API."""

from __future__ import annotations

import math
from typing import Any

# Representative highway waypoints (WGS84 [lat, lon]) anchored on real DOH station & hub coords.
CORRIDOR_GEOMETRIES: dict[str, dict[str, Any]] = {
    "212": {
        "name": "Route 212 — Mukdahan / Mekong Border Corridor",
        "max_km": 580.0,
        "coords": [
            [17.878, 102.742],  # Nong Khai junction
            [18.362, 103.650],  # Bueng Kan
            [17.608, 104.540],  # Tha Uthen DOH Weight Station (real)
            [17.394, 104.779],  # Nakhon Phanom
            [16.841, 104.725],  # That Phanom
            [16.545, 104.723],  # Mukdahan (2nd Friendship Bridge)
            [15.864, 104.626],  # Amnat Charoen
            [15.229, 104.857],  # Ubon Ratchathani
        ],
    },
    "2": {
        "name": "Route 2 — Nong Khai / Mittraphap Corridor",
        "max_km": 510.0,
        "coords": [
            [14.528, 100.910],  # Saraburi junction
            [14.843, 101.619],  # Sikhio DOH Weight Station (real)
            [14.972, 102.097],  # Nakhon Ratchasima
            [15.092, 102.248],  # Non Sung DOH Weight Station (real)
            [15.859, 102.624],  # Phon DOH Weight Station (real)
            [16.432, 102.824],  # Khon Kaen
            [16.765, 102.814],  # Nam Phong DOH Weight Station (real)
            [17.414, 102.787],  # Udon Thani
            [17.742, 102.774],  # Nong Khai DOH Weight Station (real)
            [17.878, 102.742],  # 1st Thai-Lao Friendship Bridge
        ],
    },
    "7": {
        "name": "Route 7 — Laem Chabang / EEC Motorway",
        "max_km": 150.0,
        "coords": [
            [13.738, 100.642],  # Bangkok (Srinakarin)
            [13.686, 100.750],  # Suvarnabhumi
            [13.560, 100.970],  # Chachoengsao / Bang Pakong
            [13.321, 101.010],  # Bang Phra M7 Weight Station (real)
            [13.116, 100.968],  # Nong Kham / Laem Chabang M7 Weight Station (real)
            [13.081, 100.888],  # Laem Chabang Deep Sea Port
            [12.847, 100.976],  # Huai Yai M7 Weight Station (real)
            [12.754, 100.994],  # Khao Chi On M7 Weight Station (real)
            [12.725, 101.016],  # U-Tapao / EEC M7 Weight Station (real)
        ],
    },
    "4": {
        "name": "Route 4 — Sadao / Phetkasem Corridor",
        "max_km": 1270.0,
        "coords": [
            [13.720, 100.410],  # Bangkok West
            [13.776, 100.179],  # Nakhon Chai Si Weight Station (real)
            [13.641, 99.852],   # Photharam Weight Station (real)
            [13.105, 99.941],   # Phetchaburi
            [12.568, 99.958],   # Hua Hin
            [11.899, 99.794],   # Prachuap Khiri Khan Weight Station (real)
            [10.966, 99.319],   # Chumphon Weight Station (real)
            [10.595, 99.131],   # Tha Sae Weight Station (real)
            [9.139, 99.333],    # Surat Thani
            [8.229, 98.809],    # Krabi Weight Station (real)
            [7.556, 99.611],    # Trang
            [7.008, 100.474],   # Hat Yai
            [6.826, 100.461],   # Hat Yai Weight Station (real)
            [6.519, 100.418],   # Sadao Border Checkpoint
        ],
    },
    "1": {
        "name": "Route 1 — Phahonyothin Northern Spine",
        "max_km": 995.0,
        "coords": [
            [13.940, 100.625],  # Bangkok North
            [14.443, 100.880],  # Saraburi / Wang Noi
            [15.694, 100.125],  # Nakhon Sawan
            [16.883, 99.126],   # Tak
            [18.186, 99.408],   # Ko Kha Weight Station (real)
            [19.414, 99.770],   # Mae Chai Weight Station (real)
            [20.433, 99.882],   # Mae Sai Border
        ],
    },
    "9": {
        "name": "Route 9 — Outer Ring Road (Kanchanaphisek)",
        "max_km": 170.0,
        "coords": [
            [13.635, 100.655],
            [13.738, 100.703],
            [13.920, 100.715],
            [14.120, 100.618],
            [14.080, 100.440],
            [13.820, 100.412],
            [13.640, 100.430],
        ],
    },
}

STRATEGIC_GATEWAYS: list[dict[str, Any]] = [
    {
        "id": "gw_mukdahan",
        "name": "Mukdahan Gateway",
        "name_th": "ด่านมุกดาหาร (สะพานมิตรภาพฯ 2)",
        "kind": "border_gateway",
        "route_id": "212",
        "lat": 16.545,
        "lon": 104.723,
        "partner": "Laos / Vietnam (Savannakhet EWEC)",
    },
    {
        "id": "gw_nongkhai",
        "name": "Nong Khai Gateway",
        "name_th": "ด่านหนองคาย (สะพานมิตรภาพฯ 1)",
        "kind": "border_gateway",
        "route_id": "2",
        "lat": 17.878,
        "lon": 102.742,
        "partner": "Laos / China Rail (Vientiane)",
    },
    {
        "id": "gw_sadao",
        "name": "Sadao Gateway",
        "name_th": "ด่านศุลกากรสะเดา",
        "kind": "border_gateway",
        "route_id": "4",
        "lat": 6.519,
        "lon": 100.418,
        "partner": "Malaysia (Bukit Kayu Hitam)",
    },
    {
        "id": "hub_laem_chabang",
        "name": "Laem Chabang Port (EEC)",
        "name_th": "ท่าเรือแหลมฉบัง / EEC",
        "kind": "industrial_hub",
        "route_id": "7",
        "lat": 13.081,
        "lon": 100.888,
        "partner": "Deep-Sea Export Container Hub",
    },
    {
        "id": "hub_utapao",
        "name": "Map Ta Phut / U-Tapao EEC",
        "name_th": "มาบตาพุด / อู่ตะเภา EEC",
        "kind": "industrial_hub",
        "route_id": "7",
        "lat": 12.708,
        "lon": 101.005,
        "partner": "Petrochemical & Air Cargo Hub",
    },
    {
        "id": "hub_bangkok",
        "name": "Bangkok Logistics Core",
        "name_th": "ศูนย์กลางโลจิสติกส์กรุงเทพฯ-ปริมณฑล",
        "kind": "industrial_hub",
        "route_id": "9",
        "lat": 13.756,
        "lon": 100.502,
        "partner": "National Distribution & Outer Ring",
    },
    {
        "id": "hub_korat",
        "name": "Nakhon Ratchasima Hub",
        "name_th": "ศูนย์กระจายสินค้านครราชสีมา",
        "kind": "industrial_hub",
        "route_id": "2",
        "lat": 14.972,
        "lon": 102.097,
        "partner": "Northeast Inland Port Gateway",
    },
    {
        "id": "gw_maesot",
        "name": "Mae Sot Gateway",
        "name_th": "ด่านแม่สอด",
        "kind": "border_gateway",
        "route_id": "1",
        "lat": 16.691,
        "lon": 98.518,
        "partner": "Myanmar (Myawaddy)",
    },
]


def _haversine_km(a: list[float], b: list[float]) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def interpolate_point_on_corridor(route_id: str | None, km_post: float | None) -> tuple[float, float] | None:
    """Interpolate a [lat, lon] position along a corridor polyline given a KM post."""
    if not route_id:
        return None
    norm_id = route_id[1:] if route_id.upper().startswith("M") and route_id[1:].isdigit() else route_id
    geom = CORRIDOR_GEOMETRIES.get(norm_id)
    if not geom:
        # Fallback to Bangkok centroid offset so unmapped routes never crash rendering
        return None
    coords: list[list[float]] = geom["coords"]
    if len(coords) < 2:
        return coords[0][0], coords[0][1]

    max_km = float(geom.get("max_km", 500.0))
    frac = 0.5 if km_post is None else max(0.05, min(0.95, float(km_post) / max_km))

    seg_lens = [_haversine_km(coords[i], coords[i + 1]) for i in range(len(coords) - 1)]
    total_len = sum(seg_lens)
    if total_len <= 0:
        return coords[0][0], coords[0][1]

    target = frac * total_len
    acc = 0.0
    for i, slen in enumerate(seg_lens):
        if acc + slen >= target or i == len(seg_lens) - 1:
            local = (target - acc) / slen if slen > 0 else 0.0
            lat = coords[i][0] + local * (coords[i + 1][0] - coords[i][0])
            lon = coords[i][1] + local * (coords[i + 1][1] - coords[i][1])
            return round(lat, 5), round(lon, 5)
        acc += slen
    return coords[-1][0], coords[-1][1]
