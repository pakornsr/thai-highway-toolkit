# Thai Highway Engineering Workspace Instructions (`AGENTS.md`)

ชุดเครื่องมือและสกิลสำหรับงานวิศวกรรมทางหลวงในประเทศไทย (`.agents/skills/`) ออกแบบให้ใช้ได้กับทุกจังหวัดและทุกโมเดล AI

## กฎหลัก
1. **Read-Only โดยปริยาย:** เมื่อผู้ใช้ขอตรวจสอบไฟล์ `.xlsm` หรือ `.dxf`/`.dwg` ห้ามแก้ไขต้นฉบับโดยไม่ได้รับคำสั่ง และสำรองไฟล์ก่อนแก้ไขเสมอ
2. **ห้ามแก้ไข XML ใน `.xlsm` ด้วย `xml.etree.ElementTree`:** ใช้ `lxml.etree` เท่านั้น และตรวจด้วย `.agents/skills/road-estimate-audit/scripts/audit_xlsm.py`
3. **ห้ามเดาตัวเลข/พิกัด/ราคา:** ดึงราคาวัสดุจริงผ่าน `tpso-material-prices`, ระยะขนส่งผ่าน `material-haul-distance`, พิกัดผ่าน `road-gis-tools` และข้อมูลสภาพทางผ่าน `tools/roadnet-client/roadnet_client.py`
4. **แยกข้อเท็จจริงออกจากข้อสันนิษฐาน:** รูปตัดที่ไม่มีผลสำรวจภาคสนามให้ติดสถานะ `CONCEPT_SAT_ONLY` / `PROVISIONAL_SV` / `FIELD_REQUIRED` เสมอ
5. **ไม่เก็บรหัสผ่านในไฟล์:** ใช้ environment variables, Keychain หรือ `getpass` เท่านั้น

## การเลือกใช้ Skills (`.agents/skills/`)
- สืบราคาวัสดุก่อสร้าง TPSO / กรมบัญชีกลาง → `tpso-material-prices`
- ตรวจ/จัดทำไฟล์ประมาณการ `.xlsm` → `road-estimate-audit` และ `highway-plan-reviewer`
- จัดทำฐานรูปตัดตามขวาง (Cross Section) → `doh-cross-section-baseline`
- ตรวจ/สร้าง/พลอตแบบ CAD ภาษาไทย (`thai_uni.shx`) → `thai-highway-cad`
- สำรวจจุดซอฟจาก Street View + Roadnet3 → `survey-road-soft-spots`
- ค้นหาพิกัด/โค้งจาก Shapefile และปรับเทียบหลัก กม. → `road-gis-tools`
- คำนวณระยะขนส่งวัสดุผ่าน Valhalla → `material-haul-distance`
- งานแผนบำรุงปกติ RMMS2 → `rmms-planning-guide`
- แนวทางสำรวจและออกแบบทางลอดกลับรถ → `underpass-cad-guide`
