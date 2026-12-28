---
name: doh-cross-section-baseline
description: จัดทำฐานข้อมูลรูปตัดตามขวาง (Cross Section Baseline) เมื่อไม่มีแบบก่อสร้างเดิม โดยผสานจำนวนเลน/ความกว้างจาก Roadnet3, มาตรฐานเรขาคณิตกรมทางหลวง และหลักการวัดภาพดาวเทียม+Street View ก่อนส่งขึ้นแบบ CAD
---

# จัดทำฐานรูปตัดตามขวาง (Roadnet3 + มาตรฐาน ทล. + ภาพดาวเทียม)

ใช้เมื่อต้องเขียนแบบ `Cross Section` แต่ **ไม่มีแบบเดิม (As-built / Typical) มาก่อน** เพื่อให้ได้มิติเบื้องต้นที่ตรวจสอบย้อนกลับได้ และแยกข้อเท็จจริงออกจากข้อสันนิษฐานอย่างซื่อสัตย์

## ขั้นตอนทำงาน 5 ขั้น
1. **ดึงข้อมูลจาก Roadnet3** (ใช้ `tools/roadnet-client/roadnet_client.py`):
   ```zsh
   python3 tools/roadnet-client/roadnet_client.py --district <dcode> lanes <route> <control> --km-start <km1> --km-end <km2> --json
   python3 tools/roadnet-client/roadnet_client.py --district <dcode> section <route> <control> --json
   ```
   - ตรวจธงเตือนอัตโนมัติ: `lane_count != lane_count_geoserver`, `pave_width` ขาด/`<2.75`/`>4.0`, `shoulder_missing`
2. **เทียบชั้นทางและมาตรฐานกรมทางหลวง:** เปิด [references/doh-standards-matrix.md](references/doh-standards-matrix.md) เพื่อจับคู่ `AADT` → ชั้นทาง (`พิเศษ/1/2/3/4/5`) และดึงช่วงมาตรฐานช่องจราจร ไหล่ทาง เกาะกลาง และความลาดขวาง (`2.0%` ผิว, `3.0–4.0%` ไหล่)
3. **วัดจากภาพดาวเทียมและยืนยันด้วย Street View:** ทำตาม [references/satellite-measurement-sop.md](references/satellite-measurement-sop.md) (ใช้ `survey-road-soft-spots/scripts/plan_survey.py` สร้าง `transects.geojson` ตั้งฉาก `90°` + URL `21z` และ `sv_url_fwd`/`sv_url_rev`; เก็บอย่างน้อย **3–5 ภาคตัดสะอาด**, เช็ควันที่ภาพ, คัดช่วงขยายไหล่ทาง/ทางเชื่อม/สิ่งกีดขวางออกใส่ `flare_or_obstruction`)
4. **ตรวจไขว้และสร้าง Baseline JSON ด้วยสคริปต์:**
   ```zsh
   python3 ".agents/skills/doh-cross-section-baseline/scripts/build_cs_baseline.py" input.json --out baseline_out.json
   ```
   - ตรวจความต่างระหว่าง Roadnet3 vs ภาพดาวเทียม (`ROADNET_VS_SATELLITE_LANE_WIDTH_DIFF` เมื่อ `|implied - roadnet| > 0.35 ม.`) vs มาตรฐาน ทล. vs `EXISTING R.O.W.`
   - ติดสถานะอัตโนมัติ: `CONCEPT_SAT_ONLY` / `PROVISIONAL_SV` / `FIELD_REQUIRED`
5. **ส่งต่อเขียนแบบ:** ใช้ `baseline_out.json` ป้อนเข้า `thai-highway-cad/scripts/dxf_scaffold.py` โดย **ต้องระบุหมายเหตุสถานะบนแผ่นแบบทุกครั้ง** และไม่ใส่ความหนาชั้นทาง/ความลาด `%` เป็นค่าสำรวจจริงถ้ายังไม่มีผลสำรวจภาคสนาม

## กฎเหล็กที่ห้ามละเมิด
- **ห้ามเชื่อ `pave_width` / `shoulder_width` จาก Roadnet3 โดยไม่ตรวจภาพจริง**
- **ห้ามปัดค่าที่วัดได้เข้ามาตรฐาน `3.50 / 2.50 ม.` เงียบ ๆ** — แสดงทั้งค่าที่วัดได้และค่ามาตรฐานที่ใกล้เคียง
- **ห้ามอนุมาน `EXISTING R.O.W.` จากแนวรั้ว/ภาพดาวเทียม** — ใช้ทะเบียนเขตทาง/แบบ ร.ว. หรือ Roadnet3 เสมอ
- **ห้ามเก็บความหนาโครงสร้างชั้นทางจากภาพถ่าย** — แสดงเป็น `ต้องสำรวจ/อ้างอิงโครงการ` เสมอ
