# แนวทางการออกแบบและดูแล AI Agent Skills แบบไม่ผูกติดโมเดล

เอกสารนี้สรุปหลักการออกแบบชุดสกิลวิศวกรรมทางหลวงให้ใช้งานข้ามโมเดลและเครื่องมือ (**Antigravity, Codex, Claude Code, OpenCode, Local LLM**) ได้โดยไม่ต้องเขียนใหม่

## หลักการ 6 ข้อ
1. **Single Source of Truth ใน Git Repo:** รวม `.agents/skills/`, `AGENTS.md`, และ `tools/` ไว้ใน repo เดียวและเชื่อมไปยังโฟลเดอร์เครื่องมือ AI ด้วย symlink โดยไม่เก็บรหัสผ่านหรือไฟล์ชั่วคราวลง Git
2. **Progressive Disclosure (`SKILL.md` ≤ 15 KB):** แยกคำสั่งหลักไว้ใน `SKILL.md`, เอกสารอ้างอิงไว้ใน `references/` และโค้ดทำงานจริงไว้ใน `scripts/`
3. **Deterministic Python CLI:** งานที่ต้องแม่นยำ (ตรวจ `.xlsm`, คำนวณ Cross Section Baseline, พลอต DXF, ดึง TPSO/Roadnet3) ห่อเป็นสคริปต์ Python ที่คืน JSON + exit code ชัดเจน
4. **Vendor-Neutral Instructions:** ไม่ผูกชื่อเครื่องมือเฉพาะค่าย และรับค่าที่ต่างกันตามพื้นที่ผ่าน CLI flags / environment variables (`--province`, `--district`, `--shapefile-zip`, `--sources`)
5. **แยกกฎถาวรออกจากนโยบายรายปีงบ:** ไม่ hardcode งบประมาณหรือชื่อผู้ลงนามลงในโค้ด
6. **Offline Smoke Tests:** มี `--offline-test` / `--offline-check` ให้รันตรวจภายในไม่กี่วินาทีทุกครั้งที่มีการอัปเดตโค้ดหรือเปลี่ยนโมเดล

## วิธีตรวจและ Export แพ็กพกพา
```zsh
python3 scripts/audit_skills.py
python3 scripts/audit_skills.py --export-pack outputs/thai_highway_skills.zip
```
