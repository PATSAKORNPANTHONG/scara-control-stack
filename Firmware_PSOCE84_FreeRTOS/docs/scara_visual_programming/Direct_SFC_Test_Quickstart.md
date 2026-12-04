# Direct SFC commissioning test — Studio 0.1.73 candidate

ชุดสำหรับผู้ใช้ทดสอบ Direct PSoC ตามคำขอส่งมอบก่อนเที่ยง 25 ต.ค. 2026
ยังไม่มีผลทดสอบกับอุปกรณ์จริงของชุดนี้ จึงไม่ใช่การรับรอง production
โปรแกรมไม่เชื่อมต่อ, Enable, Run หรือคืนค่า DO ON เองเมื่อเปิดหรือ reconnect

## ไฟล์ที่ใช้คู่กัน

- Studio 0.1.73 ช่องทาง **Direct SFC commissioning test** (ตรวจผล build ใน implementation handoff)
- Firmware map8: `build/firmware_candidates/sfc_di_identity_map8_20261023.hex`
  SHA256 `19127F5011F78610DF4E47FC8DEBF61E6436C2B527D85E3B03F2793F05BA4B68`
- ถ้ายังใช้ map7 จะดูค่าเดิมได้ แต่เริ่ม SFC ที่ใช้ DI จริงไม่ได้ ต้องอัปเดตเป็น map8 ก่อน
- ชุดนี้เปิดการทดสอบ SFC จริงเฉพาะ Direct PSoC; CODESYS SFC/PLC-owned ยังไม่เปิด

## เริ่มจากเงื่อนไข DI ก่อนการเคลื่อนที่

1. เปิด Studio เลือก **Direct PSoC** แล้ว Connect ไปยัง IP ของ PSoC ที่ใช้งานจริง
   ตรวจ Messages ว่ารับครบ125 registers และ `map version=8`
2. ตรวจ DI บนหน้าจอให้ตรงกับปุ่ม/เซนเซอร์จริงและสถานะ STOP ของเครื่อง
   จากนั้น Enable ผ่านขั้นตอนปกติของ Studio; ห้ามอาศัยสถานะจาก session ก่อน
3. หน้าเริ่มต้นหรือ **File → New** ให้เลือก **SFC** กราฟจะอยู่ในหน้า Program เดิม
   โปรเจกต์ใหม่มี Initial Step หนึ่งตัว; กด **Load example** เพื่อใช้ตัวอย่าง
   DI1 Next → DI2 Sensor ON → Complete
   ไม่มี Move หรือ DO ให้แก้หมายเลข DI ให้ตรงกับการต่อจริงก่อนเริ่ม
4. สำหรับปุ่ม Next ใช้ Rising edge พร้อม stability และ timeout ที่เหมาะกับสัญญาณ
   ต้องปล่อย LOW แล้วกด HIGH ใหม่หลัง Step พร้อมเปลี่ยน; การกดค้างต้องไม่ข้าม Step
5. สำหรับเซนเซอร์เลือก Level ON/OFF หรือ edge ให้ตรงกับงาน และกำหนด timeout
   ปุ่ม DI จำลองใน Designer ใช้เฉพาะ **Run simulation** ไม่ป้อนค่าให้ Run จริง
6. กด **Run on connected controller** และยืนยันการควบคุมแต่เพียงผู้เดียว
   ดู active Step, สถานะเงื่อนไข, อายุ DI และเวลาคงเหลือจากข้อมูลจริง

## ดูและแก้ไขกราฟ

- Step เป็นกรอบสี่เหลี่ยม; Initial Step มีกรอบสองชั้น
- Transition เป็นขีดบนเส้นเชื่อมพร้อมเงื่อนไข; กล่อง Action อยู่ข้าง Step
- ใช้ปุ่ม Zoom หรือ Ctrl+ล้อเมาส์; กด **Fit** เพื่อเห็นกราฟทั้งหมด
- ลากพื้นที่ว่างหรือใช้แถบเลื่อนเพื่อดูส่วนอื่นของกราฟ
- คลิก Step/Transition เพื่อเปิด Properties; ปิดแผงนี้เพื่อคืนพื้นที่ให้กราฟ
- รายละเอียด simulation I/O และ runtime diagnostics เปิดดูได้จากปุ่มรายละเอียด
- กราฟแยกทางยังเป็นการเลือกทางตามเงื่อนไข โดยทำงานทีละหนึ่ง Step

## เพิ่ม Action หลัง DI ทำงานตรงตามคาด

- ใช้ Move XY/Z แบบ **encoder counts** และจุด Teach ของเครื่องปัจจุบัน
  ทำ Home + Offset / Teach HOLD ตามขั้นตอนเดิมก่อนทดสอบการเคลื่อนที่
- เริ่มด้วยระยะและความเร็วต่ำที่ผู้ควบคุมเครื่องอนุมัติ
- DO ใช้งานได้เฉพาะ DO1–DO4 ตาม hardware status ของเครื่อง
  ค่า ACK/echo เป็นการยืนยันคำขอ ไม่ใช่การวัดหน้าสัมผัสหรือยืนยันว่าดูดชิ้นงานติด
- ทดสอบ STOP ระหว่างรอ DI ก่อน แล้วจึงทดสอบระหว่าง Action ในสภาพเครื่องที่เหมาะสม
- หาก feedback เก่า, timeout, disconnect หรือผล STOP ไม่ยืนยัน ระบบต้องหยุด/แสดง
  unresolved ห้าม Run ต่อเอง Reconnect ต้องเป็น session ใหม่และ Enable ใหม่

## หากเริ่ม Run ไม่ได้

ดูเหตุผลใน Messages: การเชื่อมต่อ/Enable, map8, อายุ/คุณภาพ DI, session,
งาน Sequence/Home/Teach ที่ยังค้าง หรือ Action ที่ไม่รองรับ ต้องแก้สาเหตุเหล่านี้
ก่อน Run ไม่ใช้การแปลงข้อมูลเก่าเป็นศูนย์หรือข้าม interlock

เก็บ Messages และภาพ active Step พร้อมหมายเลข DI ที่ใช้เมื่อรายงานผล
การติดตั้ง/แฟลช/ทดสอบเครื่องจริงเป็นการดำเนินการของผู้ใช้ ไม่ได้เกิดขึ้นระหว่าง build นี้
