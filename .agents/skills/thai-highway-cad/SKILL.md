---
name: thai-highway-cad
description: ตรวจคุณภาพ สร้างไฟล์ DXF ตั้งต้น A3 และพลอตภาพความละเอียดสูง (300/450 DPI) สำหรับแบบงานทางหลวงภาษาไทย (DXF/DWG) พร้อมรองรับฟอนต์ thai_uni.shx และ CADCraft
---

# มาตรฐานแบบงานทางหลวง (DXF/DWG) & ฟอนต์ `thai_uni.shx`

## คำสั่งหลัก (รันได้ทันที ไม่แก้ไฟล์ต้นฉบับ)
```zsh
CAD=".agents/skills/thai-highway-cad/scripts"

# 1) ตรวจสุขภาพ DXF/DWG (เวอร์ชัน, SHX, MTEXT ว่าง, entity หลุดขอบ, ข้อความตกค้าง) + สร้าง launcher CADCraft
python3 "$CAD/audit_and_prep_cad.py" "/path/to/drawing.dxf" --make-launcher /path/to/out_dir

# 2) สร้างไฟล์ DXF ตั้งต้น 3 แผ่น A3 (แผนที่สังเขป + TYPICAL ก่อน/หลัง + ตารางประวัติ + บล็อกผู้ลงนาม)
python3 "$CAD/dxf_scaffold.py" --route 2 --control 0100 --section-name "ต้นทาง - ปลายทาง" \
  --km-start 10+000 --km-end 12+500 --work-code 24100 \
  --agency "แขวงทางหลวง..." --office "สำนักงานทางหลวงที่ ..." \
  --baseline-json baseline_out.json --out /path/to/starter.dxf --plot-dpi 300

# 3) พลอตภาพขาว-ดำคมชัด 300/450 DPI (2x supersampled, Thai SHX vector + Simplex English)
python3 "$CAD/plot_dxf_crisp.py" "/path/to/drawing.dxf" --out-dir /path/to/plots --dpi 450
```

## หลักเกณฑ์สำคัญ (อ่านเพิ่มใน [references/highway-cad-standards.md](references/highway-cad-standards.md))
1. **เวอร์ชันและฟอนต์:** บันทึกเป็น **DXF AC1015 (R2000)**, `STYLE = THAI_UNI` ชี้ไป `thai_uni.shx`, เข้ารหัสอักขระไทยเป็น `\U+0E..` และวางไฟล์ `assets/fonts/thai_uni.shx` ไว้โฟลเดอร์เดียวกับ `.dxf` เสมอ
2. **การเปิดใน CADCraft:** ควรเปิดผ่านสคริปต์ launcher ที่ตั้ง `CADCRAFT_FONTALT=Sarabun` เพื่อให้ฟอนต์ไทยแสดงผลได้ครบเมื่อตัวโปรแกรมไม่รองรับ SHX โดยตรง
3. **ความสมบูรณ์แบบก่อนส่ง:** ตรวจ `empty_mtext_count = 0`, `outlier_entity_count = 0` และส่องภาพพลอต 300–450 DPI ทุกแผ่นก่อนแปลงเป็น PDF/DWG
