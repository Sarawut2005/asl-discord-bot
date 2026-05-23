"""
AllStarLink ↔ Discord Bridge Bot (USRP version)
สถานี E26BON-L | AllStar node 67962 ↔ USRP node 1999 ↔ Discord
"""

import os
import re
import struct
import socket
import asyncio
import logging
import audioop
import subprocess
from collections import deque
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from defusedxml import ElementTree as DET
import xml.etree.ElementTree as ET
from gtts import gTTS
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

# ─── Config ────────────────────────────────────────────────────────────
load_dotenv()
DISCORD_TOKEN     = os.getenv("DISCORD_TOKEN")
GUILD_ID          = int(os.getenv("GUILD_ID", "0"))
NEWS_CHANNEL_ID   = int(os.getenv("NEWS_CHANNEL_ID", "0"))
VOICE_CHANNEL_ID  = int(os.getenv("VOICE_CHANNEL_ID", "0"))
STATION_NAME      = os.getenv("STATION_NAME", "E26BON-L")
ASTERISK_NODE     = os.getenv("ASTERISK_NODE", "67962")
USRP_NODE         = os.getenv("USRP_NODE", "1999")
USRP_HOST         = os.getenv("USRP_HOST", "127.0.0.1")
USRP_TX_PORT      = int(os.getenv("USRP_TX_PORT", "32001"))
USRP_RX_PORT      = int(os.getenv("USRP_RX_PORT", "34001"))
TZ                = ZoneInfo(os.getenv("TZ", "Asia/Bangkok"))
ASTERISK_SOUND_DIR = Path("/var/lib/asterisk/sounds/tmd")

TMD_URLS = {
    "ภาคเหนือ":             "https://www.tmd.go.th/api/xml/region-daily-forecast?regionid=1",
    "ภาคตะวันออกเฉียงเหนือ": "https://www.tmd.go.th/api/xml/region-daily-forecast?regionid=3",
    "ภาคกลาง":              "https://www.tmd.go.th/api/xml/region-daily-forecast?regionid=4",
    "ภาคตะวันออก":          "https://www.tmd.go.th/api/xml/region-daily-forecast?regionid=5",
    "ภาคใต้":               "https://www.tmd.go.th/api/xml/region-daily-forecast?regionid=6",
    "กรุงเทพและปริมณฑล":    "https://www.tmd.go.th/api/xml/region-daily-forecast?regionid=7",
}
WARNING_URL = "https://www.tmd.go.th/api/xml/warning-news"
CAP_URL     = "https://www.tmd.go.th/api/xml/CAP"
STORM_URL   = "https://www.tmd.go.th/api/xml/storm-tracking"

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("asl-bot")

intents = discord.Intents.default()
intents.voice_states = True
bot = commands.Bot(command_prefix="!", intents=intents)


# ═══════════ USRP Protocol ═════════════════════════════════════════════
USRP_HEADER_FMT = ">4sIIIIIII"
USRP_SIG = b"USRP"
USRP_FRAME_SAMPLES = 160
USRP_AUDIO_BYTES = USRP_FRAME_SAMPLES * 2


class USRPBridge:
    """UDP bridge ระหว่าง Asterisk chan_usrp กับ Discord"""

    def __init__(self, host, tx_port, rx_port):
        self.host = host
        self.tx_port = tx_port
        self.rx_port = rx_port
        self.rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.rx_sock.bind(("0.0.0.0", rx_port))
        self.rx_sock.setblocking(False)
        self.tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.seq_tx = 0
        self.rx_buffer = deque()
        self._rx_task = None
        self._stop = False

    async def start_rx(self):
        if self._rx_task is None or self._rx_task.done():
            self._rx_task = asyncio.create_task(self._rx_loop())
            log.info("USRP RX listening on UDP %d", self.rx_port)

    async def _rx_loop(self):
        loop = asyncio.get_running_loop()
        while not self._stop:
            try:
                data = await loop.sock_recv(self.rx_sock, 4096)
            except Exception:
                await asyncio.sleep(0.01)
                continue
            if len(data) < 32 or not data.startswith(USRP_SIG):
                continue
            try:
                _, seq, _, keyup, _, ptype, _, _ = struct.unpack(
                    USRP_HEADER_FMT, data[:32])
            except struct.error:
                continue
            if ptype != 0:
                continue
            audio = data[32:32 + USRP_AUDIO_BYTES]
            if len(audio) < USRP_AUDIO_BYTES:
                continue
            self.rx_buffer.append(audio)
            while len(self.rx_buffer) > 100:
                self.rx_buffer.popleft()

    def get_pcm_8k(self):
        if not self.rx_buffer:
            return b"\x00" * USRP_AUDIO_BYTES
        return self.rx_buffer.popleft()

    def stop(self):
        self._stop = True
        try:
            self.rx_sock.close()
            self.tx_sock.close()
        except Exception:
            pass


