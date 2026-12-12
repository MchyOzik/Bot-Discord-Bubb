"""Pembuat kartu ulang tahun modern (glassmorphism) memakai foto profil member."""
import io
import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

W, H = 1080, 1350
PANEL = (70, 110, W - 70, H - 110)  # area panel kaca
FOLDER = Path(__file__).parent

# Taruh font-bold.ttf / font-regular.ttf di folder ini kalau mau font sendiri
# (mis. Poppins atau Montserrat dari Google Fonts). Kalau tidak ada, dipakai font sistem.
FONT_TEBAL = [
    FOLDER / "font-bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
FONT_BIASA = [
    FOLDER / "font-regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

PINK = (255, 90, 170)
EMAS = (255, 214, 102)
UNGU_GELAP = (24, 12, 64)
MAGENTA = (214, 52, 132)


def font(ukuran, tebal=True):
    for p in FONT_TEBAL if tebal else FONT_BIASA:
        try:
            return ImageFont.truetype(str(p), ukuran)
        except OSError:
            continue
    return ImageFont.load_default(ukuran)


def tempel(base, layer):
    """Tempel layer RGBA ke gambar RGB sesuai transparansinya."""
    base.paste(layer.convert("RGB"), (0, 0), layer.getchannel("A"))


def lebar(draw, teks, f, spasi=0):
    return draw.textlength(teks, font=f) + spasi * max(len(teks) - 1, 0)


def tulis(draw, cx, y, teks, f, warna, spasi=0, bayangan=True):
    """Tulis teks rata tengah di sumbu x = cx (y = sisi atas teks)."""
    x0 = cx - lebar(draw, teks, f, spasi) / 2

    def gambar(dx, dy, w):
        x = x0 + dx
        for ch in teks:
            draw.text((x, y + dy), ch, font=f, fill=w)
            x += draw.textlength(ch, font=f) + spasi

    if bayangan:
        gambar(0, 5, (0, 0, 0, 100))
    gambar(0, 0, warna)


def pas_font(draw, teks, maks_lebar, awal, minim=40):
    u = awal
    while u > minim:
        f = font(u)
        if draw.textlength(teks, font=f) <= maks_lebar:
            return f
        u -= 4
    return font(minim)


def latar(av):
    bg = ImageOps.fit(av, (W, H), method=Image.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(45))
    bg = ImageEnhance.Brightness(bg).enhance(0.6)
    bg = ImageEnhance.Color(bg).enhance(1.3)
    mask = Image.linear_gradient("L").resize((W, H))
    grad = Image.composite(
        Image.new("RGB", (W, H), MAGENTA), Image.new("RGB", (W, H), UNGU_GELAP), mask
    )
    return Image.blend(bg, grad, 0.62)


def konfeti(base, rng, jumlah=90):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    palet = [EMAS, (255, 255, 255), (255, 120, 180), (120, 220, 255), (170, 140, 255)]
    for _ in range(jumlah):
        x, y = rng.randint(0, W), rng.randint(0, H)
        r = rng.randint(5, 14)
        c = rng.choice(palet) + (rng.randint(110, 230),)
        if rng.random() < 0.5:
            d.ellipse((x - r, y - r, x + r, y + r), fill=c)
        else:
            a = rng.random() * math.pi
            dx, dy = math.cos(a) * r * 1.6, math.sin(a) * r * 1.6
            px, py = -dy * 0.35, dx * 0.35
            d.polygon(
                [(x - dx - px, y - dy - py), (x + dx - px, y + dy - py),
                 (x + dx + px, y + dy + py), (x - dx + px, y - dy + py)],
                fill=c,
            )
    tempel(base, layer)


def kaca(base):
    box = PANEL
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, 70, fill=255)
    buram = base.filter(ImageFilter.GaussianBlur(25))
    panel = Image.blend(buram, Image.new("RGB", (W, H), (255, 255, 255)), 0.10)
    base.paste(panel, (0, 0), mask)
    ImageDraw.Draw(base, "RGBA").rounded_rectangle(
        box, 70, outline=(255, 255, 255, 90), width=3
    )


def avatar_bulat(base, av, cx, cy, ukuran=420):
    r = ukuran // 2
    ss = 4

    # cahaya (glow)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(
        (cx - r - 30, cy - r - 30, cx + r + 30, cy + r + 30), fill=PINK + (210,)
    )
    tempel(base, glow.filter(ImageFilter.GaussianBlur(45)))

    # cincin gradasi
    tebal = 14
    R = r + tebal + 10
    S = 2 * R
    m = Image.new("L", (S * ss, S * ss), 0)
    md = ImageDraw.Draw(m)
    md.ellipse((0, 0, S * ss - 1, S * ss - 1), fill=255)
    md.ellipse((tebal * ss, tebal * ss, S * ss - 1 - tebal * ss, S * ss - 1 - tebal * ss), fill=0)
    m = m.resize((S, S), Image.LANCZOS)
    g = Image.linear_gradient("L").transpose(Image.ROTATE_90).resize((S, S))
    warna = Image.composite(Image.new("RGB", (S, S), EMAS), Image.new("RGB", (S, S), PINK), g)
    base.paste(warna, (cx - R, cy - R), m)

    # foto
    foto = ImageOps.fit(av, (ukuran, ukuran), Image.LANCZOS)
    mk = Image.new("L", (ukuran * ss, ukuran * ss), 0)
    ImageDraw.Draw(mk).ellipse((0, 0, ukuran * ss - 1, ukuran * ss - 1), fill=255)
    mk = mk.resize((ukuran, ukuran), Image.LANCZOS)
    base.paste(foto, (cx - r, cy - r), mk)


