# คู่มือเชื่อมต่อข้อมูล Roadnet3 (กรมทางหลวง) แบบอ่านอย่างเดียว

แนวทางดึงข้อมูลสภาพทางและจราจรจาก `https://roadnet3.doh.go.th/` (โหมดอ่านอย่างเดียว — **ไม่เก็บรหัสผ่าน/cookie/token ในไฟล์**)

## 1. การล็อกอิน (Drupal 7)
1. `GET https://roadnet3.doh.go.th/` → ดึง hidden inputs จาก `<form id="user-login">` (`form_build_id`, `form_id`, `op`)
2. `POST https://roadnet3.doh.go.th/?destination=home` (`application/x-www-form-urlencoded`): `name`, `pass`, และ hidden fields ทั้งหมด
3. **การจัดการรหัสผ่าน:** ใช้ `ROADNET_USER` / `ROADNET_PASS` env vars, macOS Keychain (`security` service `roadnet3.doh.go.th`), หรือ `getpass` แบบซ่อนข้อความเท่านั้น — **ห้ามเขียนรหัสผ่านลงไฟล์สคริปต์/เอกสาร**

## 2. ข้อควรระวังสำคัญ: `csid` vs `section_part_id`
การเรียก API แต่ละตัวใช้ ID คนละตัวกัน:
- **`csid`** (`gid`): ใช้กับ `POST /ajax/survey_detail/{csid}`, `GET /dialog/section_detail/{csid}`, `POST /ajax/get-section-revision/{csid}`
- **`section_part_id`**: ใช้กับ `get-aadt`, `get-graph-data`, `get-surface-lane`, `get-asset/summary`, `get-curve-items`
- **`rid`** (`road_id`): ใช้กับ `POST /ajax/get-roaddetail/{rid}` (ค่าเฉลี่ยรายปีทั้งสายทาง)

## 3. ตาราง Endpoint หลัก
| ข้อมูล | Method & Endpoint | พารามิเตอร์ | สิ่งที่ได้ |
|---|---|---|---|
| ค้นหาตอน & แปลงรหัส ID | `POST /ajax/search-highway/` | `keyword`, `department=<dcode>` | `rid`, `csid`, `section_part_id`, `start/end`, `length`, `depot_name`, `proclaim_date` |
| ปริมาณจราจร AADT + %HV | `GET /ajax/get-aadt/{part_id}/{dcode}` | `part_id`, `dcode` | 13 ประเภทรถ (`BC, MC, PC, PC>7, LB, MB, HB, LT, MT, HT, TL, STL, AGV`), ยอดรวม `veh_t` (AADT), `*hvtot` (%HV) |
| สภาพทางราย 1 กม. | `GET /ajax/get-graph-data/{part_id}` | `part_id` | `kmstart/kmend`, `direction`, `lane_count`, `pavementtype`, `surveyyear`, `iriavg`, `ac_rut/conc_rut`, `ac_mpd/conc_mpd` |
| ค่าเฉลี่ยสภาพทางทั้งสาย | `POST /ajax/get-roaddetail/{rid}` | `year=2569/2568/...` | `iriavg`, `rutavg`, `mpdavg`, `skidavg` |
| ปีที่มีผลสำรวจ | `POST /ajax/survey_detail/{csid}` | `csid` | ปีที่มีข้อมูล `roadnet` และ `miis` |
| ผิวทางและช่องจราจร | `GET /ajax/get-surface-lane/{part_id}/{dcode}` | `part_id`, `dcode` | แถวจำแนกชนิดผิวทาง/ช่องจราจร |
| ทรัพย์สินสายทาง | `GET /ajax/get-asset/summary` | `csid={part_id}&dcode={dcode}` | จำนวน `overpass`, `lighting`, `pavilion`, `pipe`, `drainage` |
| ทางโค้งราบ | `GET /ajax/get-curve-items/{part_id}` | `part_id` | รายการโค้ง `km_curve_start/end`, `radius`, `direction`, `length_curve` |

## 4. ชั้นข้อมูล WFS ระดับจุด (GeoServer — เฉพาะหลังล็อกอิน)
Base URL: `https://roadnet3.doh.go.th/geoserver/roadnet/ows` (`service=WFS&version=1.0.0&request=GetFeature&outputFormat=application/json`)

| ชั้นข้อมูล (`typeName`) | การใช้งาน | ฟิลด์สำคัญ |
|---|---|---|
| `roadnet:surface_lane` | จำนวนช่องจราจร ความกว้างช่อง/ไหล่/เกาะกลาง | `km_start/end`, `lane_count`, `lane_count_geoserver`, `pave_width`, `shoulder_width_left/right`, `divide_width`, `surface_name` |
| `roadnet:23_layer_geoserver_value_iri` | คัดกรองจุดขรุขระ `IRI > 3.5` | `route`, `control`, `km`, `iri`, `year`, Point `[lon,lat]` |
| `roadnet:23_layer_geoserver_value_rutt` | คัดกรองจุดร่องล้อลึก `Rutting > 15 มม.` | `route`, `control`, `km`, `rutting`, `year`, Point `[lon,lat]` |
| `roadnet:23_layer_geoserver_value_mpd` | ตรวจความหยาบผิวทาง `MPD` | `route`, `control`, `km`, `texture`, `year`, Point `[lon,lat]` |
| `roadnet:v_acccase` | จุดอุบัติเหตุย้อนหลัง 5 ปี | `route`, `control`, `km`, `year`, `dead`, Point `[lon,lat]` |

> **ข้อควรระวังฟิลด์ `km` ใน WFS:** ค่าเมตรอาจตัดจุดทศนิยมทิ้ง (เช่น `"42+0450000000000017"`) สคริปต์ `roadnet_client.py` แปลงและปัดเศษเป็น `42+045` ให้อัตโนมัติ

## 5. การใช้งาน CLI (`tools/roadnet-client/roadnet_client.py`)
```zsh
# บันทึกบัญชีเข้า macOS Keychain (ครั้งเดียว, ไม่บังคับ)
python3 tools/roadnet-client/roadnet_client.py auth-save

# ดู AADT, %HV, กราฟ IRI/Rutting/MPD, ทรัพย์สิน และทางโค้ง
python3 tools/roadnet-client/roadnet_client.py --district <รหัสแขวง> section <สายทาง> <ตอนควบคุม>

# ดึงจุดวิกฤต IRI>3.5, Rutting>15, MPD และอุบัติเหตุ เฉพาะช่วง กม.
python3 tools/roadnet-client/roadnet_client.py --district <รหัสแขวง> hotspots <สายทาง> <ตอนควบคุม> --km-start 10+000 --km-end 15+000 --json

# ดูข้อมูลช่องจราจรและความกว้างผิวทาง
python3 tools/roadnet-client/roadnet_client.py --district <รหัสแขวง> lanes <สายทาง> <ตอนควบคุม> --json
```
