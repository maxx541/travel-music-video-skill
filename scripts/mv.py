# -*- coding: utf-8 -*-
"""旅遊音樂影片引擎：一份 TOML 設定檔 → 成片。只讀原始素材，不覆蓋既有成品。
  python mv.py song    專案.toml                  量歌：音量曲線、起音點（用來決定切點和收尾）
  python mv.py scout   專案.toml 素材 起 迄 間隔 [素材 起 迄 間隔 ...]   抽格成縮圖表，挑畫面用
  python mv.py check   專案.toml                  每一鏡抽 5 格成一張表
  python mv.py card    專案.toml                  只看結尾圖卡排版
  python mv.py render  專案.toml [--height 480|720|1080]
  python mv.py verify  專案.toml 成片.mp4         切點、對拍、音量、逐鏡縮圖
  python mv.py preview 專案.toml 成片.mp4         壓成 30 MB 以內的手機版
"""
import argparse, functools, glob, hashlib, inspect, json, math, os, re, subprocess, sys, tomllib, wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageStat

SR = 48000
WIDTH = {480: 854, 720: 1280, 1080: 1920}
INNER = {480: (1280, 720), 720: (1920, 1080), 1080: (2560, 1440)}     # 中間檔比成片大，推近才不糊

# ---------------- 設定檔 ----------------
def load_config(path):
    with open(path, "rb") as f: c = tomllib.load(f)
    for k in ("title", "src", "out", "work", "song", "song_end", "shots"):
        if k not in c: sys.exit(f"設定檔缺少 {k}")
    c.setdefault("fps", 30); c.setdefault("end", c["song_end"]); c.setdefault("grade", "dream")
    for k in ("voices", "ambience", "leaks", "card"): c.setdefault(k, [])
    if not c["shots"]: sys.exit("shots 至少要有一鏡")
    ok = set(inspect.signature(shot).parameters)
    for s in c["shots"]:
        if set(s) - ok: sys.exit(f"cut={s.get('cut')} 有不認得的欄位 {sorted(set(s) - ok)}，可用：{sorted(ok)}")
        if {"cut", "clip", "at"} - set(s): sys.exit(f"這一鏡缺少 {sorted({'cut', 'clip', 'at'} - set(s))}：{s}")
    c["shots"] = [shot(**s) for s in c["shots"]]
    if cuts_over := [s["cut"] for s in c["shots"] if s["cut"] >= c["end"]]: sys.exit(f"這些 cut 超過片長 {c['end']}：{cuts_over}")
    cuts = [s["cut"] for s in c["shots"]]
    if cuts[0] != 0 or cuts != sorted(cuts): sys.exit("shots 的 cut 要從 0 開始遞增")
    for k in ("out", "work"): os.makedirs(c[k], exist_ok=True)
    return c

def shot(cut, clip, at, speed=None, z=(1.03, 1.08), c=(.5, .5), car=False, stab=None, lift=0.0, trans="cut", xf=0.0, beat=False):
    """cut=進場秒數；at=素材起點秒；z=推近倍率；c=裁切中心；car=車內鏡頭（原速、不防手震）；
    lift=暗部提亮；trans=cut|fade|fadeblack；beat=true 時 verify 會核對有沒有落在音符上"""
    if trans != "cut" and not xf: sys.exit(f"{cut} 秒：trans={trans} 要給 xf")
    return dict(cut=cut, clip=clip, at=at, speed=speed or (1.0 if car else .5), z=list(z), c=list(c),
                stab=(not car) if stab is None else stab, lift=lift, trans=trans, xf=xf if trans != "cut" else 0.0, beat=beat)

# ---------------- ffmpeg ----------------
def run(args, cwd=None):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y"] + args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode: raise RuntimeError(" ".join(args)[:1500] + "\n" + r.stderr[-2000:])

@functools.cache
def nvenc():
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"],
                          capture_output=True).returncode == 0

def enc(q):
    return (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "constqp", "-qp", str(q)] if nvenc()
            else ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(q)]) + ["-pix_fmt", "yuv420p"]

