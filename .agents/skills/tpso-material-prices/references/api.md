# TPSO Construction Material Prices API

Public endpoint from the Trade Policy and Strategy Office (สำนักงานนโยบายและยุทธศาสตร์การค้า — TPSO), Ministry of Commerce:

- Base: `https://index-api.tpso.go.th`
- `GET /OpenApi/CmiPrice/Month/MasterData`
- `POST /OpenApi/CmiPrice/Month` with JSON `{"year":2569,"month":9,"type":10}`
- Docs: https://index.tpso.go.th/document/csi/get-month
- Docs: https://index.tpso.go.th/document/csi/post-month
- Public prices: https://index.tpso.go.th/construction-material-prices

## ข้อควรทราบทางเทคนิค
- Master จริงส่งฟิลด์ `types` (รหัสจังหวัด เช่น ส่วนกลาง = `10`) และ `dataAvailablePeriods` (`startYear/startPeriod/endYear/endPeriod`) — ต้อง resolve รหัสจังหวัดจาก `MasterData` ทุกครั้ง ห้ามเดารหัส
- `POST` คืน array ของ object: `id, type, typeName, commodityCode, commodityNameTH, unitName, curMonth, curYear, priceCur, priceVAT, createdAt`
- `priceCur` คือราคาก่อน VAT และ `priceVAT` คือราคารวม VAT (บางรายการ `priceVAT` เป็น `null` หรือเท่ากับ `priceCur`) จึงควรตรวจ `vat_status` เสมอและหลีกเลี่ยงการบวก 7% ซ้ำ
- ราคาประกาศรายจังหวัดไม่ใช่ใบเสนอราคาส่งถึงไซต์งาน ต้องตรวจเงื่อนไขค่าขนส่งและประกาศแก้ไขของกรมบัญชีกลาง/กระทรวงพาณิชย์ประกอบด้วยเสมอ
- ห้ามใช้ `createdAt` เป็นเดือนราคา ให้ใช้ `curYear/curMonth`