usrp: Optional[USRPBridge] = None


class USRPDiscordSource(discord.AudioSource):
    """Audio source: USRP 8k mono → Discord 48k stereo"""

    def __init__(self, bridge):
        self.bridge = bridge
        self._resample_state = None

    def read(self):
        pcm_8k = self.bridge.get_pcm_8k()
        pcm_48k_mono, self._resample_state = audioop.ratecv(
            pcm_8k, 2, 1, 8000, 48000, self._resample_state)
        pcm_48k_stereo = audioop.tostereo(pcm_48k_mono, 2, 1.0, 1.0)
        if len(pcm_48k_stereo) < 3840:
            pcm_48k_stereo = pcm_48k_stereo.ljust(3840, b"\x00")
        elif len(pcm_48k_stereo) > 3840:
            pcm_48k_stereo = pcm_48k_stereo[:3840]
        return pcm_48k_stereo

    def is_opus(self):
        return False


# ═══════════ TMD news helpers ══════════════════════════════════════════
def strip_html(text):
    if not text:
        return ""
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">").replace("&deg;", "°"))
    text = re.sub(r"<\s*br\s*/?\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\[image\].*?\[/image\]", "", text, flags=re.DOTALL)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


async def fetch_xml(url):
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.get(url) as resp:
                resp.raise_for_status()
                data = await resp.read()
        return DET.fromstring(data)
    except Exception as e:
        log.warning("fetch_xml failed for %s: %s", url, e)
        return None


def parse_rss_items(root, limit=1):
    items = []
    channel = root.find("channel")
    if channel is None:
        return items
    for item in channel.findall("item")[:limit]:
        items.append({
            "title": (item.findtext("title") or "").strip(),
            "desc": strip_html(item.findtext("description") or ""),
            "pubDate": (item.findtext("pubDate") or "").strip(),
        })
    return items


async def get_forecast_text():
    lines = []
    for region, url in TMD_URLS.items():
        root = await fetch_xml(url)
        if root is None:
            lines.append(f"❌ {region}: ดึงไม่ได้")
            continue
        items = parse_rss_items(root, 1)
        if not items:
            lines.append(f"⚠️ {region}: ไม่พบ")
            continue
        desc = items[0]["desc"]
        thai = re.search(r"คาดหมายอุณหภูมิ.*", desc, re.DOTALL)
        if thai:
            desc = thai.group(0)
        if len(desc) > 800:
            desc = desc[:800] + "…"
        lines.append(f"📍 **{region}**\n{desc}")
    return "\n\n".join(lines)


async def get_warning_text(limit=3):
    root = await fetch_xml(WARNING_URL)
    if root is None:
        return "❌ ดึงไม่ได้"
    items = parse_rss_items(root, limit)
    if not items:
        return "ℹ️ ไม่มีคำเตือนใหม่"
    return "\n\n".join(
        f"⚠️ **{it['title']}**\n_({it['pubDate']})_\n{it['desc'][:500]}"
        for it in items)


async def get_cap_text(limit=3):
    root = await fetch_xml(CAP_URL)
    if root is None:
        return "❌ ดึง CAP ไม่ได้"
    items = parse_rss_items(root, limit)
    if not items:
        return "ℹ️ ไม่มีการแจ้งเตือนภัยใหม่"
    return "\n\n".join(
        f"🚨 **{it['title']}** _({it['pubDate']})_\n{it['desc'][:400]}"
        for it in items)


async def get_storm_text(limit=2):
    root = await fetch_xml(STORM_URL)
    if root is None:
        return "❌ ดึงข้อมูลพายุไม่ได้"
    items = parse_rss_items(root, limit)
    if not items:
        return "ℹ️ ไม่มีพายุ"
    return "\n\n".join(
        f"🌀 **{it['title']}**\n{it['desc'][:500]}" for it in items)


# ═══════════ TTS + ออกอากาศ ════════════════════════════════════════════
def make_tts(text, outfile):
    try:
        outfile.parent.mkdir(parents=True, exist_ok=True)
        mp3 = outfile.with_suffix(".mp3")
        wav = outfile.with_suffix(".wav")
        gTTS(text=text, lang="th").save(str(mp3))
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3),
             "-ar", "8000", "-ac", "1", "-acodec", "pcm_s16le", str(wav)],
            check=True, capture_output=True)
        mp3.unlink(missing_ok=True)
        subprocess.run(["chown", "asterisk:asterisk", str(wav)], check=False)
        return wav.exists()
    except Exception as e:
        log.exception("TTS failed: %s", e)
        return False