def decode(path, w, h):
    """回傳 (輸入參數, 縮放濾鏡)。有 NVIDIA 就在解碼時直接縮小，4K 快很多。只給 scout 用"""
    codec = probe(path)[0]
    if nvenc() and codec in ("h264", "hevc", "av1", "vp9"): return ["-c:v", codec + "_cuvid", "-resize", f"{w}x{h}"], ""
    return [], f"scale={w}:{h},"

@functools.cache
def probe(p):
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream=codec_name:format=duration:format_tags=creation_time", "-of", "json", p],
                                  capture_output=True, text=True, encoding="utf-8").stdout)
    return j["streams"][0]["codec_name"], float(j["format"]["duration"]), j["format"].get("tags", {}).get("creation_time")

def source(C, clip):
    """clip 是相對 src 的路徑，可用萬用字元，但必須剛好對到一個檔（編號會重複）"""
    if os.path.isabs(clip): hit = [clip] if os.path.exists(clip) else []
    else: hit = glob.glob(os.path.join(C["src"], clip))
    if len(hit) != 1: raise FileNotFoundError(f"{clip} 對到 {len(hit)} 個檔：{hit[:5]}")
    return hit[0]

def shot_time(C, s):
    p = source(C, s["clip"]); m = re.search(r"(20\d{12})", os.path.basename(p))
    if m: t = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    elif probe(p)[2]: t = datetime.fromisoformat(probe(p)[2].replace("Z", "+00:00")).replace(tzinfo=None)
    else: return None
    return t + timedelta(seconds=s["at"])

def free_name(path):
    stem, ext = os.path.splitext(path); k = 2
    while os.path.exists(path): path = f"{stem}_v{k}{ext}"; k += 1
    return path

# ---------------- 濾鏡 ----------------
def bloom(thr, sigma, opacity):
    """高光光暈。要在 RGB 做，YUV 會偏色"""
    return (f"format=gbrp,split[a][b];[b]curves=all='0/0 {thr}/0 1/1',gblur=sigma={sigma}[g];"
            f"[a][g]blend=all_mode=screen:all_opacity={opacity},format=yuv420p")

def grade(name, k):
    """k=相對 480p 的倍率，光暈半徑要跟著放大"""
    if name == "dream":        # 夢境：天空青藍、暗部藍紫、亮部粉光暈
        return ("eq=contrast=1.05:saturation=1.24,"
                "curves=r='0/0.03 0.25/0.23 0.5/0.505 0.75/0.79 1/1':g='0/0.04 0.25/0.25 0.5/0.52 0.75/0.785 1/0.99'"
                ":b='0/0.075 0.25/0.29 0.5/0.55 0.75/0.805 1/1',"
                "selectivecolor=blues='0.22 0.04 -0.18 0.05':cyans='0.20 0 -0.10 0.03':greens='0.08 -0.02 0.05 0.02'"
                ":yellows='0.02 0 0.06 0':whites='-0.01 0.04 -0.01 0':neutrals='0.01 0.015 -0.02 0'," + bloom(.60, 14 * k, .40))
    if name == "natural":      # 收斂：陰天的綠不螢光
        return ("eq=contrast=1.04:saturation=1.10,curves=master='0/0.03 0.25/0.245 0.5/0.52 0.75/0.775 1/0.985',"
                "selectivecolor=blues='0.14 0.03 -0.12 0.05':cyans='0.12 0 -0.08 0.02':greens='-0.04 0.02 0.08 0.03':yellows='-0.03 0.02 0.03 0',"
                "colorbalance=rs=-0.015:bs=0.025:rh=0.02:bh=-0.015," + bloom(.70, 10 * k, .28))
    if name == "none": return "null"
    return name                # 直接寫 ffmpeg 濾鏡字串也可以

# ---------------- 分鏡 ----------------
def layout(C):
    """每鏡的起點影格與長度（含疊化重疊）。切點由秒數換算影格，不累積誤差"""
    S, F = C["shots"], C["fps"]; st = []
    for s in S: st.append(round((s["cut"] - {"cut": 0, "fade": s["xf"] * .6, "fadeblack": s["xf"]}[s["trans"]]) * F))
    ov = [round(s["xf"] * F) for s in S]; total = round(C["end"] * F)
    ends = [st[i + 1] + ov[i + 1] for i in range(len(S) - 1)] + [total]
    return st, [e - a for a, e in zip(st, ends)], ov, total

