# Thai Highway Engineering Toolkit

ชุดสคริปต์ Python CLI, ฟอนต์ CAD ภาษาไทย (`thai_uni.shx`) และ 10 AI Agent Skills สำหรับงานวิศวกรรมทางหลวงในไทย ใช้งานได้กับทุกจังหวัดและทุกพื้นที่ โดยไม่ผูกกับฐานข้อมูลเฉพาะพื้นที่หรือรหัสผ่านใดๆ

## สิ่งที่อยู่ใน repo

### 1. AI Agent Skills (`.agents/skills/` รวม 10 skills)

| Skill | หน้าที่หลัก |
|---|---|
| `tpso-material-prices` | ดึงราคาวัสดุก่อสร้างรายจังหวัดและส่วนกลางจาก API กระทรวงพาณิชย์ (CmiPrice / TPSO) และจับคู่รายการ `.xlsm` ตามลำดับชั้นกรมบัญชีกลาง |
| `road-estimate-audit` | ตรวจไฟล์ประมาณการ `.xlsm` แบบ read-only (`audit_xlsm.py`: XML/VBA, สูตร error, `calcChain`, `wrapText`, หน้าพิมพ์) |
| `doh-cross-section-baseline` | สร้างและเทียบฐานรูปตัดตามขวางมาตรฐาน (`build_cs_baseline.py`) จาก Roadnet3, ภาพดาวเทียม และมาตรฐานเรขาคณิตทางหลวง |
| `thai-highway-cad` | ตรวจไฟล์ DXF/DWG (`audit_and_prep_cad.py`), สร้างแบบ A3 ตั้งต้น 3 แผ่น (`dxf_scaffold.py`) และพลอตขาว-ดำ 300/450 DPI (`plot_dxf_crisp.py`) รองรับ `thai_uni.shx` |
| `survey-road-soft-spots` | เตรียมชุดสำรวจ Street View และ Satellite (`plan_survey.py`), กรองจุดวิกฤต IRI/Rutting และรวมปริมาณงานแก้ซอฟ (`summarize.py`) |
| `road-gis-tools` | แปลงพิกัด กม. กับ Lat/Long, กรองโค้ง (`road_gis.py`) และปรับเทียบหลัก กม. แบบ piecewise (`calibrate_reference.py`) จาก Shapefile ทางหลวงของคุณเอง |
| `material-haul-distance` | คำนวณระยะทางขนส่งวัสดุจากพิกัดแหล่งวัสดุผ่านโครงข่ายถนน Valhalla (`haul.py`) พร้อมเส้นทาง GeoJSON และลิงก์ Google Maps |
| `highway-plan-reviewer` | แนวทางตรวจความสอดคล้องระหว่างแบบ ปริมาณ ต้นทุน และรายงาน รวมถึงขั้นตอนตรวจราคาน้ำมัน ปตท. |
| `rmms-planning-guide` | แนวทางจัดทำ ตรวจ และติดตามแผนงานบำรุงปกติในระบบ RMMS2 |
| `underpass-cad-guide` | ขั้นตอนสำรวจ GIS/Street View และทำแบบแนวคิดทางลอดกลับรถ (DXF/DWG ภาษาไทย) |

### 2. เครื่องมือ CLI และเว็บแอป (`tools/` และ `scripts/`)

- `tools/economic-pulse/`: ระบบ Economic Pulse & Supply Chain Shadow Tracker ดึงข้อมูลเปิดกรมทางหลวง (`data.go.th`, `opendata.doh.go.th`, `bhs.doh.go.th`, `highwayweigh.go.th` และฟีดจาก Longdo, iTIC, กทพ., ท่าเรือแหลมฉบัง, ด่านชายแดน) ทำ ETL ปรับสายทาง/หลัก กม. (LRS) ลง DuckDB และแสดงผลผ่าน FastAPI + Next.js Dashboard (รายละเอียดอยู่ใน [`tools/economic-pulse/README.md`](tools/economic-pulse/README.md))
- `tools/roadnet-client/roadnet_client.py`: ไคลเอนต์อ่านข้อมูลสภาพทาง (AADT, %HV, IRI, Rutting, MPD, ช่องจราจร, อุบัติเหตุ) แบบ read-only จาก Roadnet3 รองรับทุกรหัสแขวง (`--district <รหัส>`) และไม่เก็บรหัสผ่านในไฟล์
- `scripts/audit_skills.py`: ตรวจ syntax ของสกิล Python และส่งออกเป็นไฟล์ `.zip`
- `assets/fonts/thai_uni.shx`: ฟอนต์เวกเตอร์ภาษาไทยสำหรับงาน CAD
- `references/หลักเกณฑ์การคำนวณราคากลางงานทาง.pdf`: เอกสารหลักเกณฑ์การคำนวณราคากลางงานก่อสร้างทาง สะพาน และท่อเหลี่ยม

