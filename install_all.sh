#!/bin/bash
# install_all.sh — ติดตั้งทุกอย่างในคำสั่งเดียว
#
# ทำสิ่งต่อไปนี้:
#   1. ติดตั้ง dependencies (ffmpeg, python venv ฯลฯ)
#   2. คัดลอกไฟล์บอทไป /opt/allstar-discord-bot/
#   3. สร้าง Python venv และติดตั้ง pip packages
#   4. ตั้งค่า Asterisk: เปิด chan_usrp + สร้าง node USRP 1999
#   5. ติดตั้ง systemd service
#   6. ถามค่า config จากผู้ใช้ → เขียน .env
#
# Usage: sudo bash install_all.sh

set -e

# ─── ค่าเริ่มต้น ───────────────────────────────────────────────────────
INSTALL_DIR=/opt/allstar-discord-bot
SOUND_DIR=/var/lib/asterisk/sounds/tmd
USRP_NODE=1999
MAIN_NODE=67962
USRP_TX_PORT=32001    # bot → asterisk
USRP_RX_PORT=34001    # asterisk → bot

RPT_CONF=/etc/asterisk/rpt.conf
MODULES_CONF=/etc/asterisk/modules.conf
EXT_CONF=/etc/asterisk/extensions.conf

# ─── ตรวจสอบสิทธิ์ root ─────────────────────────────────────────────────
if [ "$EUID" -ne 0 ]; then
    echo "❌ ต้องรันด้วย sudo"
    exit 1
fi

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$SCRIPT_DIR"

# ─── ตรวจไฟล์ที่ต้องมีในโฟลเดอร์เดียวกัน ───────────────────────────────
for f in bot.py; do
    [ -f "$f" ] || { echo "❌ ไม่พบไฟล์ $f ในโฟลเดอร์ปัจจุบัน"; exit 1; }
done

echo "════════════════════════════════════════════════════════════"
echo "  AllStarLink ↔ Discord Bot Installer"
echo "  สถานี: E26BON-L | AllStar node $MAIN_NODE → USRP node $USRP_NODE"
echo "════════════════════════════════════════════════════════════"
echo ""

# ─── 1. ติดตั้ง dependencies ระบบ ──────────────────────────────────────
echo "▶ [1/6] ติดตั้ง dependencies ระบบ"
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip ffmpeg libopus0 libsodium23 \
    >/dev/null

# ─── 2. คัดลอกไฟล์บอท ──────────────────────────────────────────────────
echo "▶ [2/6] คัดลอกไฟล์บอทไป $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
cp -v "$SCRIPT_DIR/bot.py" "$INSTALL_DIR/bot.py"

# requirements.txt
cat > "$INSTALL_DIR/requirements.txt" <<'EOF'
discord.py[voice]>=2.4.0
aiohttp>=3.9.0
gTTS>=2.5.1
python-dotenv>=1.0.1
defusedxml>=0.7.1
PyNaCl>=1.5.0
EOF

# ─── 3. Python venv ────────────────────────────────────────────────────
echo "▶ [3/6] สร้าง Python venv + ติดตั้ง packages"
python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip -q
"$INSTALL_DIR/venv/bin/pip" install -q -r "$INSTALL_DIR/requirements.txt"

mkdir -p "$SOUND_DIR"
chown -R asterisk:asterisk "$SOUND_DIR"

# ─── 4. ตั้งค่า Asterisk: chan_usrp + node 1999 ────────────────────────
echo "▶ [4/6] ตั้งค่า Asterisk (chan_usrp + node $USRP_NODE)"

# 4.1 เปิด chan_usrp ใน modules.conf
if grep -qE "^[[:space:]]*noload[[:space:]]*=>[[:space:]]*chan_usrp\.so" "$MODULES_CONF"; then
    sed -i 's|^[[:space:]]*noload[[:space:]]*=>[[:space:]]*chan_usrp\.so|load => chan_usrp.so|' "$MODULES_CONF"
    echo "  ✓ modules.conf: noload → load"
elif ! grep -qE "^[[:space:]]*load[[:space:]]*=>[[:space:]]*chan_usrp\.so" "$MODULES_CONF"; then
    echo "load => chan_usrp.so       ; USRP Channel Driver" >> "$MODULES_CONF"
    echo "  ✓ modules.conf: เพิ่ม load => chan_usrp.so"
else
    echo "  ✓ modules.conf: chan_usrp เปิดอยู่แล้ว"
fi

# 4.2 เพิ่ม [1999] ใน rpt.conf
if ! grep -qE "^\[$USRP_NODE\]" "$RPT_CONF"; then
    cp "$RPT_CONF" "${RPT_CONF}.bak.$(date +%s)"
    cat >> "$RPT_CONF" <<EOF

; ── USRP bridge node for Discord (auto-added) ──
[$USRP_NODE]
rxchannel = USRP/127.0.0.1:$USRP_RX_PORT:$USRP_TX_PORT
duplex = 0
hangtime = 0
althangtime = 0
totime = 180000
politeid = 30000
holdofftelem = 1
telemdefault = 1
beaconing = 0
EOF
    echo "  ✓ rpt.conf: เพิ่ม [$USRP_NODE]"