def segment(C, s, n, H, tmp):
    F, W = C["fps"], WIDTH[H]; iw, ih = INNER[H]; path = source(C, s["clip"])
    key = hashlib.md5(json.dumps([path, {k: s[k] for k in ("at", "speed", "z", "c", "stab", "lift")}, n, H, F, "cpu"]).encode()).hexdigest()[:12]
    out = os.path.join(tmp, key + ".mkv")
    if os.path.exists(out): return out
    need = n / F * s["speed"]; dur = probe(path)[1]
    if s["at"] + need > dur: raise ValueError(f"{s['clip']} @{s['at']} 需要 {need:.1f} 秒，超出素材長度 {dur:.1f}")
    raw, stab, png, trf = (f"{key}_{x}" for x in ("raw.mkv", "stab.mkv", "f.png", "v.trf"))
    dec, sc = [], f"scale={iw}:{ih},"      # 成片一律用 CPU 解碼：cuvid 偶爾會把某一格換成稍後的畫面
    run(dec + ["-ss", f"{s['at']:.3f}", "-t", f"{need + .4:.3f}", "-i", path, "-an", "-vf",
               f"{sc}setpts=(PTS-STARTPTS)/{s['speed']},fps={F},tpad=stop_mode=clone:stop_duration=1", "-frames:v", str(n)] + enc(14) + [raw], cwd=tmp)
    if s["stab"]:
        run(["-i", raw, "-vf", f"vidstabdetect=shakiness=6:accuracy=15:result={trf}", "-f", "null", "-"], cwd=tmp)
        run(["-i", raw, "-vf", f"vidstabtransform=input={trf}:smoothing=25:optzoom=1:interpol=bicubic,format=yuv420p"] + enc(14) + [stab], cwd=tmp)
    else: stab = raw
    run(["-ss", f"{n / F / 2:.3f}", "-i", stab, "-frames:v", "1", png], cwd=tmp)
    mean = ImageStat.Stat(Image.open(os.path.join(tmp, png)).convert("L")).mean[0]
    gamma = min(1.22, max(.92, math.log(max(mean, 30) / 255) / math.log(115 / 255)))       # 曝光拉近，陰天晴天接得起來
    z = f"({s['z'][0]}+({s['z'][1] - s['z'][0]:.4f})*on/{max(n - 1, 1)})"                   # perspective 是浮點座標，不會像 zoompan 抖
    x0 = f"max(0,min(W-W/{z},W*{s['c'][0]}-W/{z}/2))"; y0 = f"max(0,min(H-H/{z},H*{s['c'][1]}-H/{z}/2))"
    x1, y1 = f"{x0}+W/{z}", f"{y0}+H/{z}"
    vf = (f"perspective=x0='{x0}':y0='{y0}':x1='{x1}':y1='{y0}':x2='{x0}':y2='{y1}':x3='{x1}':y3='{y1}'"
          f":interpolation=cubic:eval=frame,scale={W}:{H}:flags=lanczos,setsar=1,eq=gamma={gamma:.3f}")
    if s["lift"]: a = s["lift"]; vf += f",curves=master='0/0 0.12/{.12 + a:.3f} 0.3/{.3 + a:.3f} 0.6/0.61 1/1'"
    run(["-i", stab, "-vf", vf + ",format=yuv420p", "-frames:v", str(n)] + enc(12) + [out + ".tmp.mkv"], cwd=tmp)
    os.replace(out + ".tmp.mkv", out)
    for f in {raw, stab, png, trf}:                                                         # 只刪自己剛產生的中間檔
        if os.path.exists(os.path.join(tmp, f)): os.remove(os.path.join(tmp, f))
    return out

def segments(C, H):
    if C.get("chronological", True):
        ts = [(shot_time(C, s), s) for s in C["shots"]]; ts = [x for x in ts if x[0]]
        for (a, _), (b, s) in zip(ts, ts[1:]):
            if b <= a: sys.exit(f"拍攝順序錯了：{s['cut']} 秒的 {s['clip']} @{s['at']} 比前一鏡早（不想檢查就設 chronological=false）")
    tmp = os.path.join(C["work"], f"seg{H}"); os.makedirs(tmp, exist_ok=True); st, ln, ov, total = layout(C)
    with ThreadPoolExecutor(3) as ex: segs = list(ex.map(lambda x: segment(C, *x, H, tmp), zip(C["shots"], ln)))
    return segs, st, ln, ov, total, tmp