## การใช้งาน Python CLI

```bash
git clone https://github.com/pakornsr/thai-highway-toolkit.git
cd thai-highway-toolkit
python3 -m pip install -r requirements.txt

# 1. สืบราคาวัสดุก่อสร้างรายจังหวัดจาก API พาณิชย์ (TPSO / CmiPrice)
python3 .agents/skills/tpso-material-prices/scripts/prices.py \
  --province "ขอนแก่น" --cgd-cascade --query "เหล็ก" --out outputs/tpso

# 2. ตรวจไฟล์ประมาณการ .xlsm แบบอ่านอย่างเดียว
python3 .agents/skills/road-estimate-audit/scripts/audit_xlsm.py /path/to/project.xlsm

# 3. สร้างและพลอตไฟล์ DXF ตั้งต้น 3 แผ่น A3 พร้อมฟอนต์ thai_uni.shx
python3 .agents/skills/thai-highway-cad/scripts/dxf_scaffold.py \
  --route 2 --control 0100 --section-name "ต้นทาง - ปลายทาง" \
  --km-start 10+000 --km-end 12+500 --work-code 24100 \
  --out outputs/starter.dxf --plot-dpi 300

# 4. คำนวณระยะขนส่งวัสดุจากไฟล์พิกัดแหล่งวัสดุ (Valhalla)
python3 .agents/skills/material-haul-distance/scripts/haul.py \
  --sources .agents/skills/material-haul-distance/assets/sources.example.json \
  --lat 14.9799 --lon 102.0978 --out outputs/haul

# 5. รัน Economic Pulse & Supply Chain Shadow Tracker
cd tools/economic-pulse
python3 -m pip install -r backend/requirements.txt
python3 backend/run_scrapers.py --dry-run
python3 -m pytest backend/tests -v
# ดูวิธีเปิด Backend API (port 8000) และ Next.js Dashboard (port 3000) ใน tools/economic-pulse/README.md
cd ../..

# 6. ทดสอบสคริปต์แบบ offline
python3 scripts/audit_skills.py
python3 .agents/skills/tpso-material-prices/scripts/cgd_lookup.py --offline-test
python3 .agents/skills/doh-cross-section-baseline/scripts/build_cs_baseline.py --offline-test
python3 .agents/skills/thai-highway-cad/scripts/audit_and_prep_cad.py --offline-test
python3 .agents/skills/thai-highway-cad/scripts/dxf_scaffold.py --offline-test
python3 .agents/skills/thai-highway-cad/scripts/plot_dxf_crisp.py --offline-test
python3 tools/roadnet-client/roadnet_client.py --offline-check
```

## ใช้กับ AI Coding Agents (Antigravity / Codex / Claude Code)

เปิดโฟลเดอร์นี้เป็น workspace ระบบจะโหลด `AGENTS.md` และ `.agents/skills/` ให้ หรือรัน `python3 scripts/audit_skills.py --export-pack outputs/thai_highway_skills.zip` เพื่อส่งออกเป็นชุดพกพา

## หมายเหตุ

repo นี้ไม่มีรหัสผ่าน, API Key, ข้อมูลโครงการภายใน หรือชุดข้อมูลที่ผูกกับพื้นที่ใดพื้นที่หนึ่ง ผู้ใช้ใส่ไฟล์ Shapefile (`--shapefile-zip`), พิกัดแหล่งวัสดุ (`--sources`) หรือรหัสพื้นที่ (`--province`, `--district`) ของตัวเองได้
