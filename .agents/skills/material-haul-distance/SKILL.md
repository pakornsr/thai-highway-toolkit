---
name: material-haul-distance
description: คำนวณระยะทางขนส่งวัสดุก่อสร้างจากพิกัดแหล่งวัสดุของผู้ใช้มายังไซต์งานใด ๆ ด้วยโครงข่ายถนน Valhalla แสดงตารางแยกประเภทวัสดุ เส้นทาง GeoJSON และลิงก์เปิด Google Maps
---

# คำนวณระยะทางขนส่งวัสดุ (Valhalla Road Routing)

รันสคริปต์ใน workspace โดยตรง ใช้โครงข่ายถนน OpenStreetMap ผ่าน Valhalla (ไม่ต้องใช้ API key)

## เตรียมฐานแหล่งวัสดุและรัน

1. เตรียมไฟล์ JSON พิกัดแหล่งวัสดุในจังหวัด/พื้นที่ของคุณตามโครงสร้างใน `assets/sources.example.json` (ประกอบด้วย `id`, `code`, `type`, `name`, `province`, `lat`, `lon`) แล้วส่งผ่าน `--sources` (หรือบันทึกไว้ที่ `assets/sources.json`)
2. รับ `latitude, longitude` ของไซต์งาน (หากมีเฉพาะหมายเลขทางหลวงและ กม. ให้ใช้สกิล `road-gis-tools` หาพิกัดก่อน)
3. รันสคริปต์:
   ```bash
   python3 .agents/skills/material-haul-distance/scripts/haul.py \
     --sources /path/to/sources.json \
     --lat 14.9799 --lon 102.0978 \
     --out outputs/haul-result
   ```
   - ผลลัพธ์ประกอบด้วย `table.md` (ตาราง Markdown แยกกลุ่มวัสดุพร้อมลิงก์ Google Maps), `results.json` (ระยะดิบและแคช 7 วัน) และ `routes.geojson` (แนวเส้นทางจริงจาก Valhalla)
   - ใช้ `--refresh` เมื่อต้องการคำนวณใหม่ไม่ใช้แคช และ `--limit N` เฉพาะตอนทดสอบ

## ข้อจำกัดที่ต้องแจ้งผู้ใช้
- ลิงก์ Google Maps ที่สร้างขึ้นเพื่อเปิดดูนำทางอาจเลือกแนวเส้นทางต่างจากระยะ Valhalla (`shortest=true`) ให้ยึด `routes.geojson` เป็นหลักฐานแนวเส้นทางที่คำนวณจริง
- ระยะทางเป็นระยะขาเดียว (แหล่งวัสดุ → ไซต์) และโหมด `auto` ไม่ได้ยืนยันข้อจำกัดรถบรรทุกหนักหรือทางเข้าเอกชน
- หากแหล่งใดคำนวณไม่สำเร็จ ให้รายงานตามจริง ห้ามแทนด้วยระยะเส้นตรง
