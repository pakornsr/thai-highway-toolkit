---
name: road-estimate-audit
description: ถอดปริมาณ ตรวจสอบ และแก้ไขไฟล์ประมาณการงานทางหลวง Excel (.xlsm) พร้อมตรวจสูตร ค่าขนส่ง ราคาน้ำมัน หน้าพิมพ์ และความสมบูรณ์ XML/calcChain แบบ read-only
---

# ตรวจสอบและจัดทำไฟล์ประมาณการงานทางหลวง (`.xlsm`)

## 1. ตรวจสอบความสอดคล้องข้อมูลโครงการ
- แยกขอบเขตงานบำรุงทาง (เช่น `22200`, `22300`, `22350`, `24100`) และงานอำนวยความปลอดภัย (เช่น `31800`, `33110`, `33500`, `33700`, `33800`)
- ตรวจข้อความโครงการ หมายเลขทางหลวง ตอนควบคุม ช่วง กม. ด้านทาง (`LT+RT`) ความยาว และรหัสงานให้ตรงกันระหว่างแบบก่อสร้างและทุกชีทในไฟล์ Excel

## 2. ข้อมูลต้นทางทางวิศวกรรม
- **พิกัด/กม./STA:** ใช้ `road-gis-tools` (`road_gis.py`, `calibrate_reference.py`)
- **สภาพทาง & จราจรจาก Roadnet3:** ใช้ `tools/roadnet-client/roadnet_client.py` ดึง `AADT`, `%HV`, `IRI > 3.5`, `Rutting > 15 มม.`, `MPD`, และจุดอุบัติเหตุ
- **ราคาและระยะขนส่งวัสดุ:** ใช้ `tpso-material-prices` + `material-haul-distance` และ `references/หลักเกณฑ์การคำนวณราคากลางงานทาง.pdf` ตรวจชนิด เกรด หน่วย VAT และสูตร lookup
- **ราคาน้ำมัน:** อัปเดตจาก OR/ปตท. ตามจังหวัดพื้นที่ฐานต้นทุน เก็บวันที่เป็น serial ค.ศ. แสดง พ.ศ. และเช็คข้อความช่วงราคาน้ำมันให้ตรงกันข้ามชีท

## 3. กฎเหล็กการแก้ไฟล์ `.xlsm` (ป้องกัน Excel Corrupt / Recovery)
1. **ห้ามแก้ไข XML ใน `.xlsm` ด้วย `xml.etree.ElementTree`** — จะเปลี่ยน `xmlns:x15/xr6/xr10` เป็น `nsN:` และทำ `mc:Ignorable` หลุดจน Excel เปิดไม่ได้
2. **ใช้ `lxml.etree` เท่านั้น** เมื่อต้องแก้ XML โดยตรง และตรวจทุกครั้งว่า `orig_nsmap == new_nsmap`, prefix ใน `mc:Ignorable` ครบ, ไม่มี `ns\d+:`, ZIP CRC ผ่าน, และ `xl/vbaProject.bin` เหมือนต้นฉบับ
3. **อัปเดต `xl/calcChain.xml` ทุกครั้ง** เมื่อลบ `<f>` หรือย้ายแถวรายการคำนวณ
4. **สำรองต้นฉบับก่อนแก้ไขทุกครั้ง** และตรวจ `Print_Area`, `rowBreaks`, แถวซ่อน, wrapText และสูตรเชื่อมข้ามชีท

## 4. สคริปต์ตรวจอัตโนมัติ (Read-Only)
รัน `scripts/audit_xlsm.py` (อ่านอย่างเดียว ไม่แก้ไฟล์):
```zsh
python3 ".agents/skills/road-estimate-audit/scripts/audit_xlsm.py" \
  "/path/to/project.xlsm" \
  --expected-budget 15000000 \
  --expected-oil-band "40.00 - 40.99" \
  --signer "ชื่อผู้ลงนาม"
```
ตรวจว่าได้ `[PASS]` (`stale_calc=0`, `xml_issues={}`, `nl_no_wrap=0`, `forbidden=0`, `vba=True`) ก่อนส่งมอบ
