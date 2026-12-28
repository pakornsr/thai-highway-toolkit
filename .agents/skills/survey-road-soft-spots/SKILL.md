---
name: survey-road-soft-spots
description: สำรวจจุดแก้ซอฟและคัดกรองความเสียหายผิวทางแบบประหยัด token โดยคัดกรองล่วงหน้าด้วยข้อมูล IRI/Rutting/MPD จาก Roadnet3 แล้วสำรวจ Google Street View พร้อมหลักกิโลอ้างอิงและ STA–กม. ใช้โดยเฉพาะงานซ่อมบำรุง/Pavement In-Place Recycling
---

# สำรวจจุดแก้ซอฟ (Roadnet3 Pre-screen + Street View)

## ขั้นที่ 0: เตรียมชุดสำรวจ + คัดกรองจุดวิกฤตล่วงหน้าจาก Roadnet3
ใช้ `scripts/plan_survey.py` สร้างชุดไฟล์สำรวจ (`survey_plan.json`, `transects.geojson`, `coverage_template.csv`, `soft_spots_template.csv`, `cs_baseline_input_template.json`) ในคำสั่งเดียว:
```zsh
S=".agents/skills/survey-road-soft-spots/scripts/plan_survey.py"
python3 "$S" --route <route> --control <control> --km-start <km1> --km-end <km2> \
  --with-roadnet --wfs-pad 1500 \
  --anchor <phys_km1>,<lat1>,<lon1> --anchor <phys_km2>,<lat2>,<lon2> \
  --out <survey_out_dir>
```
*(หรือดึงเฉพาะ hotspot ด้วย `tools/roadnet-client/roadnet_client.py hotspots <route> <control> --km-start <km1-1.5> --km-end <km2+1.5>` และ replay ออฟไลน์ด้วย `--from-roadnet-json survey_plan.json`)*
- **ข้อควรระวังเรื่องเลข กม.:** ห้ามเชื่อเลข `km` ใน Roadnet3 WFS หรือ Shapefile เดิมโดยไม่เทียบหลัก `กม.` จริงในพื้นที่ ควรเผื่อ `--wfs-pad 1500` เสมอ และใช้พิกัด GPS จริง (`lat,lon`) ของจุดวิกฤตฉายลงแนวศูนย์กลางเพื่อหามุมกล้องที่ถูกต้อง
- เน้นตรวจละเอียดเป็นพิเศษที่จุด **`Rutting > 15–20 มม.`**, **`IRI > 3.5`**, และจุดอุบัติเหตุ **`v_acccase`** พร้อมคัดกรองต่อเนื่องทุก ~50 ม. เพื่อกันจุดที่ไม่มีข้อมูลในระบบ

## ขั้นที่ 1: รับขอบเขตและหลักกิโล/STA
- รับหมายเลขทาง ช่วง กม./พิกัด และด้าน/ช่องจราจร ใช้ `road-gis-tools` เมื่อมี Shapefile แนวทางหลวง
- เปิด [references/single-marker-sta.md](references/single-marker-sta.md) สำหรับกติกาหลักกิโลอ้างอิงโหมดหลักเดียว (`PROVISIONAL_SINGLE_MARKER`) และสองหลัก (`CALIBRATED_CHECKED`) รวมถึงรูปแบบตาราง `STA–กม.`

## ขั้นที่ 2: สำรวจ Street View แบบประหยัด token
1. **พารามิเตอร์ URL ที่ได้ผลดี:** ใช้ `heading=<bearing>, pitch=-15, fov=80` สำหรับส่องผิวทาง/ร่องล้อ และ `pitch=-12, fov=80` สำหรับดูรูปตัด เปิด **ทั้ง `sv_url_fwd` และ `sv_url_rev`** เสมอ
2. **ระวังข้อจำกัด Street View:** ตรวจชนิดผิวและเดือนปีภาพทุกครั้ง (กันการ snap ไปถนนดินข้างเคียงหรือภาพเก่า) หากหาเสา กม. ไม่พบในกรอบ ±40–60 ม. ให้รายงานว่า `not found / UNVERIFIED` ห้ามเดา
3. ทำบัญชี coverage (`station_start/end, observed_date, image_date, direction, status=observed/sampled/obscured/unavailable, image_url`) คัดกรองทุก ~50 ม. และซูมเหลือทุก 5–10 ม. เมื่อพบจุดน่าสงสัย
4. ใช้รหัสย่อ **`N`**=ไม่เห็นอาการสงสัย, **`S`**=สงสัย, **`H`**=หลักฐานชัดควรตรวจชั้นล่าง, **`U`**=ประเมินไม่ได้ (เงา/รถบัง/เบลอ)

## ขั้นที่ 3: คัดกรองอาการโดยไม่วินิจฉัยเกินภาพ
เปิด [references/criteria.md](references/criteria.md) ประกอบการตัดสิน:
- **`H`:** แตกร้าวชิ้นหลวมร่วมกับแอ่งทรุด/ร่องล้อเสียรูป หรือคราบวัสดุละเอียดดันขึ้น
- **`S`:** แตกหนังจระเข้ แอ่งทรุด ร่องล้อ รอยปะเสีย หรือความชื้นที่ยังแยกสาเหตุไม่ได้
- **`N`:** อ่านภาพชัดและไม่พบอาการชั้นล่าง
- **`U`:** มองไม่ชัด (`U ≠ 0`) — ภาพนิ่งไม่ยืนยันการยวบ/ความลึก/กำลังรับน้ำหนัก

## ขั้นที่ 4: ประมาณปริมาณ
- หนึ่งแถวต่อขอบเขตเสียหายจริง ตัดส่วนทับซ้อนก่อนรวม แยกยอด **`H`** และ **`S`** ออกจากกัน
- ไม่อนุมานความลึกจาก Street View ถ้าผู้ใช้ให้ความลึกให้คำนวณ `V = A × d` พร้อมระบุสมมติฐาน
- ใช้ `scripts/summarize.py` เมื่อต้องรวมหลายจุดจาก CSV