def play_to_node(sound_path, node=None):
    """ใช้ rpt playback (เล่นให้ทุก link ได้ยิน รวม EchoLink + Discord ผ่าน USRP)"""
    node = node or ASTERISK_NODE
    sound_no_ext = str(sound_path.with_suffix(""))
    try:
        r = subprocess.run(
            ["asterisk", "-rx", f"rpt playback {node} {sound_no_ext}"],
            check=True, capture_output=True, text=True)
        log.info("playback: %s", r.stdout.strip())
        return True
    except subprocess.CalledProcessError as e:
        log.error("playback failed: %s", e.stderr)
        return False


async def broadcast_to_allstar(intro, news):
    full = f"{intro}\n{news}"
    if len(full) > 4000:
        full = full[:4000] + " จบรายงาน"
    ts = datetime.now(TZ).strftime("%Y%m%d_%H%M%S")
    sound_path = ASTERISK_SOUND_DIR / f"tmd_{ts}.wav"
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, make_tts, full, sound_path):
        await loop.run_in_executor(None, play_to_node, sound_path)


# ═══════════ Discord posting ═══════════════════════════════════════════
async def send_long(channel, text, header=""):
    if header:
        await channel.send(header)
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 1900:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    for c in chunks:
        await channel.send(c)


def build_short_radio(forecast, warning, storm):
    parts = ["รายงานพยากรณ์อากาศ"]
    for block in forecast.split("\n\n"):
        clean = re.sub(r"[*📍]", "", block).strip()
        if clean:
            parts.append(clean[:250])
    if warning and "ไม่มีคำเตือน" not in warning and "ดึง" not in warning[:20]:
        parts.append("ประกาศเตือน")
        parts.append(re.sub(r"[*⚠️_]", "", warning.split("\n\n")[0]).strip()[:300])
    if storm and "ไม่มีพายุ" not in storm and "ดึง" not in storm[:20]:
        parts.append("ข่าวพายุ")
        parts.append(re.sub(r"[*🌀]", "", storm.split("\n\n")[0]).strip()[:300])
    parts.append("จบรายงาน")
    return " ".join(parts)


async def do_broadcast(send_to_radio=True, label=None):
    now = datetime.now(TZ)
    hhmm = label or now.strftime("%H.%M")
    intro = f"ที่นี่ สถานี {STATION_NAME} เวลา {hhmm} น. รายงานพยากรณ์อากาศจากกรมอุตุนิยมวิทยา"

    log.info("Fetching news…")
    forecast = await get_forecast_text()
    warning = await get_warning_text(2)
    cap = await get_cap_text(2)
    storm = await get_storm_text(1)

    channel = bot.get_channel(NEWS_CHANNEL_ID)
    if channel:
        await channel.send(
            f"📻 **{intro}**\n🕒 {now.strftime('%d/%m/%Y %H:%M น.')}\n────────────────")
        await send_long(channel, forecast, "🌤️ **พยากรณ์อากาศรายภาค**")
        await send_long(channel, warning, "⚠️ **คำเตือนล่าสุด**")
        await send_long(channel, cap, "🚨 **CAP — แจ้งเตือนภัย**")
        await send_long(channel, storm, "🌀 **เส้นทางพายุ**")
        await channel.send("────────────────\n📡 จบรายงาน")

    if send_to_radio:
        await broadcast_to_allstar(intro, build_short_radio(forecast, warning, storm))


# ═══════════ Scheduler ═════════════════════════════════════════════════
SCHEDULED = [dtime(8, 0, tzinfo=TZ), dtime(17, 0, tzinfo=TZ)]


@tasks.loop(seconds=30)
async def scheduler():
    now = datetime.now(TZ)
    for t in SCHEDULED:
        if now.hour == t.hour and now.minute == t.minute:
            key = f"{now.date()}_{t.hour:02d}{t.minute:02d}"
            if scheduler.last_run == key:
                return
            scheduler.last_run = key
            log.info("Scheduled broadcast at %s", now)
            try:
                await do_broadcast(send_to_radio=True)
            except Exception:
                log.exception("broadcast error")


scheduler.last_run = None