# ---------------- 聲音 ----------------
def audio(p, ss=0, t=None, ch=1, af=None, sr=SR):
    c = ["ffmpeg", "-v", "error", "-ss", str(ss)] + (["-t", str(t)] if t else []) + ["-i", p, "-map", "0:a:0"] + (["-af", af] if af else [])
    return np.frombuffer(subprocess.run(c + ["-ac", str(ch), "-ar", str(sr), "-f", "f32le", "-"], capture_output=True, check=True).stdout, np.float32).reshape(-1, ch).copy()

def rms_db(x): return 20 * np.log10(np.sqrt((x ** 2).mean()) + 1e-9)
def level(x, db): return x * 10 ** ((db - rms_db(x)) / 20)

def band(x, lo, hi, order=2):
    n = len(x) + SR; f = np.fft.rfftfreq(n, 1 / SR) + 1e-6
    g = 1 / np.sqrt(1 + (lo / f) ** (2 * order)) / np.sqrt(1 + (f / hi) ** (2 * order))
    return np.fft.irfft(np.fft.rfft(x, n, axis=0) * g[:, None], n, axis=0)[:len(x)]

def reverb(x, sec, wet, dark, seed):
    n = int(sec * SR); rng = np.random.default_rng(seed); ir = rng.standard_normal((n, 2)) * np.exp(-6.9 * np.arange(n) / n)[:, None]
    ir[:int(.02 * SR)] *= np.linspace(0, 1, int(.02 * SR))[:, None]; ir = band(ir, 150, dark); ir /= np.sqrt((ir ** 2).sum(0))
    L = len(x) + n; st = np.repeat(x, 2, 1) if x.shape[1] == 1 else x
    y = np.fft.irfft(np.fft.rfft(st, L, axis=0) * np.fft.rfft(ir, L, axis=0), L, axis=0); y[:len(st)] += st * (1 - wet) / max(wet, .01) * .5
    return y

def fade(x, a, b):
    a, b = max(1, int(a * SR)), max(1, int(b * SR)); x = x.copy()
    x[:a] *= np.sin(np.linspace(0, np.pi / 2, a))[:, None] ** 2; x[-b:] *= np.cos(np.linspace(0, np.pi / 2, b))[:, None] ** 2
    return x

def loop(x, sec):
    c = int(min(2.0, len(x) / SR / 5) * SR); w = np.linspace(0, 1, c)[:, None]; y = x
    while len(y) < sec * SR: y = np.vstack([y[:-c], y[-c:] * np.sqrt(1 - w) + x[:c] * np.sqrt(w), x[c:]])
    return y[:int(sec * SR)]

def mix(C):
    N = int(C["end"] * SR); amb = np.zeros((N, 2))
    def put(t, x): i = int(t * SR); x = x[:N - i]; amb[i:i + len(x)] += x
    for j, v in enumerate(C["voices"]):          # 原速；原聲在前、殘響在後。mist 越高越朦朧
        x = audio(source(C, v["clip"]), v["at"], v["dur"])
        y = reverb(band(x, 180, v.get("cut_hz", 3600)), 1.3, v.get("mist", .22), 2600, j)
        put(v["t"], level(fade(y[:int((v["dur"] + .9) * SR)], .35, 1.0), v.get("db", -27)))
    for j, a in enumerate(C["ambience"]):
        d = a["to"] - a["from"]; x = audio(source(C, a["clip"]), a.get("at", 0), a.get("dur"), 2)
        x = loop(band(x, *a.get("band", [180, 9000])), d + 1)[:int(d * SR)]
        if a.get("reverb"): x = reverb(x, 1.4, a["reverb"], 9000, 90 + j)[:len(x)]
        put(a["from"], level(fade(x, min(2, d / 3), min(2, d / 3)), a.get("db", -36)))
    song = audio(C["song"], C.get("song_start", 0), C["song_end"], 2, "loudnorm=I=-16:TP=-1.5")
    e = int(C.get("song_fade", 2) * SR); song[-e:] *= np.linspace(1, 0, e)[:, None]
    e = int(1.5 * SR); amb[-e:] *= np.linspace(1, 0, e)[:, None]
    y = amb; k = min(N, len(song)); y[:k] += song[:k]; pk = abs(y).max(); y *= min(1, .84 / pk)
    p = os.path.join(C["work"], "mix.wav")
    with wave.open(p, "wb") as w: w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    return p

