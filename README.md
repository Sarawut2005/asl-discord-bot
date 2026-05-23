# AllStarLink ↔ Discord Bot

บอท Discord เชื่อมต่อกับ AllStarLink node สำหรับสถานี **E26BON-L** (node 67962)

## ฟีเจอร์

- 🗞️ แจ้งข่าวอุตุนิยมวิทยาทุกวัน 08:00 และ 17:00 น.
  - 6 ภาคของไทย + คำเตือน + CAP + เส้นทางพายุ
  - โพสต์ใน Discord text channel
  - **อ่านเป็น TTS ภาษาไทย ออกอากาศใน AllStar + EchoLink + Discord พร้อมกัน**
- 🎙️ Voice relay 2 ทาง ผ่าน USRP node 1999:
  - เสียงจาก AllStar/EchoLink → ดังใน Discord voice channel
  - คนใน Discord พูด → ออกอากาศ Allstar/EchoLink ได้
- ⚡ Slash commands: `/forecast` `/warning` `/cap` `/storm` `/test` `/announce` `/status`

## ติดตั้ง

```bash
sudo bash install_all.sh
```

จะถามค่า Discord (token, server id, channel id) แล้วทำให้หมดในรอบเดียว:
1. ติดตั้ง Python venv + packages
2. แก้ Asterisk config: เปิด chan_usrp + สร้าง node 1999
3. ลง systemd service และ enable

## ไฟล์

```
asl-discord-bot/
├── bot.py            บอทหลัก
├── install_all.sh    installer ตัวเดียว
└── README.md
```

## หลังติดตั้ง

```bash
# ดู log
journalctl -u asl-discord-bot -f

# แก้ config
nano /opt/allstar-discord-bot/.env

# restart
systemctl restart asl-discord-bot
```

ใน Discord ลองพิมพ์ `/status` เพื่อตรวจสถานะ
