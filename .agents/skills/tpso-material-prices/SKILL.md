---
name: tpso-material-prices
description: สืบราคาวัสดุก่อสร้างรายจังหวัดและส่วนกลางจาก API ของ TPSO ค้นชื่อหรือรหัสวัสดุ เลือกเดือนปี เปรียบเทียบจังหวัดหรือช่วงเวลา และจับคู่รายการประมาณการ ใช้เมื่อขอราคาพาณิชย์ ราคาวัสดุ TPSO หรือสืบราคาวัสดุก่อสร้างจากกระทรวงพาณิชย์
---

# สืบราคาวัสดุ TPSO

รันสคริปต์ให้ผู้ใช้โดยตรง ใช้ราคาวัสดุรายรายการ CmiPrice ไม่ใช้ดัชนี CMI หรือค่า K แทนราคา

## รับขอบเขต

- รับจังหวัด เดือน/ปี และรายการวัสดุจากคำขอหรือบริบทที่ชัดเจน หากไม่ระบุจังหวัดให้ถามก่อน
- ถ้าไม่ระบุเดือนปี ใช้เดือนล่าสุดจาก master และระบุเดือนที่ได้จริง ห้ามเรียกราคาปัจจุบันโดยไม่มีเดือนอ้างอิง
- รับปี พ.ศ. หรือ ค.ศ. ได้; API ใช้ พ.ศ. ส่วนกลางเป็นรหัส 10 โดยสคริปต์แปลงคำว่ากรุงเทพมหานครเป็นส่วนกลางและต้องแจ้งผู้ใช้

## ดึงและค้นข้อมูล (รองรับ retry 429, cache, multi-province cascade และจับคู่ไฟล์ Excel)

แทน ROOT ด้วยพาธสกิล และ OUT ด้วยโฟลเดอร์งาน:

```bash
# 1) ค้น TPSO จังหวัดเดียว (มี cache 24 ชม. และ retry เมื่อเจอ HTTP 429)
python3 ROOT/scripts/prices.py --province ขอนแก่น --query เหล็ก --out OUT
python3 ROOT/scripts/prices.py --province เชียงใหม่ --year 2569 --month 11 --query 'คอนกรีต 240' --out OUT

# 2) ค้นแบบ CGD waterfall (จังหวัดหลัก -> จังหวัดใกล้เคียง -> ส่วนกลาง 10)
python3 ROOT/scripts/prices.py --province ขอนแก่น --fallback-provinces มหาสารคาม,กาฬสินธุ์ --cgd-cascade --query ตะแกรงเหล็ก --out OUT

# 3) อ่านชีต แหล่ง_ราคาวัสดุ จากไฟล์ .xlsm แล้วเทียบ TPSO + quotes CSV + doh_office CSV
python3 ROOT/scripts/cgd_lookup.py --xlsm /path/to/project.xlsm --province ขอนแก่น --fallback-provinces มหาสารคาม --cgd-cascade \
  [--quotes-csv quotes.csv] [--cgd-csv doh_list.csv] --out OUT
```

อ่าน [ลำดับชั้นแหล่งราคาตามหลักเกณฑ์กรมบัญชีกลาง](references/cgd-source-hierarchy.md) สำหรับการแยกวัสดุท้องถิ่น (ข้อ 5.1) / โรงกลั่นยางแอสฟัลต์ (ข้อ 5.4) / เหล็ก-ปูน (ข้อ 5.2–5.3) และข้อควรระวัง `priceVAT=null` กับ `ex-quarry vs delivered`

- รองรับหลาย `--query` แบบ OR; คำคั่นช่องว่างภายใน query เป็น AND; `--code` จับตรงรหัสเท่านั้น หากใช้ทั้งสองแบบจะเป็น OR
- เก็บ `master.json`, `raw.json`, `results.json`, `results.csv` และ `table.md` ในโฟลเดอร์งานเป็นหลักฐาน; ใช้ `--refresh` เมื่อต้องการบังคับดึงสดไม่ใช้ cache (`~/.cache/tpso_cmiprice`)
- โหมดล่าสุดเริ่มเดือนสิ้นสุดใน master แล้วถอยหลังไม่เกิน 12 เดือนเฉพาะเมื่อจังหวัดนั้นคืนรายการว่าง
- ตรวจ exit status และ metadata/rows ใน results.json ก่อนสรุป ถ้าเชื่อมต่อไม่ได้ให้แจ้งตามจริง ห้ามเดาราคา

## จับคู่รายการและแสดงผล

- แสดงตาราง รหัส TPSO / ชื่อวัสดุตามต้นทาง / หน่วย / priceCur / priceVAT พร้อมจังหวัด เดือน/ปี และวันดึงข้อมูล
- คงค่า priceCur และ priceVAT ตาม API ไม่คำนวณเพิ่ม VAT ซ้ำ และอธิบายการตีความตาม [API และข้อจำกัด](references/api.md)
- ไม่ถือว่าราคาจังหวัดเป็นราคาเฉพาะโรงงาน ไม่บวกระยะขนส่งเข้าไปเอง ถ้าผู้ใช้ขอระยะขนส่งให้ใช้สกิล `material-haul-distance` แยกจากราคานี้
- อ้างอิง [TPSO](https://index.tpso.go.th/construction-material-prices) และแยกวันที่ดึงออกจากเดือนราคาและ createdAt