# ---------------- 漏光轉場 ----------------
LIGHT = {"white": ((1, 1, .96), (.72, .95, .82)), "amber": ((1, .62, .24), (1, .34, .26)),
         "dawn": ((1, .74, .40), (1, .42, .50)), "blue": ((.86, .94, 1), (.58, .74, 1))}
LW, LH = 480, 270
X, Y = np.meshgrid(np.linspace(0, 1, LW), np.linspace(0, 1, LH)); AR = LW / LH
def blob(cx, cy, sx, sy): return np.exp(-(((X - cx) * AR / sx) ** 2 + ((Y - cy) / sy) ** 2))

def leak(L, t):
    """style：burst 從一點炸開（隧道口）／sweep 斜斜掃過／dawn 從地平線升起。t=離最亮時刻的秒數"""
    up, down = L.get("up", .5), L.get("down", .8); cx, cy = L.get("c", (.5, .45)); s = L.get("style", "sweep")
    e = np.sin(np.clip(1 + t / up, 0, 1) * np.pi / 2) ** 3 if t < 0 else np.cos(np.clip(t / down, 0, 1) * np.pi / 2) ** 2
    p = (t + up) / (up + down)
    if s == "burst": r = .12 + 1.9 * min(1, (t + up) / up) ** 2.2; core, rim = blob(cx, cy, r, r), blob(cx, cy, r * 1.7, r * 1.4)
    elif s == "sweep":
        x = -.25 + 1.5 * p; d = (X - x) + (Y - cy) * .28; k = np.exp(-(t / .16) ** 2) * .75
        core = np.maximum(np.exp(-(d / .34) ** 2) * (.75 + .25 * blob(x, cy, .9, .5)), k); rim = np.maximum(np.exp(-(d / .75) ** 2), k)
    else: y = cy + .25 - .45 * p; r = .5 + 1.2 * e; core, rim = blob(cx, y, r * 1.5, r * .75), blob(cx, y, r * 2.6, r * 1.25)
    a, b = (np.array(v, float) for v in LIGHT[L.get("color", "amber")])
    return np.clip(e * L.get("peak", 1.2) * (core[..., None] * a * .72 + rim[..., None] * b * .48), 0, 4)

def light(C, total):
    path = os.path.join(C["work"], "light.mkv"); rng = np.random.default_rng(1); F = C["fps"]
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{LW}x{LH}", "-r", str(F), "-i", "-",
                          "-c:v", "ffv1", "-pix_fmt", "gbrp", path], stdin=subprocess.PIPE)
    for i in range(total):
        im = sum((leak(L, i / F - L["at"]) for L in C["leaks"] if -L.get("up", .5) < i / F - L["at"] < L.get("down", .8)), start=np.zeros((LH, LW, 3)))
        m = im.max(-1, keepdims=True) + 1e-6
        im = im * (1 - np.exp(-m * 1.9)) / m * 255                                         # 照最亮的色版等比例壓，暖光才不會洗成奶白
        im += (rng.random((LH, LW, 1)) - .5) * 1.6 * (im > 1)                               # 避免色階
        p.stdin.write(np.clip(np.round(im), 0, 255).astype(np.uint8).tobytes())
    p.stdin.close()
    if p.wait(): raise RuntimeError("漏光層失敗")
    return path

# ---------------- 結尾圖卡 ----------------
FONTS = {"jp": [r"C:\Windows\Fonts\yuminl.ttf", r"C:\Windows\Fonts\yumin.ttf", r"C:\Windows\Fonts\msmincho.ttc"],
         "zh": [r"%LOCALAPPDATA%\Microsoft\Windows\Fonts\NotoSerifTC-Light.ttf", r"C:\Windows\Fonts\NotoSerifTC-Light.ttf", r"C:\Windows\Fonts\mingliu.ttc"]}