def bersihkan_nama(nama):
    # buang emoji/simbol yang tidak ada di font (supaya tidak jadi kotak-kotak)
    bersih = "".join(c for c in nama if ord(c) <= 0x2FFF).strip()
    if not bersih:
        bersih = "Teman"
    return bersih if len(bersih) <= 26 else bersih[:25] + "…"


def _render(avatar_bytes, nama, tanggal_teks, umur=None, seed=0):
    """Menggambar kartu statis, mengembalikan Image RGB 1080x1350."""
    av = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    rng = random.Random(seed)
    cx = W // 2

    base = latar(av)
    konfeti(base, rng)
    kaca(base)
    avatar_bulat(base, av, cx, 520)

    d = ImageDraw.Draw(base, "RGBA")

    # label atas
    tulis(d, cx, 175, "HAPPY BIRTHDAY", font(36), (255, 225, 240, 235), spasi=12)
    d.line((cx - 60, 238, cx + 60, 238), fill=EMAS + (230,), width=4)

    # nama
    nama = bersihkan_nama(nama)
    f_nama = pas_font(d, nama, 820, 104)
    tulis(d, cx, 790, nama, f_nama, (255, 255, 255, 255))

    # pill umur / ucapan
    teks = f"ULANG TAHUN KE-{umur}" if umur else "SELAMAT ULANG TAHUN"
    f_pill = font(34)
    w = lebar(d, teks, f_pill, 5)
    pad, ytop, tinggi = 46, 935, 86
    d.rounded_rectangle(
        (cx - w / 2 - pad, ytop, cx + w / 2 + pad, ytop + tinggi), tinggi // 2,
        fill=(255, 255, 255, 240),
    )
    tulis(d, cx, ytop + 22, teks, f_pill, MAGENTA + (255,), spasi=5, bayangan=False)

    # tanggal
    tulis(d, cx, 1070, tanggal_teks, font(40, tebal=False), (255, 235, 245, 235), spasi=2)

    # penutup
    tulis(d, cx, 1150, "MAKE A WISH", font(30), EMAS + (240,), spasi=10, bayangan=False)

    return base


def buat_kartu(avatar_bytes, nama, tanggal_teks, umur=None, seed=0):
    """Kartu diam: bytes PNG 1080x1350."""
    base = _render(avatar_bytes, nama, tanggal_teks, umur, seed)
    keluar = io.BytesIO()
    base.save(keluar, "PNG", optimize=True)
    return keluar.getvalue()


def _bintang(d, x, y, u, warna):
    t = u * 0.25
    d.polygon([(x, y - u), (x + t, y - t), (x + u, y), (x + t, y + t),
               (x, y + u), (x - t, y + t), (x - u, y), (x - t, y - t)], fill=warna)


