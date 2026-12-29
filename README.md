# Thai Highway Engineering Toolkit

ชุดเครื่องมือ Python CLI, ฟอนต์ CAD ภาษาไทย (`thai_uni.shx`) และ **10 AI Agent Skills** สำหรับงานวิศวกรรมทางหลวงในประเทศไทย — ออกแบบให้ใช้งานได้กับทุกจังหวัดและทุกพื้นที่ (ไม่ผูกติดฐานข้อมูลเฉพาะพื้นที่หรือรหัสผ่านใดๆ)

## สิ่งที่รวมอยู่ในชุดนี้

### 1. ชุด AI Agent Skills (`.agents/skills/` — 10 Skills)

| Skill | หน้าที่หลัก |
|---|---|
| `tpso-material-prices` | สืบราคาวัสดุก่อสร้างรายจังหวัดและส่วนกลางจาก API กระทรวงพาณิชย์ (CmiPrice / TPSO) + จับคู่รายการ `.xlsm` ตามลำดับชั้นกรมบัญชีกลาง |
| `road-estimate-audit` | ตรวจความสมบูรณ์ไฟล์ประมาณการ `.xlsm` แบบ read-only (`audit_xlsm.py`: XML/VBA, สูตร error, `calcChain`, `wrapText`, หน้าพิมพ์) |
| `doh-cross-section-baseline` | สร้างและตรวจไขว้ฐานรูปตัดตามขวางมาตรฐาน (`build_cs_baseline.py`) จาก Roadnet3 + ภาพดาวเทียม + มาตรฐานเรขาคณิตทางหลวง |
| `thai-highway-cad` | ตรวจสุขภาพ DXF/DWG (`audit_and_prep_cad.py`), สร้างไฟล์ A3 ตั้งต้น 3 แผ่น (`dxf_scaffold.py`) และพลอตขาว-ดำคมชัด 300/450 DPI (`plot_dxf_crisp.py`) รองรับ `thai_uni.shx` |
| `survey-road-soft-spots` | เตรียมชุดสำรวจ Street View & Satellite (`plan_survey.py`), คัดกรองจุดวิกฤต IRI/Rutting และรวมปริมาณงานแก้ซอฟ (`summarize.py`) |
| `road-gis-tools` | ค้นหาพิกัด กม.–Lat/Long, คัดกรองโค้ง (`road_gis.py`) และปรับเทียบหลัก กม. แบบ piecewise (`calibrate_reference.py`) จาก Shapefile ทางหลวงของคุณเอง |
| `material-haul-distance` | คำนวณระยะทางขนส่งวัสดุจากพิกัดแหล่งวัสดุของคุณผ่านโครงข่ายถนน Valhalla (`haul.py`) พร้อมเส้นทาง GeoJSON และลิงก์ Google Maps |
| `highway-plan-reviewer` | แนวทางตรวจความสอดคล้อง แบบ–ปริมาณ–ต้นทุน–รายงาน และขั้นตอนตรวจราคาน้ำมัน ปตท. |
| `rmms-planning-guide` | แนวทางจัดทำ ตรวจสอบ และติดตามแผนงานบำรุงปกติในระบบ RMMS2 |
| `underpass-cad-guide` | ขั้นตอนสำรวจ GIS/Street View และจัดทำแบบแนวคิดทางลอดกลับรถ (DXF/DWG ภาษาไทย) |

### 2. เครื่องมือ CLI และเว็บแอป (`tools/` และ `scripts/`)
- **`tools/economic-pulse/`**: **Economic Pulse & Supply Chain Shadow Tracker** — ระบบดึงข้อมูลเปิดกรมทางหลวง (`data.go.th`, `opendata.doh.go.th`, `bhs.doh.go.th`, `highwayweigh.go.th`, ฟีดสด Longdo/iTIC/กทพ./ท่าเรือแหลมฉบัง/ด่านชายแดน) + ETL ปรับมาตรฐานสายทาง/หลัก กม. (LRS) ลง DuckDB + FastAPI + Next.js Dashboard วิเคราะห์ปริมาณรถบรรทุกหนักและความผิดปกติของโครงข่ายทางหลวงทั่วประเทศ (ดูรายละเอียดใน [`tools/economic-pulse/README.md`](tools/economic-pulse/README.md))
- **`tools/roadnet-client/roadnet_client.py`**: ไคลเอนต์อ่านข้อมูลสภาพทาง (AADT, %HV, IRI, Rutting, MPD, ช่องจราจร, อุบัติเหตุ) แบบ read-only จาก Roadnet3 รองรับทุกรหัสแขวง (`--district <รหัส>`) ไม่เก็บรหัสผ่านในไฟล์
- **`scripts/audit_skills.py`**: ตรวจสุขภาพสกิล Python syntax และ export แพ็กสกิลแบบพกพา (`.zip`)
- **`assets/fonts/thai_uni.shx`**: ฟอนต์เวกเตอร์ภาษาไทยมาตรฐานงาน CAD
- **`references/หลักเกณฑ์การคำนวณราคากลางงานทาง.pdf`**: เอกสารหลักเกณฑ์การคำนวณราคากลางงานก่อสร้างทาง สะพาน และท่อเหลี่ยม