def font(C, k, px):
    for p in [C.get("fonts", {}).get(k)] + FONTS[k]:
        if p and os.path.exists(os.path.expandvars(p)): return ImageFont.truetype(os.path.expandvars(p), round(px))
    raise FileNotFoundError(f"找不到 {k} 字型，在設定檔 [fonts] 指定路徑")

def card_png(C, L, path, W, H):
    """一行一張透明圖，回傳貼上的 y。font='jp|zh' 時，以文字裡的 ｜ 分左右兩種字型"""
    t, k, px = L["text"], L.get("font", "zh"), L.get("size", .031) * H; gap = L.get("gap", .1 if k == "jp" else .2) * px; h = round(px * 2) // 2 * 2
    ks = [k] * len(t) if k != "jp|zh" else ["jp"] * t.index("｜") + ["zh"] * (len(t) - t.index("｜"))
    F = {q: font(C, q, px) for q in set(ks)}; adv = [F[q].getlength(ch) for ch, q in zip(t, ks)]; tot = sum(adv) + gap * (len(t) - 1)
    if tot > W * .94: sys.exit(f"圖卡這行太長，請拆行或縮小：{t}")
    x = (W - tot) / 2 + (adv[-1] * .3 if t[-1] in "。，" else 0)                            # 句號右半是空的，補回視覺置中
    im = Image.new("L", (W, h)); d = ImageDraw.Draw(im)
    for ch, q, a in zip(t, ks, adv): d.text((x, h * .72), ch, font=F[q], fill=255, anchor="ls"); x += a + gap
    out = Image.new("RGBA", (W, h), (246, 242, 236, 0)); out.putalpha(im.point(lambda v: round(v * L.get("alpha", .9)))); out.save(path)
    return round(H * L["y"] - h / 2)

def card_sheet(C):
    """同一個 out 時間的行算同一張卡"""
    groups = sorted({L["out"] for L in C["card"]}); s = Image.new("RGB", (1920, 1090 * len(groups)), "gray")
    for g, o in enumerate(groups):
        c = Image.new("RGBA", (1920, 1080), "black"); p = os.path.join(C["work"], "card.png")
        for L in C["card"]:
            if L["out"] == o: y = card_png(C, L, p, 1920, 1080); c.alpha_composite(Image.open(p), (0, y))
        s.paste(c.convert("RGB"), (0, g * 1090))
    out = os.path.join(C["work"], "card.jpg"); s.save(out, quality=90); print(out)

# ---------------- 成片 ----------------
def render(C, H):
    segs, st, ln, ov, total, tmp = segments(C, H); F, W, S = C["fps"], WIDTH[H], C["shots"]; dur = total / F; inp, fc = [], []
    def add(*a): inp.extend(a); return inp.count("-i") - 1
    for i, p in enumerate(segs): add("-i", p); fc.append(f"[{i}:v]settb=1/{F},setpts=N,format=yuv420p[s{i}]")
    last = "s0"
    for i in range(1, len(segs)):
        fc.append(f"[{last}][s{i}]xfade=transition={S[i]['trans']}:duration={ov[i] / F:.5f}:offset={st[i] / F:.5f}[x{i}]" if ov[i]
                  else f"[{last}][s{i}]concat=n=2:v=1:a=0,settb=1/{F},setpts=N[x{i}]"); last = f"x{i}"
    fc.append(f"[{last}]{grade(C['grade'], H / 480)}[g]"); last = "g"
    ia = add("-i", mix(C))
    if C["leaks"]:
        k = add("-i", light(C, total)); fc.append(f"[{k}:v]scale={W}:{H}:flags=bicubic,setsar=1,format=gbrp,settb=1/{F},setpts=N[l]")
        fc.append(f"[g]format=gbrp[gg];[gg][l]blend=all_mode=screen:shortest=1,format=yuv420p[lk]"); last = "lk"
    a, d = C.get("fade_out", [dur - 3.5, 3.3]); fc.append(f"[{last}]fade=in:d=1.2,fade=out:st={a}:d={d}[e0]")
    for i, L in enumerate(C["card"]):
        p = os.path.join(tmp, f"card{i}.png"); y = card_png(C, L, p, W, H); k = add("-loop", "1", "-framerate", str(F), "-t", str(dur), "-i", p)
        fc.append(f"[{k}:v]format=rgba,fade=in:st={L['in']}:d=1.5:alpha=1,fade=out:st={L['out']}:d=1.3:alpha=1[c{i}]")
        fc.append(f"[e{i}][c{i}]overlay=y={y}:format=auto:enable='between(t,{L['in']},{L['out'] + 1.4})'[e{i + 1}]")
    fc.append(f"[e{len(C['card'])}]format=yuv420p[v]"); script = os.path.join(tmp, "filter.txt")
    with open(script, "w", encoding="utf-8") as f: f.write(";\n".join(fc))
    out = free_name(os.path.join(C["out"], f"{C['title']}_{H}p.mp4"))
    q = ["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", "21", "-b:v", "0"] if nvenc() else ["-c:v", "libx264", "-crf", "19"]
    run(inp + ["-/filter_complex", script, "-map", "[v]", "-map", f"{ia}:a", "-map_chapters", "-1", "-frames:v", str(total), "-r", str(F)] + q
        + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]); print(out)