def buat_animasi(avatar_bytes, nama, tanggal_teks, umur=None, seed=0,
                 skala=0.6, jumlah_frame=36, durasi_ms=60):
    """Kartu bergerak: bytes GIF (loop mulus). Konfeti jatuh, kilau menyapu panel, bintang berkedip."""
    statis = _render(avatar_bytes, nama, tanggal_teks, umur, seed)
    w, h = int(W * skala), int(H * skala)
    dasar = statis.resize((w, h), Image.LANCZOS)
    rng = random.Random(seed + 7)

    # topeng panel kaca (supaya kilau hanya muncul di panel)
    pm = Image.new("L", (W, H), 0)
    ImageDraw.Draw(pm).rounded_rectangle(PANEL, 70, fill=255)
    pm = pm.resize((w, h), Image.LANCZOS)

    # pita kilau diagonal
    band = Image.new("L", (w * 3, h), 0)
    c, lb, m = w * 1.5, w * 0.14, h * 0.30
    ImageDraw.Draw(band).polygon(
        [(c - lb + m, 0), (c + lb + m, 0), (c + lb - m, h), (c - lb - m, h)], fill=85)
    band = band.filter(ImageFilter.GaussianBlur(w * 0.035))
    putih = Image.new("RGB", (w, h), (255, 255, 255))

    # konfeti jatuh (semua gerakan berulang bulat per loop supaya mulus)
    palet = [EMAS, (255, 255, 255), (255, 120, 180), (120, 220, 255), (170, 140, 255)]
    siklus = h + 80
    potongan = [dict(
        x=rng.uniform(0, w), y=rng.uniform(0, siklus), k=rng.choice([1, 2]),
        r=rng.uniform(3.5, 8) , warna=rng.choice(palet) + (rng.randint(150, 235),),
        bulat=rng.random() < 0.45, ayun=rng.uniform(4, 14), m=rng.choice([1, 2]),
        ph=rng.random(), rot=rng.choice([1, 2, -1]), a0=rng.random() * math.pi,
    ) for _ in range(55)]

    # bintang berkedip di sekitar foto profil
    pusat_x, pusat_y = w / 2, 520 * skala
    bintang = []
    for i in range(9):
        a = rng.random() * 2 * math.pi
        jarak = (250 + rng.uniform(15, 110)) * skala
        bintang.append((pusat_x + math.cos(a) * jarak, pusat_y + math.sin(a) * jarak,
                        rng.uniform(9, 18) * skala * 2, rng.random()))

    def gambar_frame(i):
        t = i / jumlah_frame
        f = dasar.copy()
        # kilau menyapu di 70% awal loop
        if t < 0.7:
            off = int(-0.3 * w + (t / 0.7) * 2.6 * w)
            k = ImageChops.multiply(band.crop((off, 0, off + w, h)), pm)
            f.paste(putih, (0, 0), k)
        lay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(lay)
        for q in potongan:
            y = (q["y"] + q["k"] * siklus * t) % siklus - 40
            x = q["x"] + q["ayun"] * math.sin(2 * math.pi * (t * q["m"] + q["ph"]))
            r = q["r"]
            if q["bulat"]:
                d.ellipse((x - r, y - r, x + r, y + r), fill=q["warna"])
            else:
                a = q["a0"] + 2 * math.pi * q["rot"] * t
                dx, dy = math.cos(a) * r * 1.6, math.sin(a) * r * 1.6
                px, py = -dy * 0.35, dx * 0.35
                d.polygon([(x - dx - px, y - dy - py), (x + dx - px, y + dy - py),
                           (x + dx + px, y + dy + py), (x - dx + px, y - dy + py)],
                          fill=q["warna"])
        for bx, by, u, ph in bintang:
            ukuran = max(0.0, math.sin(2 * math.pi * (t + ph))) * u
            if ukuran > 1:
                _bintang(d, bx, by, ukuran, (255, 255, 255, 235))
        f.paste(lay.convert("RGB"), (0, 0), lay.getchannel("A"))
        return f

    frame = [gambar_frame(i) for i in range(jumlah_frame)]

    # satu palet 256 warna dipakai semua frame (mencegah kedip warna)
    contoh = Image.new("RGB", (w, h * 2))
    contoh.paste(frame[0], (0, 0))
    contoh.paste(frame[jumlah_frame // 3], (0, h))
    palet_img = contoh.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    hasil = [f.quantize(palette=palet_img, dither=Image.Dither.FLOYDSTEINBERG) for f in frame]

    keluar = io.BytesIO()
    hasil[0].save(keluar, "GIF", save_all=True, append_images=hasil[1:],
                  duration=durasi_ms, loop=0, optimize=False, disposal=1)
    return keluar.getvalue()