# ═══════════ Voice + USRP setup ════════════════════════════════════════
async def ensure_voice():
    global usrp
    if not VOICE_CHANNEL_ID:
        return
    ch = bot.get_channel(VOICE_CHANNEL_ID)
    if not isinstance(ch, discord.VoiceChannel):
        log.warning("VOICE_CHANNEL_ID ไม่พบ")
        return
    if any(vc.channel.id == ch.id for vc in bot.voice_clients):
        return
    try:
        vc = await ch.connect()
        log.info("Joined Discord voice: %s", ch.name)
        if usrp is None:
            usrp = USRPBridge(USRP_HOST, USRP_TX_PORT, USRP_RX_PORT)
            await usrp.start_rx()
        vc.play(USRPDiscordSource(usrp))
        log.info("USRP → Discord audio started")
        # link main ↔ usrp node permanent
        subprocess.run(
            ["asterisk", "-rx", f"rpt cmd {ASTERISK_NODE} ilink 3 {USRP_NODE}"],
            check=False, capture_output=True, timeout=5)
        log.info("Linked %s ↔ %s", ASTERISK_NODE, USRP_NODE)
    except Exception:
        log.exception("voice connect failed")


# ═══════════ Events + commands ═════════════════════════════════════════
@bot.event
async def on_ready():
    log.info("Logged in as %s (id=%s)", bot.user, bot.user.id)
    try:
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            bot.tree.copy_global_to(guild=guild)
            synced = await bot.tree.sync(guild=guild)
            log.info("Synced %d commands", len(synced))
            for c in synced:
                log.info("  ✓ /%s", c.name)
        else:
            await bot.tree.sync()
    except Exception:
        log.exception("sync failed")
    if not scheduler.is_running():
        scheduler.start()
    if VOICE_CHANNEL_ID:
        await ensure_voice()


@bot.tree.command(name="forecast", description="พยากรณ์อากาศรายภาค")
async def cmd_forecast(i: discord.Interaction):
    await i.response.defer(thinking=True)
    await send_long(i.followup, await get_forecast_text(), "🌤️ **พยากรณ์รายภาค**")


@bot.tree.command(name="warning", description="คำเตือนล่าสุด")
async def cmd_warning(i: discord.Interaction):
    await i.response.defer(thinking=True)
    await send_long(i.followup, await get_warning_text(3), "⚠️ **คำเตือนล่าสุด**")


@bot.tree.command(name="cap", description="CAP แจ้งเตือนภัยล่าสุด")
async def cmd_cap(i: discord.Interaction):
    await i.response.defer(thinking=True)
    await send_long(i.followup, await get_cap_text(3), "🚨 **CAP**")


@bot.tree.command(name="storm", description="เส้นทางพายุล่าสุด")
async def cmd_storm(i: discord.Interaction):
    await i.response.defer(thinking=True)
    await send_long(i.followup, await get_storm_text(2), "🌀 **เส้นทางพายุ**")


@bot.tree.command(name="test", description="ทดสอบแจ้งข่าว (Discord เท่านั้น)")
async def cmd_test(i: discord.Interaction):
    await i.response.send_message("⏳ กำลังดึงข่าว…", ephemeral=True)
    await do_broadcast(send_to_radio=False, label="ทดสอบ")


@bot.tree.command(name="announce", description="แจ้งข่าว + ออกอากาศ Allstar")
@app_commands.default_permissions(manage_messages=True)
async def cmd_announce(i: discord.Interaction):
    await i.response.send_message("📡 กำลังออกอากาศ…", ephemeral=True)
    await do_broadcast(send_to_radio=True)


@bot.tree.command(name="status", description="สถานะบอท")
async def cmd_status(i: discord.Interaction):
    now = datetime.now(TZ).strftime("%d/%m/%Y %H:%M:%S %z")
    try:
        r = subprocess.run(
            ["asterisk", "-rx", f"rpt show variables {ASTERISK_NODE}"],
            capture_output=True, text=True, timeout=5)
        asl_ok = "✅" if r.returncode == 0 else "❌"
    except Exception:
        asl_ok = "❌"
    voice_ok = "✅" if bot.voice_clients else "—"
    usrp_ok = "✅" if usrp else "—"
    await i.response.send_message(
        f"📻 **สถานี:** {STATION_NAME}\n"
        f"🕒 **เวลา:** {now}\n"
        f"🔗 **AllStar:** {ASTERISK_NODE} {asl_ok}\n"
        f"📡 **USRP:** {USRP_NODE} (UDP {USRP_RX_PORT}/{USRP_TX_PORT}) {usrp_ok}\n"
        f"🔊 **Discord voice:** {voice_ok}\n"
        f"⏰ **ออกอากาศ:** 08:00 และ 17:00 (Asia/Bangkok)")


def main():
    if not DISCORD_TOKEN:
        raise SystemExit("ขาด DISCORD_TOKEN ใน .env")
    bot.run(DISCORD_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