# ---------------- 挑片與檢查 ----------------
def sheet(jobs, cols, out, w=320, h=180):
    """jobs=[(影像或 None, 標籤)]"""
    s = Image.new("RGB", (cols * w, math.ceil(len(jobs) / cols) * h)); d = ImageDraw.Draw(s)
    for i, (im, t) in enumerate(jobs):
        x, y = i % cols * w, i // cols * h
        if im: s.paste(im.resize((w, h)), (x, y))
        if t: d.rectangle([x, y, x + 6 * len(t) + 6, y + 13], fill="black"); d.text((x + 3, y + 1), t, fill="yellow")
    s.save(out, quality=86); print(out)

def grab(path, t, png, vf=None, dec=()):
    run([*dec, "-ss", f"{t:.3f}", "-i", path] + (["-vf", vf] if vf else []) + ["-frames:v", "1", png])
    if not os.path.exists(png): return None
    im = Image.open(png).convert("RGB"); im.load(); os.remove(png); return im

def scout(C, a):
    if not a or len(a) % 4: sys.exit("scout 要給：素材 起 迄 間隔（可重複多組）")
    jobs = []
    for clip, x, y, st in zip(*[iter(a)] * 4):
        if float(st) <= 0: sys.exit("scout 的間隔要大於 0")
        p = source(C, clip); t = float(x); e = min(float(y), probe(p)[1] - .3)
        while t <= e: jobs.append((p, t)); t += float(st)
    def one(j):
        i, (p, t) = j; dec, sc = decode(p, 320, 180)
        return grab(p, t, os.path.join(C["work"], f"sc{os.getpid()}_{i}.png"), sc.rstrip(",") or None, dec), f"{re.sub(r'^DJI_20|_D$', '', os.path.splitext(os.path.basename(p))[0]).encode('ascii', 'replace').decode()} @{t:g}"
    with ThreadPoolExecutor(3) as ex: r = list(ex.map(one, enumerate(jobs)))
    sheet(r, 8, os.path.join(C["work"], f"scout_{datetime.now():%H%M%S}_{os.getpid()}.jpg"))

def check(C):
    segs, st, ln, ov, total, tmp = segments(C, 480); F = C["fps"]
    def one(j):
        i, k = j; s = C["shots"][i]
        return grab(segs[i], (1 + (ln[i] - 4) * k / 4) / F, os.path.join(tmp, f"ck{i}_{k}.png"), grade(C["grade"], 1)), "" if k else f"{i} {s['cut']}s len {ln[i] / F:.1f}"
    with ThreadPoolExecutor(4) as ex: r = list(ex.map(one, [(i, k) for i in range(len(segs)) for k in range(5)]))
    sheet(r, 10, os.path.join(C["work"], "check.jpg"), 240, 135)

def onset_curve(p, ss=0, t=None):
    a = np.diff(audio(p, ss, t, sr=22050)[:, 0])                                           # 強調高頻的敲擊聲
    e = np.log(np.sqrt(np.convolve(a * a, np.ones(256) / 256, "same")[::64]) + 1e-5); d = e[6:] - e[:-6]
    return (np.arange(len(d)) + 3) * 64 / 22050, d