else
    echo "  ✓ rpt.conf: [$USRP_NODE] มีอยู่แล้ว"
fi

# 4.3 เพิ่ม dialplan ใน extensions.conf
if ! grep -qE "^exten[[:space:]]*=>[[:space:]]*$USRP_NODE,1,rpt" "$EXT_CONF"; then
    if grep -q "^\[radio-secure\]" "$EXT_CONF"; then
        sed -i "/^\[radio-secure\]/a exten => $USRP_NODE,1,rpt($USRP_NODE)   ; USRP bridge" "$EXT_CONF"
        echo "  ✓ extensions.conf: เพิ่ม dialplan ใน [radio-secure]"
    fi
else
    echo "  ✓ extensions.conf: dialplan มีอยู่แล้ว"
fi

# 4.4 ถาม config Asterisk port ใน firewall (ASL3 อาจมี firewall block)
# UDP 32001/34001 เป็น loopback (127.0.0.1) ไม่ต้องเปิด firewall

# ─── 5. systemd service ────────────────────────────────────────────────
echo "▶ [5/6] ติดตั้ง systemd service"
cat > /etc/systemd/system/asl-discord-bot.service <<EOF
[Unit]
Description=AllStarLink Discord Bridge Bot
After=network-online.target asterisk.service
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=$INSTALL_DIR
EnvironmentFile=$INSTALL_DIR/.env
ExecStart=$INSTALL_DIR/venv/bin/python $INSTALL_DIR/bot.py
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
echo "  ✓ /etc/systemd/system/asl-discord-bot.service"

# ─── 6. .env config ────────────────────────────────────────────────────
echo "▶ [6/6] สร้างไฟล์ .env"

if [ -f "$INSTALL_DIR/.env" ]; then
    echo "  ⚠️ มี .env อยู่แล้ว — ใช้ของเดิม"
else
    echo ""
    echo "── กรุณาใส่ข้อมูล Discord (ดูจาก Developer Portal) ──"
    read -p "DISCORD_TOKEN: " DISCORD_TOKEN
    read -p "GUILD_ID (Server ID): " GUILD_ID
    read -p "NEWS_CHANNEL_ID (text channel ที่จะโพสต์ข่าว): " NEWS_CHANNEL_ID
    read -p "VOICE_CHANNEL_ID (voice channel สำหรับ relay, ใส่ 0 ถ้ายังไม่ใช้): " VOICE_CHANNEL_ID

    cat > "$INSTALL_DIR/.env" <<EOF
# Discord
DISCORD_TOKEN=$DISCORD_TOKEN
GUILD_ID=$GUILD_ID
NEWS_CHANNEL_ID=$NEWS_CHANNEL_ID
VOICE_CHANNEL_ID=${VOICE_CHANNEL_ID:-0}

# Station info
STATION_NAME=E26BON-L
ASTERISK_NODE=$MAIN_NODE

# USRP bridge
USRP_NODE=$USRP_NODE
USRP_HOST=127.0.0.1
USRP_TX_PORT=$USRP_TX_PORT
USRP_RX_PORT=$USRP_RX_PORT

# Timezone
TZ=Asia/Bangkok
EOF
    chmod 600 "$INSTALL_DIR/.env"
    echo "  ✓ บันทึก .env แล้ว"
fi

# ─── เริ่ม Asterisk + Bot ─────────────────────────────────────────────
echo ""
echo "▶ Restart Asterisk เพื่อโหลด chan_usrp + node $USRP_NODE"
systemctl restart asterisk
sleep 5

# เช็คว่า chan_usrp + node 1999 โหลดสำเร็จ
USRP_LOADED=$(asterisk -rx "module show like usrp" 2>/dev/null | grep -c "Running" || true)
USRP_CHAN=$(asterisk -rx "rpt show channels $USRP_NODE" 2>&1 | grep -c rxchannel || true)

echo "   chan_usrp Running modules: $USRP_LOADED"
echo "   node $USRP_NODE channels:     $USRP_CHAN"

if [ "$USRP_LOADED" -ge 1 ] && [ "$USRP_CHAN" -ge 1 ]; then
    echo "   ✅ Asterisk พร้อม"
else
    echo "   ⚠️ มีปัญหา — ดู /var/log/asterisk/messages.log"
fi

echo ""
echo "▶ เริ่มบอท Discord"
systemctl enable --now asl-discord-bot
sleep 3
systemctl status asl-discord-bot --no-pager -n 10 || true

echo ""
echo "════════════════════════════════════════════════════════════"
echo "  ✅ ติดตั้งเสร็จสมบูรณ์"
echo "════════════════════════════════════════════════════════════"
echo ""
echo "ดู log บอท:    journalctl -u asl-discord-bot -f"
echo "Restart บอท:    systemctl restart asl-discord-bot"
echo "แก้ config:    nano $INSTALL_DIR/.env"
echo ""
echo "ใน Discord ลองพิมพ์:"
echo "  /status     - ดูสถานะระบบ"
echo "  /test       - ดึงข่าวล่าสุด (ไม่ออกอากาศ)"
echo "  /announce   - แจ้งข่าว + ออกอากาศ Allstar"
echo ""
