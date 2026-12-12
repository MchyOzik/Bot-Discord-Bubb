import asyncio
import collections
import io
import logging
import os
import random
import re
import shlex
import shutil
import sqlite3
import tempfile
import time
import datetime as dt
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

try:
    import yt_dlp
    HAS_YTDLP = True
except ImportError:  # fitur musik nonaktif sampai yt-dlp dipasang
    HAS_YTDLP = False

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
    HAS_PIL = True
except ImportError:  # tanpa Pillow, kartu diganti embed biasa
    HAS_PIL = False

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
TEST_GUILD_ID = (os.getenv("GUILD_ID") or "").strip()  # isi biar command muncul instan
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Jakarta"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "pengingat.db")
KARAKTER_FILE = os.path.join(BASE_DIR, "karakter.png")
XP_COOLDOWN = int(os.getenv("XP_COOLDOWN", "60"))  # detik jeda antar pesan yang dihitung XP

BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
         "Agustus", "September", "Oktober", "November", "Desember"]

# jenis: (emoji, label, warna embed)
JENIS = {
    "ultah": ("🎂", "Ulang Tahun", 0xFF8FB1),
    "libur": ("🎉", "Hari Besar", 0x57C7FF),
    "kenangan": ("💫", "Peringatan", 0xB794F6),
}

BAWAAN = [
    ("Hari Kemerdekaan RI", 8, 17, "libur", "🇮🇩 Dirgahayu Republik Indonesia! Selamat 17 Agustus, semuanya!"),
    ("Tahun Baru", 1, 1, "libur", "🎆 Selamat Tahun Baru! Semoga tahun ini lebih seru bareng-bareng."),
    ("Hari Natal", 12, 25, "libur", "🎄 Selamat Natal bagi yang merayakan!"),
]