def song(C):
    p, ss = C["song"], C.get("song_start", 0); a = audio(p, ss); n = SR // 2
    print("音量（每 0.5 秒 dBFS；< -45 的地方是樂段可以收尾的停頓）")
    lv = [round(float(rms_db(a[i:i + n]))) for i in range(0, len(a) - n, n)]
    for i in range(0, len(lv), 20): print(f"{i / 2:6.1f}s", *lv[i:i + 20])
    t, d = onset_curve(p, ss); pk = [i for i in range(20, len(d) - 20) if d[i] == d[i - 20:i + 21].max() and d[i] > max(.35, np.percentile(d, 90))]
    print("起音點（秒:強度；間隔固定的一串就是連打，照「組」切不要照「音」切）")
    print(" ".join(f"{t[i]:.2f}:{d[i]:.1f}" for i in pk))

def verify(C, f):
    F = C["fps"]; st, ln, ov, total = layout(C); raw = subprocess.run(["ffmpeg", "-v", "error", "-i", f, "-vf", "scale=240:134", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    v = np.frombuffer(raw, np.uint8).reshape(-1, 134, 240, 3); print("影格", len(v), "應為", total); ok = len(v) == total
    g = v[:, ::4, ::4].astype(np.int16); d = np.abs(np.diff(g, axis=0)).mean((1, 2, 3))
    hard = [(x, s) for x, s in zip(st, C["shots"]) if x and s["trans"] == "cut"]
    bad = [s["cut"] for x, s in hard if d[x - 4:x + 3].argmax() + x - 4 != x - 1]; print("硬切", len(hard), "個，偏掉的：", bad or "無"); ok &= not bad
    b = [s["cut"] for s in C["shots"] if s["beat"]]
    if b:
        t, q = onset_curve(f); o = [(round(x * F) / F - t[k][q[k].argmax()]) * 1000 for x in b for k in [abs(t - x) < .08]]
        print("畫面減聲音 ms：中位 %.0f 最小 %.0f 最大 %.0f（±40 內算準）" % (np.median(o), min(o), max(o))); ok &= max(map(abs, o)) <= 40
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", f, "-vn", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    m = re.search(r"max_volume: (.*) dB", r); print("最大音量", m.group(1), "dB"); ok &= float(m.group(1)) < -.5
    ends = st[1:] + [min(len(v), round(C.get("fade_out", [C["end"]])[0] * F))]          # 最後一鏡取轉黑之前
    sheet([(Image.fromarray(v[min((a + b) // 2, len(v) - 1)]), f"{s['cut']}") for a, b, s in zip(st, ends, C["shots"])], 8, os.path.join(C["work"], "verify.jpg"), 240, 134)
    print("通過" if ok else "有問題"); return ok

def preview(C, f):
    d = probe(f)[1]; kb = min(3000, int(27 * 8192 / d) - 160); out = free_name(os.path.join(C["out"], f"{C['title']}_手機預覽.mp4"))
    q = ["-c:v", "h264_nvenc", "-preset", "p6"] if nvenc() else ["-c:v", "libx264"]
    run(["-i", f, "-vf", "scale=-2:480"] + q + ["-b:v", f"{int(kb * .85)}k", "-maxrate", f"{kb}k", "-bufsize", f"{kb * 2}k", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out])
    print(out, round(os.path.getsize(out) / 2 ** 20, 1), "MB")

def main(a, C):
    if a.cmd == "scout": scout(C, a.args)
    elif a.cmd == "render": render(C, a.height)
    elif a.cmd == "verify": sys.exit(not verify(C, a.args[0]))
    elif a.cmd == "preview": preview(C, a.args[0])
    else: {"song": song, "check": check, "card": card_sheet}[a.cmd](C)

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["song", "scout", "check", "card", "render", "verify", "preview"]); ap.add_argument("config"); ap.add_argument("args", nargs="*")
    ap.add_argument("--height", type=int, default=480, choices=list(WIDTH)); a = ap.parse_args(); C = load_config(a.config)
    if a.cmd in ("verify", "preview") and len(a.args) != 1: ap.error(f"{a.cmd} 要給一支成片")
    try: main(a, C)
    except (FileNotFoundError, ValueError) as e: sys.exit(f"錯誤：{e}")
