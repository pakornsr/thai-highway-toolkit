---
name: road-gis-tools
description: หาพิกัดและโค้งทางหลวงจาก Shapefile แนวศูนย์กลางทาง สอบทานหลักกิโลจริงกับ GIS และจัดทำ STA อ้างอิง กม. สำหรับสำรวจปริมาณและประมาณการงานทาง ใช้เมื่อให้ ทล. ช่วง กม. หมุดต้นปลาย หรือขอผูกตำแหน่งงานกับหลักกิโล
---

# GIS แนวทางหลวงและการผูกหลัก กม.–STA

ใช้ไฟล์ Shapefile แนวศูนย์กลางทางหลวงของผู้ใช้ (พิกัด WGS84 ที่มีคอลัมน์ `ROAD_CODE`, `KM_START`, `KM_END` ในรูปแบบ `.zip`) ผ่านพารามิเตอร์ `--shapefile-zip` หรือตัวแปรสภาพแวดล้อม `ROAD_GIS_ZIP`

## วิธีทำงาน

1. อ่านหมายเลขทางหลวงและ กม. แบบ `165+500` หากมีพิกัดหมุดให้รับเป็น `lat,lon` ด้วย และตรวจหมายเลขสายทางที่เครื่องมือรายงานก่อนสรุป
2. เรียก `scripts/road_gis.py` (ต้องมี Python + `numpy` + `scipy`):
   ```bash
   # ค้นพิกัดเบื้องต้น
   python3 scripts/road_gis.py --shapefile-zip /path/to/highways.zip --road 2 --km 165+750

   # คัดกรองโค้งเบื้องต้น
   python3 scripts/road_gis.py --shapefile-zip /path/to/highways.zip --road 2 --start 165+500 --end 166+500 --curves

   # ปรับเทียบด้วยหลัก กม. จริง 2 จุด
   python3 scripts/road_gis.py --shapefile-zip /path/to/highways.zip --road 2 --km 165+750 \
     --anchor 165+000,16.1000,102.8000 --anchor 166+000,16.1090,102.8010
   ```
3. ก่อนนำตำแหน่งไปประมาณราคา ให้สอบทานหลักกิโลจริงและจัดทำตาราง `STA–กม.` ตาม [references/station-reference.md](references/station-reference.md) เสมอ ห้ามรับรองขอบเขตโครงการจากการเฉลี่ย `KM_START/KM_END` ทั้งตอน หรือเชื่อเลข `km` ใน WFS โดยไม่ตรวจหลักจริง
4. ใช้ `scripts/calibrate_reference.py` สำหรับปรับเทียบแบบ piecewise เมื่อมีหลักอ้างอิงมากกว่า 2 จุด (ห้าม extrapolate ออกนอกหลักคร่อม)
5. รายงานสถานะความเชื่อมั่นชัดเจน: **`UNVERIFIED`** / **`PROVISIONAL_SV`** / **`CALIBRATED_CHECKED`**