---

## เริ่มใช้งาน Python CLI

```bash
git clone https://github.com/pakornsr/thai-highway-toolkit.git
cd thai-highway-toolkit
python3 -m pip install -r requirements.txt

# 1. สืบราคาวัสดุก่อสร้างรายจังหวัดจาก API พาณิชย์ (TPSO / CmiPrice)
python3 .agents/skills/tpso-material-prices/scripts/prices.py \
  --province "ขอนแก่น" --cgd-cascade --query "เหล็ก" --out outputs/tpso

# 2. ตรวจความสมบูรณ์ไฟล์ประมาณการ .xlsm แบบอ่านอย่างเดียว
python3 .agents/skills/road-estimate-audit/scripts/audit_xlsm.py /path/to/project.xlsm

# 3. สร้างและพลอตไฟล์ DXF ตั้งต้น 3 แผ่น A3 พร้อมฟอนต์ thai_uni.shx
python3 .agents/skills/thai-highway-cad/scripts/dxf_scaffold.py \
  --route 2 --control 0100 --section-name "ต้นทาง - ปลายทาง" \
  --km-start 10+000 --km-end 12+500 --work-code 24100 \
  --out outputs/starter.dxf --plot-dpi 300

# 4. คำนวณระยะขนส่งวัสดุจากไฟล์พิกัดแหล่งวัสดุของคุณ (Valhalla)
python3 .agents/skills/material-haul-distance/scripts/haul.py \
  --sources .agents/skills/material-haul-distance/assets/sources.example.json \
  --lat 14.9799 --lon 102.0978 --out outputs/haul

# 5. รัน Economic Pulse & Supply Chain Shadow Tracker (DOH Data Pipeline + Dashboard)
cd tools/economic-pulse
python3 -m pip install -r backend/requirements.txt
python3 backend/run_scrapers.py --dry-run
python3 -m pytest backend/tests -v
# เปิด Backend API (port 8000) และ Next.js Dashboard (port 3000) ดูรายละเอียดใน tools/economic-pulse/README.md
cd ../..

# 6. ทดสอบสคริปต์ทั้งหมดแบบ Offline
python3 scripts/audit_skills.py
python3 .agents/skills/tpso-material-prices/scripts/cgd_lookup.py --offline-test
python3 .agents/skills/doh-cross-section-baseline/scripts/build_cs_baseline.py --offline-test
python3 .agents/skills/thai-highway-cad/scripts/audit_and_prep_cad.py --offline-test
python3 .agents/skills/thai-highway-cad/scripts/dxf_scaffold.py --offline-test
python3 .agents/skills/thai-highway-cad/scripts/plot_dxf_crisp.py --offline-test
python3 tools/roadnet-client/roadnet_client.py --offline-check
```

## ใช้ร่วมกับ AI Coding Agents (Antigravity / Codex / Claude Code)
เปิดโฟลเดอร์นี้เป็น workspace ระบบจะตรวจจับ `AGENTS.md` และ `.agents/skills/` โดยอัตโนมัติ หรือรัน `python3 scripts/audit_skills.py --export-pack outputs/thai_highway_skills.zip` เพื่อส่งออกเป็นชุดพกพา

## หมายเหตุ
- ไม่มีรหัสผ่าน, API Key, ข้อมูลโครงการภายใน หรือชุดข้อมูลเจาะจงพื้นที่ใดๆ ใน Repository นี้
- ผู้ใช้งานสามารถเสียบไฟล์ Shapefile (`--shapefile-zip`), พิกัดแหล่งวัสดุ (`--sources`), หรือรหัสพื้นที่ (`--province`, `--district`) ของตนเองได้ทันที