# ---------------------------------------------------------------- database
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS settings (
    guild_id   INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    role_id    INTEGER,
    jam        INTEGER NOT NULL DEFAULT 8,
    menit      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  INTEGER NOT NULL,
    nama      TEXT NOT NULL,
    bulan     INTEGER NOT NULL,
    hari      INTEGER NOT NULL,
    jenis     TEXT NOT NULL,
    user_id   INTEGER,
    pesan     TEXT,
    tahun     INTEGER,
    last_sent TEXT
);
CREATE TABLE IF NOT EXISTS sapaan (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER,
    jam       INTEGER NOT NULL,
    menit     INTEGER NOT NULL,
    pesan     TEXT,
    ulangi    TEXT NOT NULL DEFAULT 'sekali',
    last_sent TEXT
);
CREATE TABLE IF NOT EXISTS welcome (
    guild_id   INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    role_id    INTEGER
);
CREATE TABLE IF NOT EXISTS members (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    xp         INTEGER NOT NULL DEFAULT 0,
    coins      INTEGER NOT NULL DEFAULT 0,
    last_msg   REAL NOT NULL DEFAULT 0,
    last_daily TEXT,
    streak     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS level_roles (
    guild_id INTEGER NOT NULL,
    level    INTEGER NOT NULL,
    role_id  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, level)
);
CREATE TABLE IF NOT EXISTS shop (
    guild_id INTEGER NOT NULL,
    role_id  INTEGER NOT NULL,
    harga    INTEGER NOT NULL,
    PRIMARY KEY (guild_id, role_id)
);
CREATE TABLE IF NOT EXISTS online_harian (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    tanggal  TEXT NOT NULL,
    detik    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, tanggal)
);
""")
db.commit()


def q(sql, args=(), one=False):
    cur = db.execute(sql, args)
    db.commit()
    return cur.fetchone() if one else cur.fetchall()


# ---------------------------------------------------------------- util tanggal
def safe_date(year, month, day):
    """29 Feb di tahun non-kabisat dianggap 28 Feb."""
    try:
        return dt.date(year, month, day)
    except ValueError:
        return dt.date(year, 2, 28)


def valid_md(month, day):
    try:
        dt.date(2024, month, day)  # 2024 tahun kabisat
        return True
    except ValueError:
        return False


def next_occurrence(month, day, today):
    d = safe_date(today.year, month, day)
    return d if d >= today else safe_date(today.year + 1, month, day)


def countdown(d, today):
    n = (d - today).days
    return "hari ini 🎉" if n == 0 else "besok" if n == 1 else f"{n} hari lagi"


# ---------------------------------------------------------------- embed
def build_embed(guild, ev, today):
    emoji, label, warna = JENIS[ev["jenis"]]
    embed = discord.Embed(color=warna, timestamp=dt.datetime.now(TZ))

    if ev["jenis"] == "ultah" and ev["user_id"]:
        embed.title = "🎂 Selamat Ulang Tahun!"
        desc = f"Hari ini hari spesial <@{ev['user_id']}>!"
        if ev["tahun"]:
            desc += f"\nGenap **{today.year - ev['tahun']} tahun** hari ini. 🎈"
        if ev["pesan"]:
            desc += f"\n\n{ev['pesan']}"
        embed.description = desc
        member = guild.get_member(ev["user_id"])
        if member:
            embed.set_thumbnail(url=member.display_avatar.url)
    else:
        embed.title = f"{emoji} {ev['nama']}"
        embed.description = ev["pesan"] or f"Hari ini kita memperingati **{ev['nama']}**."
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

    embed.set_footer(text=f"{guild.name} • {label}")
    return embed


async def kirim_event(guild, setting, ev, today):
    channel = guild.get_channel(setting["channel_id"])
    if channel is None:
        return False
    parts = []
    if setting["role_id"]:
        parts.append(f"<@&{setting['role_id']}>")
    if ev["jenis"] == "ultah" and ev["user_id"]:
        parts.append(f"<@{ev['user_id']}>")
    try:
        await channel.send(content=" ".join(parts) or None,
                           embed=build_embed(guild, ev, today))
    except discord.HTTPException as e:
        print(f"[{guild.name}] gagal kirim pengumuman: {e}")
        return False
    return True


# ---------------------------------------------------------------- sapaan karakter
def sapaan_payload(guild, sp):
    pesan = sp["pesan"] or "Haii!"
    desc = f"### 💬 “{pesan}”"
    if sp["user_id"]:
        desc += f"\nuntuk <@{sp['user_id']}>"
    embed = discord.Embed(description=desc, color=0x2B2438, timestamp=dt.datetime.now(TZ))
    embed.set_footer(text=guild.name)
    payload = {"embed": embed}
    if os.path.exists(KARAKTER_FILE):
        embed.set_image(url="attachment://karakter.png")
        payload["file"] = discord.File(KARAKTER_FILE, filename="karakter.png")
    return payload


async def kirim_sapaan(guild, channel, sp):
    content = f"<@{sp['user_id']}>" if sp["user_id"] else None
    try:
        await channel.send(content=content, **sapaan_payload(guild, sp))
    except discord.HTTPException as e:
        print(f"[{guild.name}] gagal kirim sapaan: {e}")
        return False
    return True


# ---------------------------------------------------------------- kartu visual (Pillow)
UNGU = (176, 132, 255, 255)
PUTIH = (255, 255, 255, 255)
ABU = (205, 200, 222, 255)


def titik(n):
    return f"{n:,}".replace(",", ".")


def _font(size, bold=False):
    names = ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold \
        else ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _fit(d, text, font, maxw):
    if d.textlength(text, font=font) <= maxw:
        return text
    while len(text) > 1 and d.textlength(text + "...", font=font) > maxw:
        text = text[:-1]
    return text + "..."


def _base_card(w, h):
    if os.path.exists(KARAKTER_FILE):
        bg = ImageOps.fit(Image.open(KARAKTER_FILE).convert("RGB"), (w, h), centering=(0.5, 0.28))
        bg = bg.filter(ImageFilter.GaussianBlur(3))
    else:
        bg = Image.new("RGB", (w, h), (24, 20, 36))
    overlay = Image.new("RGBA", (w, h))
    od = ImageDraw.Draw(overlay)
    for x in range(w):  # gelap di kiri, agak terang di kanan
        od.line([(x, 0), (x, h)], fill=(14, 11, 24, int(225 - 150 * x / w)))
    return Image.alpha_composite(bg.convert("RGBA"), overlay)


def _avatar(data, size):
    if data:
        av = Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size), Image.LANCZOS)
    else:
        av = Image.new("RGBA", (size, size), (70, 65, 90, 255))
    big = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    av.putalpha(big.resize((size, size), Image.LANCZOS))
    return av


def _paste_avatar(card, data, x, y, size, warna=UNGU, ring=6):
    ImageDraw.Draw(card).ellipse((x - ring, y - ring, x + size + ring, y + size + ring), fill=warna)
    card.alpha_composite(_avatar(data, size), (x, y))


def _finish(card):
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, card.width - 1, card.height - 1), radius=28, fill=255)
    card.putalpha(mask)
    buf = io.BytesIO()
    card.save(buf, "PNG")
    return buf.getvalue()


def render_welcome(nama, urutan, avatar_bytes):
    card = _base_card(900, 320)
    _paste_avatar(card, avatar_bytes, 50, 60, 200)
    d = ImageDraw.Draw(card, "RGBA")
    d.text((300, 62), "SELAMAT DATANG", font=_font(28, True), fill=UNGU)
    f_nama = _font(56, True)
    d.text((300, 104), _fit(d, nama, f_nama, 560), font=f_nama, fill=PUTIH)
    d.text((300, 190), f"Kamu member ke-{titik(urutan)}", font=_font(30), fill=ABU)
    d.text((300, 238), "Semoga betah dan seru-seruan di sini!", font=_font(26), fill=ABU)
    return _finish(card)


def render_profile(nama, level, xp_now, xp_need, rank, koin, avatar_bytes):
    card = _base_card(900, 320)
    _paste_avatar(card, avatar_bytes, 50, 60, 200)
    d = ImageDraw.Draw(card, "RGBA")
    f_nama = _font(50, True)
    d.text((300, 40), _fit(d, nama, f_nama, 560), font=f_nama, fill=PUTIH)
    d.text((300, 108), f"Level {level}", font=_font(40, True), fill=UNGU)
    d.text((300, 160), f"Peringkat #{rank}   |   {titik(koin)} koin", font=_font(28), fill=ABU)
    bx, by, bw, bh = 300, 250, 540, 26
    teks = f"{titik(xp_now)} / {titik(xp_need)} XP"
    f_xp = _font(22)
    d.text((bx + bw - d.textlength(teks, font=f_xp), by - 34), teks, font=f_xp, fill=ABU)
    jalur = Image.new("RGBA", card.size, (0, 0, 0, 0))  # lapisan terpisah agar benar-benar transparan
    ImageDraw.Draw(jalur).rounded_rectangle((bx, by, bx + bw, by + bh), radius=13, fill=(255, 255, 255, 45))
    card.alpha_composite(jalur)
    d = ImageDraw.Draw(card, "RGBA")
    isi = int(bw * min(xp_now / max(xp_need, 1), 1))
    if isi > 0:
        d.rounded_rectangle((bx, by, bx + max(isi, bh), by + bh), radius=13, fill=UNGU)
    return _finish(card)


# ---------------------------------------------------------------- level & koin
def level_for(xp):
    return int((xp / 50) ** 0.5)


def xp_for(level):
    return 50 * level * level


def get_member_row(gid, uid):
    q("INSERT OR IGNORE INTO members (guild_id, user_id) VALUES (?,?)", (gid, uid))
    return q("SELECT * FROM members WHERE guild_id=? AND user_id=?", (gid, uid), one=True)


async def _avatar_bytes(member):
    return await member.display_avatar.replace(size=256, format="png").read()


async def welcome_payload(member, urutan):
    embed = discord.Embed(color=0x2B2438)
    embed.description = f"Halo {member.mention}, selamat datang di **{member.guild.name}**!"
    if not HAS_PIL:
        embed.title = "👋 Member Baru!"
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"Member ke-{titik(urutan)}")
        return {"embed": embed}
    png = await asyncio.to_thread(render_welcome, member.display_name, urutan, await _avatar_bytes(member))
    embed.set_image(url="attachment://kartu.png")
    return {"embed": embed, "file": discord.File(io.BytesIO(png), filename="kartu.png")}


async def profile_payload(member):
    row = get_member_row(member.guild.id, member.id)
    lvl = level_for(row["xp"])
    base = xp_for(lvl)
    now_xp, need_xp = row["xp"] - base, xp_for(lvl + 1) - base
    rank = q("SELECT COUNT(*)+1 AS r FROM members WHERE guild_id=? AND xp>?",
             (member.guild.id, row["xp"]), one=True)["r"]
    embed = discord.Embed(color=0x2B2438)
    if not HAS_PIL:
        embed.title = f"👤 {member.display_name}"
        embed.description = (f"**Level {lvl}** • {titik(now_xp)}/{titik(need_xp)} XP\n"
                             f"Peringkat #{rank} • 💰 {titik(row['coins'])} koin")
        embed.set_thumbnail(url=member.display_avatar.url)
        return {"embed": embed}
    png = await asyncio.to_thread(render_profile, member.display_name, lvl, now_xp, need_xp,
                                  rank, row["coins"], await _avatar_bytes(member))
    embed.set_image(url="attachment://kartu.png")
    return {"embed": embed, "file": discord.File(io.BytesIO(png), filename="kartu.png")}


# ---------------------------------------------------------------- bot
class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True  # perlu untuk kartu sambutan dan role otomatis
        intents.presences = True  # perlu untuk menghitung waktu online
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        try:
            if TEST_GUILD_ID:
                g = discord.Object(id=int(TEST_GUILD_ID))
                self.tree.copy_global_to(guild=g)
                # kosongkan command global lama supaya tidak dobel / ada sisa versi lama
                self.tree.clear_commands(guild=None)
                await self.tree.sync()
                synced = await self.tree.sync(guild=g)
                print("Mode: khusus server GUILD_ID", TEST_GUILD_ID)
            else:
                synced = await self.tree.sync()
                print("Mode: global (bisa lama muncul, isi GUILD_ID di .env agar instan)")
            print("Command terdaftar:", sorted(c.name for c in synced))
        except discord.Forbidden:
            print("GAGAL sync (Missing Access): undang ulang bot dengan scope 'bot' dan "
                  "'applications.commands', atau cek GUILD_ID.")
        except discord.HTTPException as e:
            print("GAGAL sync:", e)
        cek_jadwal.start()
        hitung_online.start()

    async def on_ready(self):
        print(f"Login sebagai {self.user} (id {self.user.id})")
        try:
            import davey
            davey_info = getattr(davey, "__version__", "terpasang")
        except ImportError:
            davey_info = "TIDAK ADA"
        yt = getattr(getattr(yt_dlp, "version", None), "__version__", "?") if HAS_YTDLP else "TIDAK ADA"
        print(f"Voice: discord.py {discord.__version__} | davey: {davey_info} | yt-dlp: {yt} | "
              f"ffmpeg: {shutil.which('ffmpeg') or 'TIDAK ADA'} | deno: {shutil.which('deno') or 'TIDAK ADA'}")
        masalah = davey_bermasalah()
        if masalah:
            print(f"!!! PERINGATAN: davey {masalah} tidak cocok dengan discord.py {discord.__version__}, musik akan senyap.")
            print('!!! Perbaiki dengan: python -m pip install "davey>=0.1.7,<0.2"')
        print("Bot ada di server:", [(g.name, g.id) for g in self.guilds])
        if TEST_GUILD_ID and int(TEST_GUILD_ID) not in [g.id for g in self.guilds]:
            print("PERINGATAN: GUILD_ID di .env tidak cocok dengan server mana pun tempat bot berada.")


client = Bot()
tree = client.tree


@tasks.loop(minutes=1)
async def cek_jadwal():
    now = dt.datetime.now(TZ)
    today = now.date()
    for s in q("SELECT * FROM settings"):
        if (now.hour, now.minute) < (s["jam"], s["menit"]):
            continue
        guild = client.get_guild(s["guild_id"])
        if guild is None:
            continue
        for ev in q("SELECT * FROM events WHERE guild_id=?", (s["guild_id"],)):
            if ev["last_sent"] == today.isoformat():
                continue
            if safe_date(today.year, ev["bulan"], ev["hari"]) != today:
                continue
            if await kirim_event(guild, s, ev, today):
                q("UPDATE events SET last_sent=? WHERE id=?", (today.isoformat(), ev["id"]))

    for sp in q("SELECT * FROM sapaan"):
        if sp["last_sent"] == today.isoformat():
            continue
        if (now.hour, now.minute) < (sp["jam"], sp["menit"]):
            continue
        guild = client.get_guild(sp["guild_id"])
        s = q("SELECT * FROM settings WHERE guild_id=?", (sp["guild_id"],), one=True)
        if guild is None or s is None:
            continue
        channel = guild.get_channel(s["channel_id"])
        if channel is None:
            continue
        if await kirim_sapaan(guild, channel, sp):
            if sp["ulangi"] == "sekali":
                q("DELETE FROM sapaan WHERE id=?", (sp["id"],))
            else:
                q("UPDATE sapaan SET last_sent=? WHERE id=?", (today.isoformat(), sp["id"]))


@cek_jadwal.before_loop
async def _tunggu():
    await client.wait_until_ready()


def is_admin(i: discord.Interaction):
    return i.permissions.manage_guild


# ---------------------------------------------------------------- commands
@tree.command(name="setup", description="Atur channel, role mention, dan jam pengumuman")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
@app_commands.describe(channel="Channel tujuan pengumuman", role="Role yang di-mention (opsional)",
                       jam="Jam kirim 0-23 (default 8)", menit="Menit kirim 0-59 (default 0)",
                       isi_bawaan="Tambahkan 17 Agustus, Tahun Baru, Natal")
async def setup(i: discord.Interaction, channel: discord.TextChannel,
                role: discord.Role | None = None,
                jam: app_commands.Range[int, 0, 23] = 8,
                menit: app_commands.Range[int, 0, 59] = 0,
                isi_bawaan: bool = False):
    q("""INSERT INTO settings (guild_id, channel_id, role_id, jam, menit)
         VALUES (?,?,?,?,?)
         ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id,
         role_id=excluded.role_id, jam=excluded.jam, menit=excluded.menit""",
      (i.guild_id, channel.id, role.id if role else None, jam, menit))
    if isi_bawaan:
        for nama, b, h, jenis, pesan in BAWAAN:
            ada = q("SELECT 1 FROM events WHERE guild_id=? AND nama=?", (i.guild_id, nama), one=True)
            if not ada:
                q("INSERT INTO events (guild_id,nama,bulan,hari,jenis,pesan) VALUES (?,?,?,?,?,?)",
                  (i.guild_id, nama, b, h, jenis, pesan))
    embed = discord.Embed(title="⚙️ Pengaturan tersimpan", color=0x57F287)
    embed.add_field(name="Channel", value=channel.mention)
    embed.add_field(name="Role", value=role.mention if role else "—")
    embed.add_field(name="Jam kirim", value=f"{jam:02d}:{menit:02d} ({TZ.key})")
    await i.response.send_message(embed=embed, ephemeral=True)


@tree.command(name="tambah", description="Tambah hari peringatan (hari besar, kenangan, dll)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
@app_commands.describe(nama="Nama peringatan", hari="Tanggal 1-31", bulan="Bulan 1-12",
                       jenis="Jenis peringatan", pesan="Pesan kustom (opsional)")
@app_commands.choices(jenis=[
    app_commands.Choice(name="Hari Besar", value="libur"),
    app_commands.Choice(name="Peringatan / Kenangan", value="kenangan"),
])
async def tambah(i: discord.Interaction, nama: app_commands.Range[str, 1, 80],
                 hari: app_commands.Range[int, 1, 31], bulan: app_commands.Range[int, 1, 12],
                 jenis: app_commands.Choice[str], pesan: app_commands.Range[str, 1, 500] | None = None):
    if not valid_md(bulan, hari):
        return await i.response.send_message("❌ Tanggal itu tidak valid.", ephemeral=True)
    q("INSERT INTO events (guild_id,nama,bulan,hari,jenis,pesan) VALUES (?,?,?,?,?,?)",
      (i.guild_id, nama, bulan, hari, jenis.value, pesan))
    await i.response.send_message(f"✅ **{nama}** ditambahkan: {hari} {BULAN[bulan - 1]}.", ephemeral=True)


@tree.command(name="ultah", description="Atur ulang tahun (untuk dirimu, atau orang lain jika kamu admin)")
@app_commands.guild_only()
@app_commands.describe(hari="Tanggal 1-31", bulan="Bulan 1-12", tahun="Tahun lahir (opsional, untuk hitung umur)",
                       user="Orang lain (khusus admin)", pesan="Pesan kustom (opsional)")
async def ultah(i: discord.Interaction, hari: app_commands.Range[int, 1, 31],
                bulan: app_commands.Range[int, 1, 12],
                tahun: app_commands.Range[int, 1900, 2100] | None = None,
                user: discord.Member | None = None,
                pesan: app_commands.Range[str, 1, 300] | None = None):
    target = user or i.user
    if target.id != i.user.id and not is_admin(i):
        return await i.response.send_message("❌ Hanya admin yang bisa mengatur ulang tahun orang lain.", ephemeral=True)
    if not valid_md(bulan, hari):
        return await i.response.send_message("❌ Tanggal itu tidak valid.", ephemeral=True)
    q("DELETE FROM events WHERE guild_id=? AND jenis='ultah' AND user_id=?", (i.guild_id, target.id))
    q("INSERT INTO events (guild_id,nama,bulan,hari,jenis,user_id,pesan,tahun) VALUES (?,?,?,?,?,?,?,?)",
      (i.guild_id, f"Ultah {target.display_name}", bulan, hari, "ultah", target.id, pesan, tahun))
    await i.response.send_message(
        f"🎂 Ulang tahun {target.mention} tercatat: **{hari} {BULAN[bulan - 1]}**.", ephemeral=True)


@tree.command(name="daftar", description="Lihat semua peringatan, urut dari yang terdekat")
@app_commands.guild_only()
async def daftar(i: discord.Interaction):
    today = dt.datetime.now(TZ).date()
    rows = q("SELECT * FROM events WHERE guild_id=?", (i.guild_id,))
    if not rows:
        return await i.response.send_message("Belum ada peringatan. Tambah dengan `/ultah` atau `/tambah`.", ephemeral=True)
    items = sorted(((next_occurrence(r["bulan"], r["hari"], today), r) for r in rows), key=lambda x: x[0])
    lines = []
    for d, r in items[:25]:
        emoji = JENIS[r["jenis"]][0]
        nama = f"<@{r['user_id']}>" if r["user_id"] else r["nama"]
        lines.append(f"`#{r['id']}` {emoji} **{nama}**: {r['hari']} {BULAN[r['bulan'] - 1]} • *{countdown(d, today)}*")
    embed = discord.Embed(title="📅 Daftar Peringatan", description="\n".join(lines), color=0x5865F2)
    embed.set_footer(text=f"{len(rows)} peringatan • hapus dengan /hapus id")
    await i.response.send_message(embed=embed)


@tree.command(name="hapus", description="Hapus peringatan berdasarkan ID (lihat di /daftar)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def hapus(i: discord.Interaction, id: int):
    r = q("SELECT * FROM events WHERE id=? AND guild_id=?", (id, i.guild_id), one=True)
    if not r:
        return await i.response.send_message("❌ ID tidak ditemukan.", ephemeral=True)
    q("DELETE FROM events WHERE id=?", (id,))
    await i.response.send_message(f"🗑️ **{r['nama']}** dihapus.", ephemeral=True)


@tree.command(name="tes", description="Kirim pratinjau pengumuman sekarang (tidak menandai terkirim)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def tes(i: discord.Interaction, id: int):
    s = q("SELECT * FROM settings WHERE guild_id=?", (i.guild_id,), one=True)
    if not s:
        return await i.response.send_message("❌ Jalankan `/setup` dulu.", ephemeral=True)
    r = q("SELECT * FROM events WHERE id=? AND guild_id=?", (id, i.guild_id), one=True)
    if not r:
        return await i.response.send_message("❌ ID tidak ditemukan.", ephemeral=True)
    today = dt.datetime.now(TZ).date()
    await i.response.send_message(embed=build_embed(i.guild, r, today), ephemeral=True)


@tree.command(name="panggil", description="Jadwalkan karakter muncul dan menyapa di channel")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
@app_commands.describe(jam="Jam muncul 0-23", menit="Menit muncul 0-59",
                       user="Siapa yang disapa (kosongkan untuk semua orang)",
                       pesan="Kata yang diucapkan (default: Haii!)",
                       ulangi="Sekali saja atau setiap hari (default: sekali)")
@app_commands.choices(ulangi=[
    app_commands.Choice(name="Sekali saja", value="sekali"),
    app_commands.Choice(name="Setiap hari", value="harian"),
])
async def panggil(i: discord.Interaction, jam: app_commands.Range[int, 0, 23],
                  menit: app_commands.Range[int, 0, 59],
                  user: discord.Member | None = None,
                  pesan: app_commands.Range[str, 1, 200] | None = None,
                  ulangi: app_commands.Choice[str] | None = None):
    if not q("SELECT 1 FROM settings WHERE guild_id=?", (i.guild_id,), one=True):
        return await i.response.send_message("❌ Jalankan `/setup` dulu untuk memilih channel.", ephemeral=True)
    mode = ulangi.value if ulangi else "sekali"
    now = dt.datetime.now(TZ)
    lewat = (now.hour, now.minute) >= (jam, menit)  # jam hari ini sudah lewat -> mulai besok
    q("INSERT INTO sapaan (guild_id,user_id,jam,menit,pesan,ulangi,last_sent) VALUES (?,?,?,?,?,?,?)",
      (i.guild_id, user.id if user else None, jam, menit, pesan, mode,
       now.date().isoformat() if lewat else None))
    untuk = user.mention if user else "semua orang"
    mulai = "besok" if lewat else "hari ini"
    await i.response.send_message(
        f"✅ Karakter akan menyapa **{untuk}** jam **{jam:02d}:{menit:02d}** "
        f"({'setiap hari' if mode == 'harian' else 'sekali'}, mulai {mulai}).", ephemeral=True)


@tree.command(name="panggil-daftar", description="Lihat jadwal sapaan karakter")
@app_commands.guild_only()
async def panggil_daftar(i: discord.Interaction):
    rows = q("SELECT * FROM sapaan WHERE guild_id=? ORDER BY jam, menit", (i.guild_id,))
    if not rows:
        return await i.response.send_message("Belum ada jadwal sapaan. Buat dengan `/panggil`.", ephemeral=True)
    lines = [f"`#{r['id']}` ⏰ **{r['jam']:02d}:{r['menit']:02d}** • "
             f"{'<@' + str(r['user_id']) + '>' if r['user_id'] else 'semua orang'} • "
             f"{'setiap hari' if r['ulangi'] == 'harian' else 'sekali'}" for r in rows[:25]]
    embed = discord.Embed(title="💬 Jadwal Sapaan", description="\n".join(lines), color=0x2B2438)
    embed.set_footer(text="hapus dengan /panggil-hapus id")
    await i.response.send_message(embed=embed, ephemeral=True)


@tree.command(name="panggil-hapus", description="Hapus jadwal sapaan berdasarkan ID")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def panggil_hapus(i: discord.Interaction, id: int):
    if not q("SELECT 1 FROM sapaan WHERE id=? AND guild_id=?", (id, i.guild_id), one=True):
        return await i.response.send_message("❌ ID tidak ditemukan.", ephemeral=True)
    q("DELETE FROM sapaan WHERE id=?", (id,))
    await i.response.send_message("🗑️ Jadwal sapaan dihapus.", ephemeral=True)


@tree.command(name="panggil-tes", description="Lihat pratinjau sapaan sekarang (hanya kamu yang lihat)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def panggil_tes(i: discord.Interaction, id: int):
    sp = q("SELECT * FROM sapaan WHERE id=? AND guild_id=?", (id, i.guild_id), one=True)
    if not sp:
        return await i.response.send_message("❌ ID tidak ditemukan.", ephemeral=True)
    await i.response.send_message(ephemeral=True, **sapaan_payload(i.guild, sp))


# ---------------------------------------------------------------- leaderboard online
def durasi(detik):
    menit = detik // 60
    jam, menit = divmod(menit, 60)
    hari, jam = divmod(jam, 24)
    if hari:
        return f"{hari} hari {jam} jam"
    if jam:
        return f"{jam} jam {menit} menit"
    return f"{menit} menit"


def online_rows(gid, periode, today=None):
    today = today or dt.datetime.now(TZ).date()
    if periode == "hari":
        mulai = today.isoformat()
    elif periode == "minggu":
        mulai = (today - dt.timedelta(days=6)).isoformat()
    else:
        mulai = "0000-00-00"
    return q("""SELECT user_id, SUM(detik) AS total FROM online_harian
                WHERE guild_id=? AND tanggal>=? GROUP BY user_id
                ORDER BY total DESC LIMIT 40""", (gid, mulai))


@tasks.loop(seconds=60)
async def hitung_online():
    """Tiap menit, semua member yang tidak offline ditambah 60 detik."""
    tanggal = dt.datetime.now(TZ).date().isoformat()
    data = [(g.id, m.id, tanggal, 60)
            for g in client.guilds for m in g.members
            if not m.bot and m.status != discord.Status.offline]
    if data:
        db.executemany("""INSERT INTO online_harian (guild_id, user_id, tanggal, detik) VALUES (?,?,?,?)
                          ON CONFLICT(guild_id, user_id, tanggal) DO UPDATE SET detik=detik+excluded.detik""", data)
        db.commit()


@hitung_online.before_loop
async def _tunggu_online():
    await client.wait_until_ready()


@hitung_online.error
async def _error_online(e):
    print("Hitung online error:", e)


JUDUL_LB = {"hari": "Online • Hari Ini", "minggu": "Online • 7 Hari Terakhir",
            "semua": "Online • Sepanjang Masa", "xp": "Level & XP"}


def embed_leaderboard(guild, jenis):
    embed = discord.Embed(title=f"🏆 Leaderboard {JUDUL_LB[jenis]}", color=0x57F287 if jenis != "xp" else 0xB084FF)
    if jenis == "xp":
        data = [(r["user_id"], r["xp"]) for r in q(
            "SELECT user_id, xp FROM members WHERE guild_id=? AND xp>0 ORDER BY xp DESC LIMIT 40", (guild.id,))]
        teks = lambda v: f"Level **{level_for(v)}** • {titik(v)} XP"
    else:
        data = [(r["user_id"], r["total"]) for r in online_rows(guild.id, jenis)]
        teks = lambda v: f"🟢 {durasi(v)}"
    baris = [(m, v) for uid, v in data if (m := guild.get_member(uid))][:10]
    if not baris:
        embed.description = ("Belum ada data. Waktu online dihitung tiap menit sejak bot menyala."
                             if jenis != "xp" else "Belum ada yang punya XP. Ayo ngobrol dulu!")
        return embed
    puncak = baris[0][1] or 1
    medali = ["🥇", "🥈", "🥉"]
    lines = [f"👑 Juara saat ini: {baris[0][0].mention}\n"]
    for n, (m, v) in enumerate(baris):
        isi = max(1, round(10 * v / puncak))
        lines.append(f"{medali[n] if n < 3 else f'`#{n + 1}`'} **{m.display_name}** • {teks(v)}\n"
                     f"{'▰' * isi}{'▱' * (10 - isi)}")
    embed.description = "\n".join(lines)
    embed.set_thumbnail(url=baris[0][0].display_avatar.url)
    if jenis != "xp":
        embed.set_footer(text="Dihitung tiap menit • status Invisible dianggap offline")
    return embed


# ---------------------------------------------------------------- render leaderboard & statistik (Pillow)
EMAS = (255, 209, 102, 255)
PERAK = (200, 206, 218, 255)
PERUNGGU = (205, 127, 50, 255)
HIJAU = (87, 242, 135, 255)
HIJAU_REDUP = (62, 130, 92, 255)
HARI_SINGKAT = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]


def singkat(detik):
    jam, menit = divmod(detik // 60, 60)
    if jam:
        return f"{jam}j {menit}m"
    return f"{menit}m" if menit else "0"


def _canvas(w, h, banner_h=170):
    kanvas = Image.new("RGBA", (w, h), (15, 12, 25, 255))
    gd = ImageDraw.Draw(kanvas)
    for y in range(h):  # gradasi vertikal halus
        t = y / h
        gd.line([(0, y), (w, y)], fill=(int(15 + 12 * t), int(12 + 6 * t), int(25 + 22 * t), 255))
    if os.path.exists(KARAKTER_FILE):
        ban = ImageOps.fit(Image.open(KARAKTER_FILE).convert("RGB"), (w, banner_h), centering=(0.5, 0.3))
        ban = ban.filter(ImageFilter.GaussianBlur(4)).convert("RGBA")
    else:
        ban = Image.new("RGBA", (w, banner_h), (40, 30, 70, 255))
    fade = Image.new("L", (w, banner_h))
    fd = ImageDraw.Draw(fade)
    for y in range(banner_h):  # banner memudar ke bawah
        fd.line([(0, y), (w, y)], fill=int(150 * (1 - y / banner_h)))
    kanvas.paste(ban, (0, 0), fade)
    return kanvas


def _panel(card, box, fill, radius=18):
    """Kotak transparan sungguhan (dicampur lewat lapisan terpisah)."""
    x0, y0, x1, y1 = box
    layer = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle((0, 0, x1 - x0 - 1, y1 - y0 - 1), radius=radius, fill=fill)
    card.alpha_composite(layer, (x0, y0))


def _center_text(d, cx, cy, teks, font, fill):
    bb = d.textbbox((0, 0), teks, font=font)
    d.text((cx - (bb[2] - bb[0]) / 2 - bb[0], cy - (bb[3] - bb[1]) / 2 - bb[1]), teks, font=font, fill=fill)


def _center_x(d, cx, y, teks, font, fill):
    d.text((cx - d.textlength(teks, font=font) / 2, y), teks, font=font, fill=fill)


def _crown(d, cx, y, warna):
    d.polygon([(cx - 34, y + 38), (cx - 34, y + 10), (cx - 17, y + 24), (cx, y),
               (cx + 17, y + 24), (cx + 34, y + 10), (cx + 34, y + 38)], fill=warna)


def render_leaderboard(item, judul, server, jenis):
    aksen = HIJAU if jenis != "xp" else UNGU
    W, n = 1000, len(item)
    H = 560 + max(0, n - 3) * 76 + 60 if n else 420
    card = _canvas(W, H)
    _panel(card, (60, 164, 940, 166), (255, 255, 255, 40), 1)
    d = ImageDraw.Draw(card)
    d.text((60, 34), "LEADERBOARD", font=_font(58, True), fill=PUTIH)
    d.text((62, 108), judul, font=_font(30, True), fill=aksen)
    f_srv = _font(26)
    nama_srv = _fit(d, server, f_srv, 360)
    d.text((940 - d.textlength(nama_srv, font=f_srv), 62), nama_srv, font=f_srv, fill=ABU)

    if n == 0:
        _center_text(d, W // 2, 250, "Belum ada data", _font(38, True), PUTIH)
        _center_text(d, W // 2, 305, "Waktu online dihitung tiap menit sejak bot menyala", _font(24), ABU)
        return _finish(card)

    # podium: (pusat x, atas kartu, lebar, ukuran avatar, warna)
    slot = [(500, 200, 280, 150, EMAS), (190, 250, 260, 110, PERAK), (810, 250, 260, 110, PERUNGGU)]
    for r in range(min(3, n)):
        cx, top, w, av, warna = slot[r]
        _panel(card, (cx - w // 2, top, cx + w // 2, 520), (255, 255, 255, 22), 24)
        _panel(card, (cx - w // 2 + 24, top, cx + w // 2 - 24, top + 5), warna, 3)
        ay = top + (62 if r == 0 else 35)
        _paste_avatar(card, item[r]["avatar"], cx - av // 2, ay, av, warna, 6)
        d = ImageDraw.Draw(card)
        if r == 0:
            _crown(d, cx, top + 14, warna)
        bx, by = cx + av // 2 - 18, ay + av - 18
        d.ellipse((bx, by, bx + 38, by + 38), fill=warna)
        _center_text(d, bx + 19, by + 19, str(r + 1), _font(22, True), (20, 16, 30, 255))
        f_n = _font(34 if r == 0 else 28, True)
        _center_text(d, cx, ay + av + (30 if r == 0 else 38), _fit(d, item[r]["nama"], f_n, w - 30), f_n, PUTIH)
        f_v = _font(26 if r == 0 else 22)
        _center_text(d, cx, ay + av + (70 if r == 0 else 76), _fit(d, item[r]["teks"], f_v, w - 30), f_v, aksen)

    puncak = max(it["nilai"] for it in item) or 1
    for k in range(3, n):
        y = 560 + (k - 3) * 76
        _panel(card, (60, y, 940, y + 66), (255, 255, 255, 20), 18)
        bx0, bw = 540, 150
        _panel(card, (bx0, y + 26, bx0 + bw, y + 40), (255, 255, 255, 40), 7)
        _paste_avatar(card, item[k]["avatar"], 135, y + 10, 46, (90, 85, 110, 255), 2)
        d = ImageDraw.Draw(card)
        _center_text(d, 100, y + 33, str(k + 1), _font(26, True), ABU)
        f_r = _font(26, True)
        d.text((200, y + 17), _fit(d, item[k]["nama"], f_r, 320), font=f_r, fill=PUTIH)
        isi = max(14, int(bw * item[k]["nilai"] / puncak))
        d.rounded_rectangle((bx0, y + 26, bx0 + isi, y + 40), radius=7, fill=aksen)
        f_t = _font(22)
        t = _fit(d, item[k]["teks"], f_t, 215)
        d.text((925 - d.textlength(t, font=f_t), y + 21), t, font=f_t, fill=ABU)

    d = ImageDraw.Draw(card)
    sekarang = dt.datetime.now(TZ).strftime("%d/%m/%Y %H:%M")
    _center_text(d, W // 2, H - 28, f"Diperbarui {sekarang} WIB  •  dihitung tiap menit", _font(20), (150, 145, 170, 255))
    return _finish(card)


def _tile(card, x, y, w, h, label, nilai):
    _panel(card, (x, y, x + w, y + h), (255, 255, 255, 24), 18)
    d = ImageDraw.Draw(card)
    d.text((x + 20, y + 14), label, font=_font(20), fill=ABU)
    f = _font(32, True)
    d.text((x + 20, y + 44), _fit(d, nilai, f, w - 40), font=f, fill=PUTIH)


def render_statistik(nama, avatar_bytes, s):
    W, H = 1000, 610
    card = _canvas(W, H, 240)
    _paste_avatar(card, avatar_bytes, 50, 45, 170, HIJAU, 6)
    d = ImageDraw.Draw(card)
    f_nama = _font(48, True)
    d.text((260, 48), _fit(d, nama, f_nama, 680), font=f_nama, fill=PUTIH)
    d.text((260, 112), f"Level {s['level']}  •  {titik(s['koin'])} koin  •  streak {s['streak']} hari",
           font=_font(26), fill=HIJAU)
    ro = f"#{s['rank_online']}" if s["rank_online"] else "-"
    d.text((260, 154), f"Peringkat online (7 hari): {ro}   |   Peringkat level: #{s['rank_level']}",
           font=_font(24), fill=ABU)

    tiles = [("Online hari ini", singkat(s["hari_ini"])), ("7 hari terakhir", singkat(s["minggu"])),
             ("Total online", singkat(s["total"])), ("Rata-rata / hari", singkat(s["minggu"] // 7))]
    for n, (lab, nilai) in enumerate(tiles):
        _tile(card, 50 + n * 230, 250, 210, 90, lab, nilai)

    d = ImageDraw.Draw(card)
    d.text((50, 366), "Online 7 hari terakhir", font=_font(26, True), fill=PUTIH)
    base, tinggi_maks = 555, 125
    maks = max(max(v for _, v, _ in s["seri"]), 1)
    slot_w, bar_w = 900 / 7, 70
    for n, (lab, v, hari_ini) in enumerate(s["seri"]):
        x = int(50 + n * slot_w + (slot_w - bar_w) / 2)
        h = max(6, int(tinggi_maks * v / maks)) if v else 6
        warna = HIJAU if hari_ini else HIJAU_REDUP
        if not v:
            warna = (60, 56, 80, 255)
        d.rounded_rectangle((x, base - h, x + bar_w, base), radius=10, fill=warna)
        _center_x(d, x + bar_w // 2, base - h - 28, singkat(v), _font(18), PUTIH if v else ABU)
        _center_x(d, x + bar_w // 2, base + 10, lab + (" •" if hari_ini else ""), _font(20), ABU)
    return _finish(card)


# ---------------------------------------------------------------- data & menu leaderboard
async def _avatars(members):
    async def ambil(m):
        try:
            return await m.display_avatar.replace(size=128, format="png").read()
        except discord.HTTPException:
            return None
    return await asyncio.gather(*(ambil(m) for m in members))


def kumpulkan(guild, jenis):
    if jenis == "xp":
        data = [(r["user_id"], r["xp"]) for r in q(
            "SELECT user_id, xp FROM members WHERE guild_id=? AND xp>0 ORDER BY xp DESC LIMIT 40", (guild.id,))]
        fmt = lambda v: f"Level {level_for(v)} • {titik(v)} XP"
    else:
        data = [(r["user_id"], r["total"]) for r in online_rows(guild.id, jenis)]
        fmt = durasi
    return [(m, v) for uid, v in data if (m := guild.get_member(uid))][:10], fmt


async def leaderboard_payload(guild, jenis):
    baris, fmt = kumpulkan(guild, jenis)
    if not HAS_PIL:
        return embed_leaderboard(guild, jenis), None, baris
    avatars = await _avatars([m for m, _ in baris])
    item = [{"nama": m.display_name, "nilai": v, "teks": fmt(v), "avatar": a}
            for (m, v), a in zip(baris, avatars)]
    png = await asyncio.to_thread(render_leaderboard, item, JUDUL_LB[jenis], guild.name, jenis)
    embed = discord.Embed(color=0x57F287 if jenis != "xp" else 0xB084FF,
                          description="👇 Pilih juara di menu bawah untuk melihat statistiknya.")
    embed.set_image(url="attachment://leaderboard.png")
    return embed, discord.File(io.BytesIO(png), filename="leaderboard.png"), baris


def data_statistik(member):
    gid, uid = member.guild.id, member.id
    today = dt.datetime.now(TZ).date()
    hari7 = [today - dt.timedelta(days=n) for n in range(6, -1, -1)]
    awal = hari7[0].isoformat()
    per_hari = {r["tanggal"]: r["detik"] for r in q(
        "SELECT tanggal, detik FROM online_harian WHERE guild_id=? AND user_id=? AND tanggal>=?", (gid, uid, awal))}
    seri = [(HARI_SINGKAT[d.weekday()], per_hari.get(d.isoformat(), 0), d == today) for d in hari7]
    minggu = sum(v for _, v, _ in seri)
    total = q("SELECT COALESCE(SUM(detik),0) AS t FROM online_harian WHERE guild_id=? AND user_id=?",
              (gid, uid), one=True)["t"]
    rank_online = q("""SELECT COUNT(*)+1 AS r FROM (SELECT user_id, SUM(detik) AS t FROM online_harian
                       WHERE guild_id=? AND tanggal>=? GROUP BY user_id HAVING t>?)""",
                    (gid, awal, minggu), one=True)["r"] if minggu else None
    row = get_member_row(gid, uid)
    rank_level = q("SELECT COUNT(*)+1 AS r FROM members WHERE guild_id=? AND xp>?", (gid, row["xp"]), one=True)["r"]
    return {"level": level_for(row["xp"]), "koin": row["coins"], "streak": row["streak"],
            "rank_online": rank_online, "rank_level": rank_level, "hari_ini": seri[-1][1],
            "minggu": minggu, "total": total, "seri": seri}


async def stats_payload(member):
    s = data_statistik(member)
    embed = discord.Embed(color=0x57F287)
    if not HAS_PIL:
        embed.title = f"📊 Statistik {member.display_name}"
        embed.description = (f"Level **{s['level']}** • 💰 {titik(s['koin'])} koin\n"
                             f"🟢 Hari ini **{durasi(s['hari_ini'])}** • 7 hari **{durasi(s['minggu'])}** "
                             f"• Total **{durasi(s['total'])}**")
        embed.set_thumbnail(url=member.display_avatar.url)
        return {"embed": embed}
    png = await asyncio.to_thread(render_statistik, member.display_name, await _avatar_bytes(member), s)
    embed.set_image(url="attachment://statistik.png")
    return {"embed": embed, "file": discord.File(io.BytesIO(png), filename="statistik.png")}


class LeaderboardView(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=300)
        self.guild = guild
        self.jenis = "hari"
        self.message = None

    def atur_juara(self, baris):
        if not baris:
            self.juara.options = [discord.SelectOption(label="Belum ada data", value="0")]
            self.juara.disabled = True
            return
        self.juara.disabled = False
        self.juara.options = [
            discord.SelectOption(label=f"#{n + 1} {m.display_name}"[:100], value=str(m.id),
                                 description=(durasi(v) if self.jenis != "xp" else f"{titik(v)} XP"))
            for n, (m, v) in enumerate(baris)]

    @discord.ui.select(placeholder="🔄 Ganti papan juara...", row=0, options=[
        discord.SelectOption(label="Online hari ini", value="hari", emoji="📅"),
        discord.SelectOption(label="Online 7 hari terakhir", value="minggu", emoji="🗓️"),
        discord.SelectOption(label="Online sepanjang masa", value="semua", emoji="🏅"),
        discord.SelectOption(label="Level & XP", value="xp", emoji="⭐"),
    ])
    async def periode(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.jenis = select.values[0]
        await interaction.response.defer()
        embed, file, baris = await leaderboard_payload(self.guild, self.jenis)
        self.atur_juara(baris)
        kw = {"attachments": [file]} if file else {}
        await interaction.edit_original_response(embed=embed, view=self, **kw)

    @discord.ui.select(placeholder="👤 Lihat statistik juara...", row=1,
                       options=[discord.SelectOption(label="Memuat...", value="0")])
    async def juara(self, interaction: discord.Interaction, select: discord.ui.Select):
        member = self.guild.get_member(int(select.values[0]))
        if member is None:
            return await interaction.response.send_message("Member tidak ditemukan.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(ephemeral=True, **await stats_payload(member))

    async def on_timeout(self):
        for c in self.children:
            c.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


@tree.command(name="leaderboard", description="Papan juara bergambar: online terlama, level, dan statistik juara")
@app_commands.guild_only()
async def leaderboard(i: discord.Interaction):
    await i.response.defer()
    view = LeaderboardView(i.guild)
    embed, file, baris = await leaderboard_payload(i.guild, "hari")
    view.atur_juara(baris)
    kw = {"file": file} if file else {}
    view.message = await i.followup.send(embed=embed, view=view, wait=True, **kw)


# ================================================================ FITUR VIP
@client.event
async def on_member_join(member):
    w = q("SELECT * FROM welcome WHERE guild_id=?", (member.guild.id,), one=True)
    if not w or member.bot:
        return
    if w["role_id"]:
        role = member.guild.get_role(w["role_id"])
        if role:
            try:
                await member.add_roles(role, reason="Role otomatis member baru")
            except discord.HTTPException as e:
                print(f"[{member.guild.name}] gagal memberi role otomatis: {e}")
    channel = member.guild.get_channel(w["channel_id"])
    if channel is None:
        return
    payload = await welcome_payload(member, member.guild.member_count)
    try:
        await channel.send(content=member.mention, **payload)
    except discord.HTTPException as e:
        print(f"[{member.guild.name}] gagal kirim kartu sambutan: {e}")


@client.event
async def on_message(message):
    if message.author.bot or message.guild is None:
        return
    gid, uid = message.guild.id, message.author.id
    now = time.time()
    row = get_member_row(gid, uid)
    if now - row["last_msg"] < XP_COOLDOWN:
        return
    xp_baru = row["xp"] + random.randint(15, 25)
    koin_baru = row["coins"] + random.randint(2, 5)
    lv_lama, lv_baru = level_for(row["xp"]), level_for(xp_baru)
    bonus = 50 * lv_baru if lv_baru > lv_lama else 0
    q("UPDATE members SET xp=?, coins=?, last_msg=? WHERE guild_id=? AND user_id=?",
      (xp_baru, koin_baru + bonus, now, gid, uid))
    if not bonus:
        return
    embed = discord.Embed(title="⬆️ Naik Level!", color=0xB084FF,
                          description=f"{message.author.mention} sekarang **Level {lv_baru}**\n"
                                      f"🎁 Hadiah **{titik(bonus)} koin**")
    embed.set_thumbnail(url=message.author.display_avatar.url)
    try:
        await message.channel.send(embed=embed)
    except discord.HTTPException:
        pass
    for r in q("SELECT role_id FROM level_roles WHERE guild_id=? AND level<=?", (gid, lv_baru)):
        role = message.guild.get_role(r["role_id"])
        if role and role not in message.author.roles:
            try:
                await message.author.add_roles(role, reason=f"Hadiah level {lv_baru}")
            except discord.HTTPException as e:
                print(f"[{message.guild.name}] gagal memberi role level: {e}")


@tree.command(name="welcome", description="Atur kartu sambutan member baru dan role otomatis")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
@app_commands.describe(channel="Channel tempat kartu sambutan dikirim",
                       role="Role otomatis untuk member baru (opsional)")
async def welcome(i: discord.Interaction, channel: discord.TextChannel, role: discord.Role | None = None):
    q("""INSERT INTO welcome (guild_id, channel_id, role_id) VALUES (?,?,?)
         ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id, role_id=excluded.role_id""",
      (i.guild_id, channel.id, role.id if role else None))
    note = ""
    if role and role >= i.guild.me.top_role:
        note = "\n⚠️ Role itu lebih tinggi dari role bot, jadi bot tidak bisa memberikannya. Naikkan role bot di Pengaturan Server."
    await i.response.send_message(
        f"✅ Kartu sambutan akan dikirim ke {channel.mention}"
        f"{' dan member baru otomatis dapat ' + role.mention if role else ''}.{note}", ephemeral=True)


@tree.command(name="welcome-tes", description="Lihat pratinjau kartu sambutan (hanya kamu yang lihat)")
@app_commands.guild_only()
async def welcome_tes(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    payload = await welcome_payload(i.user, i.guild.member_count)
    await i.followup.send(ephemeral=True, **payload)


@tree.command(name="profil", description="Lihat kartu profil: level, XP, peringkat, dan koin")
@app_commands.guild_only()
@app_commands.describe(user="Orang lain (kosongkan untuk dirimu)")
async def profil(i: discord.Interaction, user: discord.Member | None = None):
    await i.response.defer()
    await i.followup.send(**await profile_payload(user or i.user))


@tree.command(name="top", description="Papan peringkat 10 member paling aktif")
@app_commands.guild_only()
async def top(i: discord.Interaction):
    rows = q("SELECT user_id, xp FROM members WHERE guild_id=? AND xp>0 ORDER BY xp DESC LIMIT 10", (i.guild_id,))
    if not rows:
        return await i.response.send_message("Belum ada yang punya XP. Ayo ngobrol dulu!", ephemeral=True)
    medali = ["🥇", "🥈", "🥉"]
    lines = [f"{medali[n] if n < 3 else f'`#{n + 1}`'} <@{r['user_id']}> • Level **{level_for(r['xp'])}** • {titik(r['xp'])} XP"
             for n, r in enumerate(rows)]
    embed = discord.Embed(title="🏆 Papan Peringkat", description="\n".join(lines), color=0xB084FF)
    await i.response.send_message(embed=embed)


@tree.command(name="daily", description="Ambil koin harian (makin lama beruntun, makin banyak)")
@app_commands.guild_only()
async def daily(i: discord.Interaction):
    row = get_member_row(i.guild_id, i.user.id)
    today = dt.datetime.now(TZ).date()
    if row["last_daily"] == today.isoformat():
        return await i.response.send_message("⏳ Koin harianmu sudah diambil. Kembali lagi besok ya!", ephemeral=True)
    kemarin = (today - dt.timedelta(days=1)).isoformat()
    streak = row["streak"] + 1 if row["last_daily"] == kemarin else 1
    hadiah = 100 + min(streak, 7) * 20
    q("UPDATE members SET coins=coins+?, last_daily=?, streak=? WHERE guild_id=? AND user_id=?",
      (hadiah, today.isoformat(), streak, i.guild_id, i.user.id))
    embed = discord.Embed(title="💰 Koin Harian", color=0xFFD166,
                          description=f"+**{titik(hadiah)} koin** untuk {i.user.mention}\n"
                                      f"🔥 Beruntun **{streak} hari**\n"
                                      f"Saldo: **{titik(row['coins'] + hadiah)} koin**")
    await i.response.send_message(embed=embed)


@tree.command(name="toko", description="Lihat role yang dijual di toko")
@app_commands.guild_only()
async def toko(i: discord.Interaction):
    rows = q("SELECT * FROM shop WHERE guild_id=? ORDER BY harga", (i.guild_id,))
    if not rows:
        return await i.response.send_message("Toko masih kosong. Admin bisa mengisinya dengan `/toko-tambah`.", ephemeral=True)
    lines = [f"<@&{r['role_id']}> • 💰 **{titik(r['harga'])}** koin" for r in rows]
    embed = discord.Embed(title="🛒 Toko Role", description="\n".join(lines), color=0xFFD166)
    embed.set_footer(text="Beli dengan /beli • Dapat koin dari ngobrol dan /daily")
    await i.response.send_message(embed=embed)


@tree.command(name="toko-tambah", description="Tambah role ke toko (admin)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
@app_commands.describe(role="Role yang dijual (misalnya VIP)", harga="Harga dalam koin")
async def toko_tambah(i: discord.Interaction, role: discord.Role, harga: app_commands.Range[int, 1, 10_000_000]):
    q("""INSERT INTO shop (guild_id, role_id, harga) VALUES (?,?,?)
         ON CONFLICT(guild_id, role_id) DO UPDATE SET harga=excluded.harga""", (i.guild_id, role.id, harga))
    note = "\n⚠️ Role itu lebih tinggi dari role bot, jadi belum bisa dibeli. Naikkan role bot dulu." \
        if role >= i.guild.me.top_role else ""
    await i.response.send_message(f"✅ {role.mention} dijual seharga **{titik(harga)} koin**.{note}", ephemeral=True)


@tree.command(name="toko-hapus", description="Hapus role dari toko (admin)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def toko_hapus(i: discord.Interaction, role: discord.Role):
    q("DELETE FROM shop WHERE guild_id=? AND role_id=?", (i.guild_id, role.id))
    await i.response.send_message(f"🗑️ {role.mention} dihapus dari toko.", ephemeral=True)


@tree.command(name="beli", description="Beli role dari toko pakai koin")
@app_commands.guild_only()
@app_commands.describe(role="Role yang mau dibeli (lihat /toko)")
async def beli(i: discord.Interaction, role: discord.Role):
    item = q("SELECT * FROM shop WHERE guild_id=? AND role_id=?", (i.guild_id, role.id), one=True)
    if not item:
        return await i.response.send_message("❌ Role itu tidak dijual. Lihat `/toko`.", ephemeral=True)
    if role in i.user.roles:
        return await i.response.send_message("Kamu sudah punya role itu. 😎", ephemeral=True)
    row = get_member_row(i.guild_id, i.user.id)
    if row["coins"] < item["harga"]:
        return await i.response.send_message(
            f"💸 Koinmu kurang ({titik(row['coins'])} / {titik(item['harga'])}).", ephemeral=True)
    try:
        await i.user.add_roles(role, reason="Beli di toko")
    except discord.HTTPException:
        return await i.response.send_message(
            "❌ Bot tidak bisa memberi role itu. Pastikan bot punya izin Manage Roles dan rolenya "
            "berada di atas role yang dijual.", ephemeral=True)
    q("UPDATE members SET coins=coins-? WHERE guild_id=? AND user_id=?", (item["harga"], i.guild_id, i.user.id))
    embed = discord.Embed(title="✨ Pembelian Berhasil", color=0xB084FF,
                          description=f"{i.user.mention} sekarang punya {role.mention}!\n"
                                      f"Sisa koin: **{titik(row['coins'] - item['harga'])}**")
    await i.response.send_message(embed=embed)


@tree.command(name="hadiah-level", description="Atur role hadiah untuk level tertentu (admin)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
@app_commands.describe(level="Level yang memberi role", role="Role hadiahnya")
async def hadiah_level(i: discord.Interaction, level: app_commands.Range[int, 1, 200], role: discord.Role):
    q("""INSERT INTO level_roles (guild_id, level, role_id) VALUES (?,?,?)
         ON CONFLICT(guild_id, level) DO UPDATE SET role_id=excluded.role_id""", (i.guild_id, level, role.id))
    await i.response.send_message(f"✅ Level **{level}** akan memberi {role.mention}.", ephemeral=True)


@tree.command(name="koin-beri", description="Tambah atau kurangi koin member (admin, untuk tes/hadiah)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def koin_beri(i: discord.Interaction, user: discord.Member,
                    jumlah: app_commands.Range[int, -1_000_000, 1_000_000]):
    get_member_row(i.guild_id, user.id)
    q("UPDATE members SET coins=MAX(0, coins+?) WHERE guild_id=? AND user_id=?", (jumlah, i.guild_id, user.id))
    await i.response.send_message(f"✅ Koin {user.mention} diubah {jumlah:+,}.".replace(",", "."), ephemeral=True)


@tree.command(name="bantuan", description="Lihat semua fitur bot")
async def bantuan(i: discord.Interaction):
    embed = discord.Embed(title="✨ Fitur Bot", color=0xB084FF)
    embed.add_field(name="🎂 Pengingat", inline=False,
                    value="`/ultah` `/daftar` `/tambah` `/hapus` `/tes` • `/setup` untuk channel dan jam")
    embed.add_field(name="💬 Karakter", inline=False,
                    value="`/panggil` `/panggil-daftar` `/panggil-hapus` `/panggil-tes`")
    embed.add_field(name="⭐ Level & Koin", inline=False,
                    value="`/profil` `/top` `/daily` • XP otomatis dari ngobrol\n🏆 `/leaderboard` • menu juara: online terlama dan level")
    embed.add_field(name="🛒 Toko & VIP", inline=False,
                    value="`/toko` `/beli` • admin: `/toko-tambah` `/toko-hapus` `/hadiah-level` `/koin-beri`")
    embed.add_field(name="🎵 Musik", inline=False,
                    value="`/putar` `/youtube` `/spotify` `/antrean` `/sekarang` `/lewati` `/jeda` `/lanjut` `/volume` `/ulang` `/acak` `/berhenti`")
    embed.add_field(name="👋 Sambutan", inline=False,
                    value="`/welcome` `/welcome-tes` • kartu bergambar untuk member baru")
    await i.response.send_message(embed=embed, ephemeral=True)


# ================================================================ MUSIK (YouTube + Spotify)
RE_SPOTIFY = re.compile(r"open\.spotify\.com/(?:intl-[a-z]+/)?(track|album|playlist)/([A-Za-z0-9]+)")
RE_URL = re.compile(r"^https?://", re.I)
SPOTIFY_ID = (os.getenv("SPOTIFY_CLIENT_ID") or "").strip()
SPOTIFY_SECRET = (os.getenv("SPOTIFY_CLIENT_SECRET") or "").strip()
MAKS_ANTREAN = 100
MAKS_PLAYLIST = 50
FFMPEG_OPTS = {"before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
               "options": "-vn -loglevel error"}
WARNA_MUSIK = 0xB084FF
pemutar_aktif = {}
MUSIK_DIR = os.path.join(BASE_DIR, "cache_musik")
FORMAT_YT = "bestaudio/best[height<=360]/best"
os.makedirs(MUSIK_DIR, exist_ok=True)
for _f in os.listdir(MUSIK_DIR):  # sisa unduhan dari sesi sebelumnya
    try:
        os.remove(os.path.join(MUSIK_DIR, _f))
    except OSError:
        pass


def _hapus_file(lagu):
    if lagu.file:
        try:
            os.remove(lagu.file)
        except OSError:
            pass  # kalau masih terpakai, dibersihkan saat bot dijalankan lagi
        lagu.file = None


def mmss(detik):
    if not detik:
        return "?"
    jam, sisa = divmod(int(detik), 3600)
    menit, dtk = divmod(sisa, 60)
    return f"{jam}:{menit:02d}:{dtk:02d}" if jam else f"{menit}:{dtk:02d}"


def ringkas_ffmpeg(teks):
    teks = re.sub(r"https?://\S+", "<url>", teks)
    baris = [b.strip() for b in teks.splitlines() if b.strip()]
    penting = [b for b in baris if re.search(r"error|forbidden|denied|invalid|not found|failed|server returned|http", b, re.I)]
    return "\n".join((penting or baris)[-4:])[-400:] or "FFmpeg tidak memberi pesan error"


PESAN_DAVEY = ("⚠️ Suara bot akan senyap: **davey {v}** belum cocok dengan discord.py 2.7.1, jadi pendengar "
               "tidak bisa membuka suaranya. Di terminal jalankan:\n"
               "```python -m pip install \"davey>=0.1.7,<0.2\"```\n"
               "lalu matikan dan jalankan lagi bot-nya.")


def davey_bermasalah():
    """Kembalikan versi davey jika kombinasinya diketahui membuat suara senyap, selain itu None."""
    if os.getenv("LEWATI_CEK_DAVEY") == "1":
        return None
    try:
        from importlib.metadata import version
        dv = version("davey")
        mayor, minor = (int(x) for x in dv.split(".")[:2])
    except Exception:
        return None
    vi = discord.version_info
    if (mayor, minor) >= (0, 2) and (vi.major, vi.minor, vi.micro) <= (2, 7, 1):
        return dv
    return None


def versi_voice():
    try:
        import davey
        dv = getattr(davey, "__version__", "terpasang")
    except ImportError:
        dv = "TIDAK ADA"
    return f"discord.py {discord.__version__} | davey {dv}"


def ringkas_error(e):
    teks = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
    return teks[:300] or e.__class__.__name__


class Lagu:
    def __init__(self, judul, url=None, cari=None, artis=None, durasi=None, thumb=None,
                 pemohon=None, sumber="youtube"):
        self.judul, self.url, self.cari, self.artis = judul, url, cari, artis
        self.durasi, self.thumb, self.pemohon, self.sumber = durasi, thumb, pemohon, sumber
        self.ua = None
        self.peringatan = []
        self.cadangan = None
        self.file = None
        self.pilihan = "otomatis"  # otomatis | youtube | soundcloud

    @property
    def tampil(self):
        return f"{self.artis} - {self.judul}" if self.artis else self.judul


# ---------------------------------------------------------------- YouTube (yt-dlp)
class _YLog:
    """Tangkap peringatan/error yt-dlp supaya bisa ditampilkan (bukan disembunyikan)."""
    def __init__(self):
        self.pesan = []

    def _simpan(self, m):
        self.pesan.append(re.sub(r"\x1b\[[0-9;]*m", "", str(m)))

    def debug(self, m):
        pass

    def info(self, m):
        pass

    warning = error = _simpan


def _ydl_info(target, flat=False, playlist=False, klien=None):
    ylog = _YLog()
    opts = {"format": "bestaudio/best[height<=360]/best", "quiet": True, "no_warnings": False, "logger": ylog,
            "skip_download": True, "noplaylist": not playlist}
    if klien:
        opts["extractor_args"] = {"youtube": {"player_client": [klien]}}
    if flat:
        opts["extract_flat"] = "in_playlist"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
    if isinstance(info, dict):
        info["_peringatan"] = ylog.pesan
    return info


def _thumb(e):
    return e.get("thumbnail") or ((e.get("thumbnails") or [{}])[-1].get("url"))


# Urutan klien YouTube yang dicoba. None = pilihan bawaan yt-dlp. Bisa diganti lewat .env:
# YT_CLIENTS=web_safari,tv
KLIEN_YT = [k.strip() or None for k in os.getenv("YT_CLIENTS", "").split(",") if k.strip()] \
    or [None, "web_safari", "tv", "web_embedded"]
_klien_ok = [None]  # klien yang terakhir berhasil, dicoba lebih dulu


def _path_hasil(info):
    rd = info.get("requested_downloads") or []
    if rd and rd[0].get("filepath"):
        return rd[0]["filepath"]
    return None


def _ydl_unduh(target, klien=None):
    """Unduh audio ke file sementara lewat yt-dlp (pengunduhnya sendiri yang menangani aturan YouTube)."""
    ylog = _YLog()
    opts = {"format": FORMAT_YT, "quiet": True, "no_warnings": False, "logger": ylog, "noplaylist": True,
            "outtmpl": os.path.join(MUSIK_DIR, "%(id)s.%(ext)s"), "overwrites": True,
            "max_filesize": 80 * 1024 * 1024, "retries": 3, "fragment_retries": 3}
    if klien:
        opts["extractor_args"] = {"youtube": {"player_client": [klien]}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=True)
        if info and "entries" in info:
            info = next((e for e in info["entries"] if e), None)
        if not info:
            raise ValueError("Tidak ada hasil.")
        path = _path_hasil(info) or ydl.prepare_filename(info)
    if not path or not os.path.exists(path):
        raise ValueError("File audio tidak berhasil diunduh (ukuran terlalu besar atau format ditolak).")
    return info, path, ylog.pesan


def _isi_lagu(lagu, info, path):
    lagu.file = path
    lagu.url = info.get("webpage_url") or lagu.url
    lagu.thumb = lagu.thumb or info.get("thumbnail")
    lagu.durasi = lagu.durasi or info.get("duration")


async def siapkan(lagu):
    """Unduh lagu ke file sementara dan kembalikan lokasinya (atau pakai file yang sudah ada)."""
    if lagu.file and os.path.exists(lagu.file):
        return lagu.file
    target = lagu.url or f"ytsearch1:{lagu.cari}"
    langsung = bool(lagu.url) and not re.search(r"youtube\.com|youtu\.be", lagu.url)  # mis. link SoundCloud
    urutan = [None] if langsung else (list(KLIEN_YT) if lagu.pilihan != "soundcloud" else [])
    if _klien_ok[0] in urutan:
        urutan.remove(_klien_ok[0])
        urutan.insert(0, _klien_ok[0])
    catatan = []
    for klien in urutan:
        nama = klien or "bawaan"
        try:
            info, path, peringatan = await asyncio.to_thread(_ydl_unduh, target, klien)
        except Exception as e:
            catatan.append(f"[{nama}] {ringkas_error(e)}")
            print(f"Unduhan gagal (klien: {nama}): {ringkas_error(e)[:250]}")
            continue
        _klien_ok[0] = klien
        _isi_lagu(lagu, info, path)
        lagu.peringatan = catatan
        print(f"Lagu siap lewat klien: {nama} -> {os.path.basename(path)}")
        return path
    if langsung or lagu.pilihan == "youtube":
        lagu.peringatan = catatan
        for w in catatan:
            print("yt-dlp:", w[:300])
        raise ValueError("Sumbernya menolak semua cara yang dicoba. Coba sumber lain "
                         "(pilihan `sumber` di /putar) atau lagu lain.")
    # SoundCloud: cadangan, atau pilihan langsung (tidak memakai PO Token YouTube)
    kueri = re.sub(r"\s+audio$", "", lagu.cari or lagu.tampil).strip()
    try:
        info, path, _ = await asyncio.to_thread(_ydl_unduh, f"scsearch1:{kueri}", None)
        _isi_lagu(lagu, info, path)
        lagu.cadangan = "SoundCloud"
        lagu.peringatan = catatan
        print("Memakai SoundCloud" + ("" if lagu.pilihan == "soundcloud" else " (YouTube gagal semua)") + ".")
        return path
    except Exception as e:
        catatan.append(f"[soundcloud] {ringkas_error(e)}")
    lagu.peringatan = catatan
    for w in catatan:
        print("yt-dlp:", w[:300])
    raise ValueError("YouTube dan SoundCloud sama-sama menolak. Pastikan yt-dlp dan Deno terbaru, "
                     "lalu coba lagi atau pilih lagu lain.")


# ---------------------------------------------------------------- Spotify (hanya baca info lagu)
_sp = {"token": None, "exp": 0.0}


def _trk(t):
    artis = t["artists"][0]["name"] if t.get("artists") else ""
    return (t["name"], artis, (t.get("duration_ms") or 0) // 1000)


def _parse_playlist(data):
    hasil = []
    for x in data.get("items", []):
        t = x.get("item") or x.get("track")  # nama field berubah sejak Feb 2026
        if t and t.get("name"):
            hasil.append(_trk(t))
    return hasil


async def _spotify_token(sesi):
    if _sp["token"] and time.time() < _sp["exp"] - 30:
        return _sp["token"]
    async with sesi.post("https://accounts.spotify.com/api/token", data={"grant_type": "client_credentials"},
                         auth=aiohttp.BasicAuth(SPOTIFY_ID, SPOTIFY_SECRET)) as r:
        if r.status != 200:
            raise ValueError("Client ID/Secret Spotify di .env salah atau ditolak Spotify.")
        j = await r.json()
    _sp.update(token=j["access_token"], exp=time.time() + j["expires_in"])
    return _sp["token"]


async def spotify_lagu(jenis, sid):
    """Kembalikan ([(judul, artis, durasi_detik)], nama_koleksi)."""
    async with aiohttp.ClientSession() as sesi:
        header = {"Authorization": f"Bearer {await _spotify_token(sesi)}"}

        async def ambil(path, **params):
            async with sesi.get(f"https://api.spotify.com/v1/{path}", headers=header, params=params) as r:
                if r.status in (401, 403, 404):
                    raise ValueError("Spotify menolak akses ke link itu (ada batasan API Spotify untuk "
                                     "aplikasi baru). Coba link lagu atau ketik judulnya saja.")
                r.raise_for_status()
                return await r.json()

        if jenis == "track":
            return [_trk(await ambil(f"tracks/{sid}"))], None
        if jenis == "album":
            a = await ambil(f"albums/{sid}")
            return [_trk(t) for t in a["tracks"]["items"]][:MAKS_PLAYLIST], a["name"]
        try:
            data = await ambil(f"playlists/{sid}/items", limit=MAKS_PLAYLIST)
        except ValueError:
            data = await ambil(f"playlists/{sid}/tracks", limit=MAKS_PLAYLIST)
        return _parse_playlist(data)[:MAKS_PLAYLIST], "Playlist Spotify"


async def spotify_oembed(url):
    """Cadangan tanpa kunci API: hanya judul lagu, tanpa nama artis."""
    async with aiohttp.ClientSession() as sesi:
        async with sesi.get("https://open.spotify.com/oembed", params={"url": url}) as r:
            if r.status != 200:
                raise ValueError("Link Spotify tidak terbaca. Isi SPOTIFY_CLIENT_ID dan "
                                 "SPOTIFY_CLIENT_SECRET di .env, atau ketik judul lagunya.")
            j = await r.json()
    return [(j["title"], "", 0)]


# ---------------------------------------------------------------- pencarian
async def cari_lagu(kueri, pemohon):
    """Ubah teks/link jadi daftar Lagu. Kembalikan (daftar, nama_koleksi_atau_None)."""
    kueri = kueri.strip()
    m = RE_SPOTIFY.search(kueri)
    if m:
        jenis, sid = m.groups()
        if SPOTIFY_ID and SPOTIFY_SECRET:
            daftar, nama = await spotify_lagu(jenis, sid)
        elif jenis == "track":
            daftar, nama = await spotify_oembed(kueri), None
        else:
            raise ValueError("Album/playlist Spotify butuh SPOTIFY_CLIENT_ID dan SPOTIFY_CLIENT_SECRET di .env.")
        if not daftar:
            raise ValueError("Tidak ada lagu yang bisa dibaca dari link Spotify itu.")
        return [Lagu(j, cari=(f"{a} - {j}" if a else j) + " audio", artis=a or None, durasi=d or None,
                     pemohon=pemohon, sumber="spotify") for j, a, d in daftar], nama

    if RE_URL.match(kueri):
        playlist = "youtube.com/playlist" in kueri or "/sets/" in kueri
        info = await asyncio.to_thread(_ydl_info, kueri, True, playlist)
        if info.get("entries"):
            lagu = [Lagu(e.get("title") or "Tanpa judul", url=e.get("url") or e.get("webpage_url"),
                         durasi=e.get("duration"), thumb=_thumb(e), pemohon=pemohon)
                    for e in info["entries"][:MAKS_PLAYLIST] if e]
            return lagu, info.get("title")
        return [Lagu(info.get("title") or "Tanpa judul", url=info.get("webpage_url") or kueri,
                     durasi=info.get("duration"), thumb=_thumb(info), pemohon=pemohon)], None

    info = await asyncio.to_thread(_ydl_info, f"ytsearch1:{kueri}", True, False)
    hasil = [e for e in (info.get("entries") or []) if e]
    if not hasil:
        raise ValueError("Tidak ada hasil untuk pencarian itu.")
    e = hasil[0]
    return [Lagu(e.get("title") or kueri, url=e.get("url") or e.get("webpage_url"),
                 durasi=e.get("duration"), thumb=_thumb(e), pemohon=pemohon)], None


# ---------------------------------------------------------------- pemutar per server
def embed_np(p, lagu):
    embed = discord.Embed(title="🎶 Sedang Diputar", color=WARNA_MUSIK,
                          description=f"### [{lagu.tampil}]({lagu.url})" if lagu.url else f"### {lagu.tampil}")
    embed.add_field(name="⏱️ Durasi", value=mmss(lagu.durasi))
    embed.add_field(name="🙋 Diminta oleh", value=lagu.pemohon.mention if lagu.pemohon else "-")
    embed.add_field(name="🔊 Volume", value=f"{int(p.volume * 100)}%")
    if lagu.thumb:
        embed.set_thumbnail(url=lagu.thumb)
    info = [f"Antrean: {len(p.daftar)} lagu"]
    if p.ulang:
        info.append("🔁 ulang aktif")
    if lagu.sumber == "spotify":
        info.append("dari Spotify, diputar lewat YouTube")
    if lagu.cadangan:
        info.append(f"diputar lewat {lagu.cadangan} (versi bisa berbeda)")
    embed.set_footer(text=" • ".join(info))
    return embed


class KontrolView(discord.ui.View):
    def __init__(self, pemutar):
        super().__init__(timeout=None)
        self.p = pemutar

    async def _cek(self, i):
        vc = i.guild.voice_client
        if not vc or not i.user.voice or i.user.voice.channel != vc.channel:
            await i.response.send_message("Masuk ke voice channel yang sama dengan bot dulu ya.", ephemeral=True)
            return None
        return vc

    @discord.ui.button(emoji="⏯️", label="Jeda / Lanjut", style=discord.ButtonStyle.secondary)
    async def tombol_jeda(self, i: discord.Interaction, button: discord.ui.Button):
        vc = await self._cek(i)
        if vc:
            if vc.is_paused():
                vc.resume()
                await i.response.send_message("▶️ Dilanjutkan.", ephemeral=True)
            else:
                vc.pause()
                await i.response.send_message("⏸️ Dijeda.", ephemeral=True)

    @discord.ui.button(emoji="⏭️", label="Lewati", style=discord.ButtonStyle.primary)
    async def tombol_lewati(self, i: discord.Interaction, button: discord.ui.Button):
        vc = await self._cek(i)
        if vc:
            self.p.dilewati = True
            vc.stop()
            await i.response.send_message("⏭️ Dilewati.", ephemeral=True)

    @discord.ui.button(emoji="🔁", label="Ulang", style=discord.ButtonStyle.secondary)
    async def tombol_ulang(self, i: discord.Interaction, button: discord.ui.Button):
        if await self._cek(i):
            self.p.ulang = not self.p.ulang
            await i.response.send_message(f"🔁 Ulang lagu: **{'aktif' if self.p.ulang else 'mati'}**.", ephemeral=True)

    @discord.ui.button(emoji="⏹️", label="Berhenti", style=discord.ButtonStyle.danger)
    async def tombol_berhenti(self, i: discord.Interaction, button: discord.ui.Button):
        if await self._cek(i):
            await i.response.send_message("⏹️ Berhenti dan keluar dari voice.", ephemeral=True)
            await self.p.hentikan()


class Pemutar:
    def __init__(self, guild, channel):
        self.guild, self.channel = guild, channel
        self.daftar = collections.deque()
        self.saat_ini = None
        self.volume = 0.5
        self.ulang = False
        self.dilewati = False
        self.pesan_np = None
        self.loop = asyncio.get_running_loop()
        self.selesai = asyncio.Event()
        self.ada = asyncio.Event()
        self.tugas = asyncio.create_task(self._jalan())

    def tambah(self, daftar_lagu):
        self.daftar.extend(daftar_lagu)
        self.ada.set()

    async def _kirim(self, *a, **kw):
        try:
            return await self.channel.send(*a, **kw)
        except discord.HTTPException:
            return None

    def _selesai(self, error):
        if error:
            print("Pemutar error:", error)
        self.loop.call_soon_threadsafe(self.selesai.set)

    async def _jalan(self):
        try:
            while True:
                self.selesai.clear()
                if not self.daftar:
                    self.ada.clear()
                    try:
                        await asyncio.wait_for(self.ada.wait(), timeout=300)
                    except asyncio.TimeoutError:
                        await self._kirim("👋 Antrean kosong terlalu lama, aku keluar dari voice.")
                        break
                    continue
                lagu = self.daftar.popleft()
                vc = self.guild.voice_client
                if vc is None or not vc.is_connected():
                    break
                err = tempfile.TemporaryFile()
                try:
                    stream = await siapkan(lagu)
                    opsi = dict(FFMPEG_OPTS) if str(stream).startswith("http") else {"options": FFMPEG_OPTS["options"]}
                    sumber = discord.PCMVolumeTransformer(
                        discord.FFmpegPCMAudio(stream, stderr=err, **opsi), volume=self.volume)
                except Exception as e:
                    pesan = ringkas_error(e)
                    if "ffmpeg" in pesan.lower():
                        pesan = "FFmpeg belum terpasang atau tidak ada di PATH."
                    detail = "\n".join(w[:170] for w in lagu.peringatan[-6:])
                    await self._kirim(f"⚠️ Gagal memutar **{lagu.tampil}**: {pesan}"
                                      + (f"\n```{detail}```" if detail else ""))
                    err.close()
                    continue
                self.saat_ini = lagu
                self.dilewati = False
                mulai = time.monotonic()
                vc.play(sumber, after=self._selesai)
                if self.pesan_np:
                    try:
                        await self.pesan_np.edit(view=None)
                    except discord.HTTPException:
                        pass
                self.pesan_np = await self._kirim(embed=embed_np(self, lagu), view=KontrolView(self))
                await self.selesai.wait()
                lama = time.monotonic() - mulai
                err.seek(0)
                log_ffmpeg = err.read().decode("utf-8", "ignore").strip()[-1500:]
                err.close()
                if log_ffmpeg:
                    print("FFmpeg:", ringkas_ffmpeg(log_ffmpeg))
                gagal_cepat = lama < 8 and not self.dilewati and (lagu.durasi or 99) > 15
                if gagal_cepat:
                    catatan = ""
                    for w in lagu.peringatan:
                        if re.search(r"javascript|runtime|po token|sign in|bot|forbidden", w, re.I):
                            catatan = f"\n**Catatan yt-dlp:** `{w[:250]}`"
                            break
                    await self._kirim(f"⚠️ **{lagu.tampil}** berhenti setelah {lama:.0f} detik, kemungkinan "
                                      f"stream ditolak.\n```{ringkas_ffmpeg(log_ffmpeg)}```{catatan}")
                if self.ulang and not gagal_cepat:
                    self.daftar.appendleft(lagu)
                else:
                    _hapus_file(lagu)
                self.saat_ini = None
        finally:
            await self.hentikan()

    async def hentikan(self):
        self.daftar.clear()
        if self.saat_ini:
            _hapus_file(self.saat_ini)
        pemutar_aktif.pop(self.guild.id, None)
        if self.pesan_np:
            try:
                await self.pesan_np.edit(view=None)
            except discord.HTTPException:
                pass
            self.pesan_np = None
        vc = self.guild.voice_client
        if vc:
            try:
                vc.stop()
                await vc.disconnect()
            except Exception:
                pass
        if self.tugas is not asyncio.current_task():
            self.tugas.cancel()


@client.event
async def on_voice_state_update(member, before, after):
    p = pemutar_aktif.get(member.guild.id)
    if p is None:
        return
    if member.id == client.user.id and after.channel is None:  # bot dikeluarkan dari voice
        await p.hentikan()
        return
    vc = member.guild.voice_client
    if vc and vc.channel and before.channel == vc.channel and all(m.bot for m in vc.channel.members):
        await asyncio.sleep(60)
        vc = member.guild.voice_client
        if vc and vc.channel and all(m.bot for m in vc.channel.members):
            await p._kirim("👋 Tidak ada pendengar, aku keluar dari voice.")
            await p.hentikan()


# ---------------------------------------------------------------- perintah musik
async def _perlu_pemutar(i):
    p = pemutar_aktif.get(i.guild_id)
    vc = i.guild.voice_client
    if not p or not vc:
        await i.response.send_message("Tidak ada lagu yang sedang diputar.", ephemeral=True)
        return None
    if not i.user.voice or i.user.voice.channel != vc.channel:
        await i.response.send_message("Masuk ke voice channel yang sama dengan bot dulu ya.", ephemeral=True)
        return None
    return p


SUMBER_PILIHAN = [
    app_commands.Choice(name="Otomatis (YouTube, lalu SoundCloud)", value="otomatis"),
    app_commands.Choice(name="Hanya YouTube", value="youtube"),
    app_commands.Choice(name="Hanya SoundCloud", value="soundcloud"),
]


async def _mulai_putar(i, cari, sumber="otomatis", wajib=None):
    if not HAS_YTDLP:
        return await i.response.send_message(
            "❌ Fitur musik belum aktif. Di terminal jalankan: `python -m pip install -U yt-dlp[default]`", ephemeral=True)
    if wajib == "spotify" and not RE_SPOTIFY.search(cari):
        return await i.response.send_message(
            "❌ Tempel link Spotify, misalnya `https://open.spotify.com/track/...` (lagu, album, atau playlist).",
            ephemeral=True)
    if wajib == "youtube" and RE_SPOTIFY.search(cari):
        return await i.response.send_message("Itu link Spotify. Pakai `/spotify` ya.", ephemeral=True)
    if not i.user.voice or not i.user.voice.channel:
        return await i.response.send_message("🎧 Masuk ke voice channel dulu, lalu coba lagi.", ephemeral=True)
    ch = i.user.voice.channel
    izin = ch.permissions_for(i.guild.me)
    if not (izin.connect and izin.speak):
        return await i.response.send_message(
            f"❌ Bot belum punya izin **Connect** dan **Speak** di {ch.mention}.", ephemeral=True)
    masalah = davey_bermasalah()
    if masalah:
        return await i.response.send_message(PESAN_DAVEY.format(v=masalah), ephemeral=True)
    await i.response.defer()
    try:
        vc = i.guild.voice_client
        if vc is None:
            vc = await ch.connect()
            await asyncio.sleep(1.5)  # beri waktu negosiasi enkripsi DAVE sebelum bersuara
        elif vc.channel != ch:
            await vc.move_to(ch)
    except Exception as e:
        return await i.followup.send(
            f"❌ Gagal masuk voice: {ringkas_error(e)}\nPastikan library suara terpasang: "
            f"`python -m pip install -U \"discord.py[voice]\"`")
    try:
        lagu, nama = await cari_lagu(cari, i.user)
    except ValueError as e:
        return await i.followup.send(f"❌ {e}")
    except Exception as e:
        return await i.followup.send(f"❌ Gagal mencari lagu: {ringkas_error(e)}")
    for l in lagu:
        l.pilihan = sumber
    p = pemutar_aktif.get(i.guild_id)
    if p is None or p.tugas.done():
        p = Pemutar(i.guild, i.channel)
        pemutar_aktif[i.guild_id] = p
    p.channel = i.channel
    lagu = lagu[:max(0, MAKS_ANTREAN - len(p.daftar))]
    if not lagu:
        return await i.followup.send("❌ Antrean penuh.")
    p.tambah(lagu)
    if len(lagu) > 1 or nama:
        embed = discord.Embed(title="📜 Ditambahkan ke Antrean", color=WARNA_MUSIK,
                              description=f"**{nama or 'Daftar lagu'}** • {len(lagu)} lagu")
    else:
        embed = discord.Embed(title="➕ Ditambahkan ke Antrean", color=WARNA_MUSIK, description=f"**{lagu[0].tampil}**")
        if lagu[0].thumb:
            embed.set_thumbnail(url=lagu[0].thumb)
        info = f"Durasi {mmss(lagu[0].durasi)}"
        if lagu[0].sumber == "spotify":
            info += " • info lagu dari Spotify, suara dari " + {"youtube": "YouTube", "soundcloud": "SoundCloud"}.get(sumber, "YouTube/SoundCloud")
        embed.set_footer(text=info)
    await i.followup.send(embed=embed)


@tree.command(name="putar", description="Putar lagu: link YouTube/Spotify/SoundCloud atau judul lagu")
@app_commands.guild_only()
@app_commands.describe(cari="Link atau judul lagu", sumber="Dari mana suaranya diambil (bawaan: otomatis)")
@app_commands.choices(sumber=SUMBER_PILIHAN)
async def putar(i: discord.Interaction, cari: app_commands.Range[str, 1, 300],
                sumber: app_commands.Choice[str] | None = None):
    await _mulai_putar(i, cari, sumber.value if sumber else "otomatis")


@tree.command(name="youtube", description="Putar dari YouTube saja (link atau judul lagu)")
@app_commands.guild_only()
@app_commands.describe(cari="Link YouTube atau judul lagu")
async def youtube(i: discord.Interaction, cari: app_commands.Range[str, 1, 300]):
    await _mulai_putar(i, cari, "youtube", wajib="youtube")


@tree.command(name="spotify", description="Putar dari link Spotify (lagu, album, atau playlist)")
@app_commands.guild_only()
@app_commands.describe(link="Link Spotify", sumber="Dari mana suaranya diambil (bawaan: otomatis)")
@app_commands.choices(sumber=SUMBER_PILIHAN)
async def spotify(i: discord.Interaction, link: app_commands.Range[str, 1, 300],
                  sumber: app_commands.Choice[str] | None = None):
    await _mulai_putar(i, link, sumber.value if sumber else "otomatis", wajib="spotify")


@tree.command(name="tes-suara", description="Tes suara: dua nada bip (awal dan setelah 18 detik) di voice channel-mu")
@app_commands.guild_only()
async def tes_suara(i: discord.Interaction):
    if pemutar_aktif.get(i.guild_id):
        return await i.response.send_message("Musik sedang aktif. Jalankan `/berhenti` dulu.", ephemeral=True)
    if not i.user.voice or not i.user.voice.channel:
        return await i.response.send_message("🎧 Masuk ke voice channel dulu, lalu coba lagi.", ephemeral=True)
    ch = i.user.voice.channel
    izin = ch.permissions_for(i.guild.me)
    if not (izin.connect and izin.speak):
        return await i.response.send_message(
            f"❌ Bot belum punya izin **Connect** dan **Speak** di {ch.mention}.", ephemeral=True)
    masalah = davey_bermasalah()
    if masalah:
        return await i.response.send_message(PESAN_DAVEY.format(v=masalah), ephemeral=True)
    await i.response.defer()
    loop = asyncio.get_running_loop()
    vc = i.guild.voice_client
    galat, log_ffmpeg = [], []

    async def bip(frekuensi):
        err = tempfile.TemporaryFile()
        selesai = asyncio.Event()

        def _fin(e):
            if e:
                galat.append(e)
            loop.call_soon_threadsafe(selesai.set)

        sumber = discord.PCMVolumeTransformer(
            discord.FFmpegPCMAudio(f"sine=frequency={frekuensi}:duration=3", before_options="-f lavfi",
                                   options="-vn -loglevel error", stderr=err), volume=0.5)
        vc.play(sumber, after=_fin)
        await asyncio.wait_for(selesai.wait(), timeout=15)
        err.seek(0)
        teks = err.read().decode("utf-8", "ignore").strip()[-1500:]
        err.close()
        if teks:
            log_ffmpeg.append(teks)

    try:
        if vc is None:
            vc = await ch.connect()
        elif vc.channel != ch:
            await vc.move_to(ch)
        mulai = time.monotonic()
        await i.followup.send(
            "🔔 Tes berjalan sekitar 25 detik. Akan ada **dua bip**: nada **rendah** sebentar lagi, lalu "
            "nada **tinggi** setelah sekitar 18 detik. Beri tahu aku mana yang kamu dengar.")
        await asyncio.sleep(1.5)  # beri waktu negosiasi enkripsi DAVE sebelum bersuara
        await bip(440)
        await asyncio.sleep(max(0.0, 18 - (time.monotonic() - mulai)))
        await bip(880)
        fmt = lambda x: "belum terbaca" if x == float("inf") else f"{x * 1000:.0f} ms"
        await i.followup.send(f"ℹ️ {versi_voice()} | latensi voice: {fmt(vc.latency)} "
                              f"(rata-rata {fmt(vc.average_latency)})")
        if log_ffmpeg:
            await i.followup.send(f"⚠️ Pesan FFmpeg:\n```{ringkas_ffmpeg(log_ffmpeg[0])}```")
        if galat:
            await i.followup.send(f"❌ Pemutar error: `{ringkas_error(galat[0])}`")
    except Exception as e:
        await i.followup.send(f"❌ Tes gagal: {ringkas_error(e)}")
    finally:
        vc = i.guild.voice_client
        if vc and not pemutar_aktif.get(i.guild_id):
            try:
                await vc.disconnect()
            except Exception:
                pass


@tree.command(name="antrean", description="Lihat daftar lagu yang akan diputar")
@app_commands.guild_only()
async def antrean(i: discord.Interaction):
    p = pemutar_aktif.get(i.guild_id)
    if not p or (not p.saat_ini and not p.daftar):
        return await i.response.send_message("Antrean kosong. Tambah dengan `/putar`.", ephemeral=True)
    baris = []
    if p.saat_ini:
        baris.append(f"▶️ **{p.saat_ini.tampil}** • {mmss(p.saat_ini.durasi)}\n")
    for n, l in enumerate(list(p.daftar)[:10], 1):
        baris.append(f"`{n}.` {l.tampil} • {mmss(l.durasi)}")
    if len(p.daftar) > 10:
        baris.append(f"\n…dan {len(p.daftar) - 10} lagu lagi")
    embed = discord.Embed(title="📜 Antrean Lagu", description="\n".join(baris), color=WARNA_MUSIK)
    await i.response.send_message(embed=embed)


@tree.command(name="sekarang", description="Lihat lagu yang sedang diputar")
@app_commands.guild_only()
async def sekarang(i: discord.Interaction):
    p = pemutar_aktif.get(i.guild_id)
    if not p or not p.saat_ini:
        return await i.response.send_message("Tidak ada lagu yang sedang diputar.", ephemeral=True)
    await i.response.send_message(embed=embed_np(p, p.saat_ini))


@tree.command(name="lewati", description="Lewati lagu yang sedang diputar")
@app_commands.guild_only()
async def lewati(i: discord.Interaction):
    p = await _perlu_pemutar(i)
    if p:
        p.dilewati = True
        i.guild.voice_client.stop()
        await i.response.send_message("⏭️ Dilewati.")


@tree.command(name="jeda", description="Jeda lagu")
@app_commands.guild_only()
async def jeda(i: discord.Interaction):
    if await _perlu_pemutar(i):
        i.guild.voice_client.pause()
        await i.response.send_message("⏸️ Dijeda. Lanjutkan dengan `/lanjut`.")


@tree.command(name="lanjut", description="Lanjutkan lagu yang dijeda")
@app_commands.guild_only()
async def lanjut(i: discord.Interaction):
    if await _perlu_pemutar(i):
        i.guild.voice_client.resume()
        await i.response.send_message("▶️ Dilanjutkan.")


@tree.command(name="berhenti", description="Hentikan musik, kosongkan antrean, dan keluar dari voice")
@app_commands.guild_only()
async def berhenti(i: discord.Interaction):
    p = await _perlu_pemutar(i)
    if p:
        await i.response.send_message("⏹️ Berhenti. Sampai jumpa!")
        await p.hentikan()


@tree.command(name="volume", description="Atur volume 1-100")
@app_commands.guild_only()
async def volume(i: discord.Interaction, persen: app_commands.Range[int, 1, 100]):
    p = await _perlu_pemutar(i)
    if p:
        p.volume = persen / 100
        src = i.guild.voice_client.source
        if isinstance(src, discord.PCMVolumeTransformer):
            src.volume = p.volume
        await i.response.send_message(f"🔊 Volume diatur ke **{persen}%**.")


@tree.command(name="ulang", description="Hidupkan/matikan pengulangan lagu yang sedang diputar")
@app_commands.guild_only()
async def ulang(i: discord.Interaction):
    p = await _perlu_pemutar(i)
    if p:
        p.ulang = not p.ulang
        await i.response.send_message(f"🔁 Ulang lagu: **{'aktif' if p.ulang else 'mati'}**.")


@tree.command(name="acak", description="Acak urutan antrean")
@app_commands.guild_only()
async def acak(i: discord.Interaction):
    p = await _perlu_pemutar(i)
    if p:
        isi = list(p.daftar)
        random.shuffle(isi)
        p.daftar = collections.deque(isi)
        await i.response.send_message(f"🔀 {len(isi)} lagu di antrean diacak.")


if os.getenv("DEBUG_SUARA") == "1":  # tulis DEBUG_SUARA=1 di .env untuk log voice yang lebih rinci
    for nama_log in ("discord.voice_state", "discord.voice_client", "discord.player"):
        logging.getLogger(nama_log).setLevel(logging.DEBUG)
    print("Mode DEBUG_SUARA aktif: log voice akan lebih rinci.")
if not TOKEN:
    raise SystemExit("DISCORD_TOKEN belum diisi di file .env")
try:
    client.run(TOKEN)
except discord.PrivilegedIntentsRequired:
    raise SystemExit("Aktifkan 'Server Members Intent' DAN 'Presence Intent' di Developer Portal > Bot > Privileged Gateway Intents, simpan, lalu jalankan lagi.")