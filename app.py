# -*- coding: utf-8 -*-
"""
অসীম স্টুডিও (Oshimo Studio) — unlimited story-to-video maker
Story -> Bangla/English voice (edge-tts) -> AI images (Pollinations, free)
      -> Ken Burns animation clips (ffmpeg) -> final MP4. No credits, no daily limit.
"""
import os, re, io, sys, json, time, math, uuid, threading, subprocess, shutil, asyncio, secrets, hmac
import requests
from collections import OrderedDict
from flask import Flask, request, jsonify, render_template_string, send_from_directory

BASE = os.path.dirname(os.path.abspath(__file__))
VID_DIR = os.path.join(BASE, "videos")
IMG_DIR = os.path.join(BASE, "images")
AUD_DIR = os.path.join(BASE, "audio")
CLP_DIR = os.path.join(BASE, "clips")
FONT_PATH = os.path.join(BASE, "NotoSansBengali.ttf")
for d in (VID_DIR, IMG_DIR, AUD_DIR, CLP_DIR):
    os.makedirs(d, exist_ok=True)

FF = subprocess.check_output(
    [sys.executable, "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
    text=True).strip()

app = Flask(__name__)
JOBS = OrderedDict()
JOBS_LOCK = threading.Lock()

# ---------- license / activation (Creator: Md.Forhad Hossain) ----------
DATA_DIR = os.path.join(BASE, "data")
os.makedirs(DATA_DIR, exist_ok=True)
CODES_FILE = os.path.join(DATA_DIR, "codes.json")
META_FILE = os.path.join(DATA_DIR, "meta.json")
MASTER_CODE = os.environ.get("OSHIMO_MASTER", "FORHAD-MASTER-7K9M2Q")
LIC_LOCK = threading.Lock()
ADMIN_TOKENS = set()

def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default

def _save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

# ---------- remote persistence (GitHub Gist) — Render রিস্টার্টেও ডেটা থাকে ----------
GH_TOKEN = os.environ.get("OSHIMO_GH_TOKEN", "").strip()
GIST_ID = os.environ.get("OSHIMO_GIST_ID", "").strip()
REMOTE = bool(GH_TOKEN and GIST_ID)
_remote_doc = {"data": None, "loaded": False}
_remote_lock = threading.Lock()

def _remote_read():
    """গিস্ট থেকে সব ডেটা পড়ো (একবার, তারপর ক্যাশ)।"""
    if not REMOTE:
        return None
    with _remote_lock:
        if _remote_doc["loaded"]:
            return _remote_doc["data"]
        try:
            r = requests.get(
                f"https://api.github.com/gists/{GIST_ID}",
                headers={"Authorization": f"Bearer {GH_TOKEN}",
                         "Accept": "application/vnd.github+json"},
                timeout=15)
            if r.status_code == 200:
                files = r.json().get("files", {})
                f = files.get("oshimo-data.json")
                if f:
                    if f.get("truncated") and f.get("raw_url"):
                        raw = requests.get(f["raw_url"], timeout=15)
                        _remote_doc["data"] = raw.json()
                    else:
                        _remote_doc["data"] = json.loads(f.get("content") or "{}")
                    _remote_doc["loaded"] = True
                    return _remote_doc["data"]
        except Exception as e:
            print("gist read error:", e)
        return None

def _remote_write(key, value):
    """একটা চাবি আপডেট করে গিস্টে লিখো।"""
    if not REMOTE:
        return
    with _remote_lock:
        doc = _remote_doc["data"] or {}
        doc[key] = value
        try:
            r = requests.patch(
                f"https://api.github.com/gists/{GIST_ID}",
                headers={"Authorization": f"Bearer {GH_TOKEN}",
                         "Accept": "application/vnd.github+json"},
                json={"files": {"oshimo-data.json": {
                    "content": json.dumps(doc, ensure_ascii=False, indent=2)}}},
                timeout=15)
            if r.status_code == 200:
                _remote_doc["data"] = doc
                _remote_doc["loaded"] = True
            else:
                print("gist write failed:", r.status_code, r.text[:200])
        except Exception as e:
            print("gist write error:", e)

def load_codes():
    if REMOTE:
        d = _remote_read()
        if d is not None and "codes" in d:
            return d["codes"]
    return _load(CODES_FILE, {})

def save_codes(c):
    _save(CODES_FILE, c)
    _remote_write("codes", c)

def load_meta():
    if REMOTE:
        d = _remote_read()
        if d is not None and "meta" in d:
            return d["meta"]
    return _load(META_FILE, {"seen": 0})

def save_meta(m):
    _save(META_FILE, m)
    _remote_write("meta", m)

def new_code():
    part = lambda: "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
    return f"OSH-{part()}-{part()}-{part()}"

# ---------- notices / updates (admin → all users) ----------
NOTICES_FILE = os.path.join(DATA_DIR, "notices.json")

def load_notices():
    if REMOTE:
        d = _remote_read()
        if d is not None and "notices" in d:
            return d["notices"]
    return _load(NOTICES_FILE, [])

def save_notices(n):
    _save(NOTICES_FILE, n)
    _remote_write("notices", n)

def push_notice(text):
    n = load_notices()
    n.insert(0, dict(id=secrets.token_hex(6), text=text[:500], ts=time.time()))
    n = n[:30]
    save_notices(n)
    return n

def is_licensed(code):
    """সার্ভার-সাইড যাচাই — প্রতি রিকোয়েস্টে কোড সত্যিই বৈধ কিনা।"""
    code = (code or "").strip().upper()
    if not code:
        return False
    if code == MASTER_CODE:
        return True
    c = load_codes().get(code)
    return bool(c and c.get("status") == "active")

VOICES = {
    "bn-f": ("bn-BD-NabanitaNeural", "বাংলা — নারী কণ্ঠ (নবনীতা)"),
    "bn-m": ("bn-BD-BashirNeural",   "বাংলা — পুরুষ কণ্ঠ (বশীর)"),
    "en-m": ("en-US-ChristopherNeural", "English — Male (Christopher)"),
    "en-f": ("en-US-JennyNeural",    "English — Female (Jenny)"),
}

STYLES = {
    "cinema":  "cinematic film still, dramatic lighting, shallow depth of field, 35mm photo, highly detailed, no text",
    "docu":    "vintage documentary photograph, historical archive style, muted tones, film grain, no text",
    "cartoon": "colorful 2d animation frame, disney style, soft shading, vibrant, no text",
    "paint":   "soft watercolor painting, gentle brush strokes, pastel colors, no text",
    "anime":   "anime illustration, studio ghibli style, detailed background, no text",
}

# ---------- helpers ----------

def ff_dur(path):
    out = subprocess.run([FF, "-i", path], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out)
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))

def run(cmd, timeout=300):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError("cmd failed: " + " ".join(cmd[:6]) + "...\n" + p.stderr[-800:])
    return p

def split_scenes(text, max_chars=420):
    text = re.sub(r"\r", "", text).strip()
    if not text:
        raise ValueError("খালি গল্প!")
    if "\n\n" in text:
        parts = [p.strip() for p in text.split("\n\n") if p.strip()]
    else:
        parts = re.split(r"(?<=[।!?\.])\s+|\n+", text)
        parts = [p.strip() for p in parts if p.strip()]
    chunks = []
    cur = ""
    for p in parts:
        if cur and len(cur) + len(p) + 1 > max_chars:
            chunks.append(cur); cur = p
        else:
            cur = (cur + " " + p).strip()
    if cur:
        chunks.append(cur)
    # further split any oversized chunk
    out = []
    for c in chunks:
        while len(c) > max_chars + 80:
            out.append(c[:max_chars]); c = c[max_chars:]
        out.append(c)
    return out[:10]

def tts_edge(text, voice, out):
    import edge_tts
    async def _go():
        await edge_tts.Communicate(text, voice).save(out)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_go())
    finally:
        loop.close()
    if not os.path.exists(out) or os.path.getsize(out) < 500:
        raise RuntimeError("edge-tts produced empty file")

def tts_gtts(text, out):
    from gtts import gTTS
    gTTS(text=text, lang="bn").save(out)
    if not os.path.getsize(out) < 500:
        raise RuntimeError("gtts failed")

def synth(text, voice_key, out):
    voice = VOICES.get(voice_key, VOICES["bn-f"])[0]
    try:
        tts_edge(text, voice, out)
        return "edge"
    except Exception as e:
        print("edge-tts failed, gtts fallback:", e)
        tts_gtts(text, out)
        return "gtts"

# pollinations pacing: 1 image / 45s per IP
_IMG_LOCK = threading.Lock()
_IMG_LAST = [0.0]

def fetch_pollinations(prompt, seed, out, want_w=1280, want_h=720, tries=4):
    import urllib.parse, requests
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt[:600]) +
           f"?width={want_w}&height={want_h}&seed={seed}&nologo=true&model=flux")
    for i in range(tries):
        with _IMG_LOCK:
            wait = 46.0 - (time.time() - _IMG_LAST[0])
            if wait > 0:
                time.sleep(wait)
            _IMG_LAST[0] = time.time()
        try:
            r = requests.get(url, timeout=90, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and r.content[:2] in (b"\xff\xd8", b"\x89P"):
                with open(out, "wb") as f:
                    f.write(r.content)
                return True
            print("pollinations status", r.status_code, r.text[:200])
        except Exception as e:
            print("pollinations error:", e)
        time.sleep(5)
    return False

def load_font(size=44):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        pass
    urls = [
        "https://github.com/google/fonts/raw/main/ofl/notosansbengali/NotoSansBengali%5Bwght%5D.ttf",
        "https://raw.githubusercontent.com/googlefonts/noto-fonts/main/hinted/ttf/NotoSansBengali/NotoSansBengali-Regular.ttf",
    ]
    import requests
    for u in urls:
        try:
            r = requests.get(u, timeout=30)
            if r.status_code == 200 and len(r.content) > 10000:
                with open(FONT_PATH, "wb") as f:
                    f.write(r.content)
                return ImageFont.truetype(FONT_PATH, size)
        except Exception as e:
            print("font dl failed:", e)
    return ImageFont.load_default()

PALETTES = {
    "cinema": [(18, 26, 41), (62, 84, 110)],
    "docu":   [(40, 38, 34), (120, 112, 96)],
    "cartoon": [(255, 170, 60), (90, 160, 255)],
    "paint":  [(236, 224, 255), (255, 214, 230)],
    "anime":  [(35, 60, 110), (140, 200, 255)],
}

def fallback_card(text, idx, style, out):
    """Local gradient card so the video NEVER fails."""
    from PIL import Image, ImageDraw
    W, H = 1280, 720
    c1, c2 = PALETTES.get(style, PALETTES["cinema"])
    img = Image.new("RGB", (W, H))
    px = img.load()
    for y in range(H):
        t = y / H
        px_row = tuple(int(c1[k] + (c2[k] - c1[k]) * t) for k in range(3))
        for x in range(W):
            px[x, y] = px_row
    d = ImageDraw.Draw(img, "RGBA")
    # soft vignette circles
    for i, (cx, cy, r, a) in enumerate([(200, 150, 320, 18), (1100, 600, 380, 16)]):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, a))
    font = load_font(46)
    small = load_font(30)
    label = f"দৃশ্য {idx}"
    snippet = text.strip()[:70] + ("…" if len(text.strip()) > 70 else "")
    # wrap
    words, lines, cur = snippet.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if len(trial) > 34:
            lines.append(cur); cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    d.text((64, 560), label, font=small, fill=(255, 255, 255, 200))
    y = 600
    for ln in lines[:3]:
        d.text((64, y), ln, font=font, fill=(255, 255, 255, 235))
        y += 56
    img.save(out, "JPEG", quality=88)

def make_clip(img_path, dur, out, idx):
    N = max(int(dur * 25), 25)
    if idx % 2 == 0:
        z = f"min(1+0.11*on/{N},1.11)"
    else:
        z = f"max(1.11-0.11*on/{N},1.0)"
    vf = ("scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
          f"zoompan=z='{z}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=25,"
          "format=yuv420p")
    run([FF, "-y", "-loop", "1", "-t", f"{dur:.3f}", "-i", img_path,
         "-vf", vf, "-c:v", "libx264", "-preset", "fast", "-tune", "stillimage",
         "-crf", "23", "-an", out], timeout=300)

def concat_videos(paths, out):
    lst = os.path.join(BASE, "concat_v.txt")
    with open(lst, "w") as f:
        for p in paths:
            f.write("file '" + p.replace("'", "'\\''") + "'\n")
    run([FF, "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out])

def concat_audios(paths, out):
    # each clip's audio + 0.45s silence between
    inputs, filt, labels = [], [], []
    for i, p in enumerate(paths):
        inputs += ["-i", p]
        labels.append(f"[{i}:a]")
        inputs += ["-f", "lavfi", "-t", "0.45", "-i", "anullsrc=r=44100:cl=stereo"]
        labels.append(f"[{i+1}:a]")
        # rebuild: we interleaved; simpler approach below
    # simpler: use ffconcat style with anullsrc per gap
    inputs, labels, idx = [], [], 0
    parts = []
    for i, p in enumerate(paths):
        parts.append(("file", p))
        if i < len(paths) - 1:
            parts.append(("gap", None))
    cmd = [FF, "-y"]
    fl = []
    li = 0
    for kind, p in parts:
        if kind == "file":
            cmd += ["-i", p]
            fl.append(f"[{li}:a]")
        else:
            cmd += ["-f", "lavfi", "-t", "0.45", "-i", "anullsrc=r=44100:cl=stereo"]
            fl.append(f"[{li}:a]")
        li += 1
    cmd += ["-filter_complex", "".join(fl) + f"concat=n={len(fl)}:v=0:a=1[a]",
            "-map", "[a]", "-c:a", "libmp3lame", "-b:a", "160k", out]
    run(cmd)

def mux(video, audio, out, fade_start=None):
    cmd = [FF, "-y", "-i", video, "-i", audio]
    if fade_start is not None and fade_start > 1:
        cmd += ["-filter:a", f"afade=t=out:st={fade_start:.2f}:d=2.0"]
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", out]
    run(cmd)

# ---------- job pipeline ----------

def set_job(jid, **kw):
    with JOBS_LOCK:
        j = JOBS[jid]
        j.update(kw)

def pipeline(jid):
    j = JOBS[jid]
    try:
        story = j["story"]
        style = j["style"]
        voice_key = j["voice"]
        scenes = split_scenes(story)
        n = len(scenes)
        j["scenes"] = n
        set_job(jid, status="voice", progress=5,
                message=f"গল্প {n}টি দৃশ্যে ভাগ হয়েছে · কণ্ঠ তৈরি হচ্ছে...")

        audios = []
        for i, s in enumerate(scenes):
            ap = os.path.join(AUD_DIR, f"{jid}-{i}.mp3")
            synth(s, voice_key, ap)
            audios.append(ap)
            set_job(jid, progress=5 + int(20 * (i + 1) / n),
                    message=f"কণ্ঠ তৈরি হয়েছে {i+1}/{n}")

        set_job(jid, status="images", progress=28,
                message="AI ছবি তৈরি হচ্ছে — ফ্রি লিমিটের কারণে প্রতি ছবি ~৪৫ সেকেন্ড লাগে...")
        imgs = []
        for i, s in enumerate(scenes):
            ip = os.path.join(IMG_DIR, f"{jid}-{i}.jpg")
            prompt = STYLES[style] + ", " + s[:260]
            ok = fetch_pollinations(prompt, seed=(hash(jid) % 100000) + i * 7, out=ip)
            if not ok:
                fallback_card(s, i + 1, style, ip)
            imgs.append(ip)
            set_job(jid, progress=28 + int(40 * (i + 1) / n),
                    message=f"ছবি তৈরি {i+1}/{n}" + ("" if ok else " (অফলাইন কার্ড)"))

        set_job(jid, status="video", progress=70, message="অ্যানিমেশন ক্লিপ বানানো হচ্ছে...")
        clips, clip_auds = [], []
        for i in range(n):
            dur = ff_dur(audios[i]) + 0.7
            cp = os.path.join(CLP_DIR, f"{jid}-{i}.mp4")
            make_clip(imgs[i], dur, cp, i)
            clips.append(cp)
            clip_auds.append(audios[i])
            set_job(jid, progress=70 + int(18 * (i + 1) / n),
                    message=f"ক্লিপ {i+1}/{n}")

        set_job(jid, progress=90, message="ভিডিও জোড়া লাগানো হচ্ছে...")
        silent = os.path.join(CLP_DIR, f"{jid}-silent.mp4")
        concat_videos(clips, silent)
        full_aud = os.path.join(AUD_DIR, f"{jid}-full.mp3")
        concat_audios(clip_auds, full_aud)
        adur = ff_dur(full_aud)
        out = os.path.join(VID_DIR, f"{jid}.mp4")
        mux(silent, full_aud, out, fade_start=max(adur - 2.0, 0))

        # cleanup big intermediates
        for p in clips:
            try: os.remove(p)
            except Exception: pass
        try: os.remove(silent)
        except Exception: pass

        set_job(jid, status="done", progress=100,
                message="সম্পন্ন! ভিডিও তৈরি ✓",
                video=f"/videos/{jid}.mp4", duration=round(ff_dur(out), 1), scenes=n)
    except Exception as e:
        import traceback; traceback.print_exc()
        set_job(jid, status="error", message=f"সমস্যা হয়েছে: {e}")

# ---------- routes ----------

@app.get("/")
def index():
    return render_template_string(PAGE, voices=VOICES, styles=STYLES)

@app.post("/api/generate")
def gen():
    data = request.get_json(force=True, silent=True) or {}
    if not is_licensed(data.get("license")):
        return jsonify(error="তোমার কোডটি আর বৈধ নেই — অ্যাডমিনের কাছ থেকে নতুন কোড নাও।", locked=True), 403
    story = (data.get("story") or "").strip()
    if len(story) < 20:
        return jsonify(error="গল্পটা একটু বড় লিখো (অন্তত ২০ অক্ষর)।"), 400
    if len(story) > 6000:
        story = story[:6000]
    voice = data.get("voice", "bn-f")
    style = data.get("style", "cinema")
    if voice not in VOICES: voice = "bn-f"
    if style not in STYLES: style = "cinema"
    jid = uuid.uuid4().hex[:10]
    with JOBS_LOCK:
        JOBS[jid] = dict(id=jid, status="queued", progress=0,
                         message="কিউতে...", story=story, voice=voice,
                         style=style, video=None, created=time.time())
    threading.Thread(target=pipeline, args=(jid,), daemon=True).start()
    return jsonify(id=jid)

@app.get("/api/status/<jid>")
def status(jid):
    with JOBS_LOCK:
        j = JOBS.get(jid)
        if not j:
            return jsonify(error="not found"), 404
        return jsonify({k: j.get(k) for k in
                        ("id", "status", "progress", "message", "video", "duration", "scenes")})

@app.get("/videos/<path:f>")
def videos(f):
    return send_from_directory(VID_DIR, f)

@app.get("/manifest.json")
def manifest():
    return send_from_directory(os.path.join(BASE, "static"), "manifest.json")

@app.get("/sw.js")
def sw():
    return send_from_directory(os.path.join(BASE, "static"), "sw.js",
                               mimetype="application/javascript")

PRIVACY_HTML = """<!doctype html><html lang="bn"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Privacy Policy — Oshimo Studio</title>
<style>body{background:#0b1020;color:#eef1ff;font-family:'Segoe UI','Noto Sans Bengali',sans-serif;max-width:760px;margin:0 auto;padding:28px 18px;line-height:1.75}h1{font-size:26px}h2{font-size:18px;color:#00e5c7;margin-top:26px}a{color:#7c5cff}.mut{color:#9aa3c7;font-size:13px}li{margin-bottom:8px}</style></head><body>
<h1>🔒 Privacy Policy — Oshimo Studio (অসীম স্টুডিও)</h1>
<div class="mut">Last updated: 11 December 2026 · Developer: Md.Forhad Hossain</div>

<h2>১. আমরা কী কী তথ্য নিই</h2>
<ul>
<li><b>তুমি যা লেখো:</b> গল্প/স্ক্রিপ্ট এবং তোমার নাম (অ্যাক্টিভেশনের সময় দিলে) — ভিডিও বানানোর জন্য।</li>
<li><b>অ্যাক্টিভেশন কোড:</b> অ্যাপ চালু করতে দেয়া কোড — যাতে知道你 বৈধ ইউজার কিনা।</li>
<li><b>আইপি ঠিকানা:</b> নিরাপত্তার জন্য সার্ভারে সংরক্ষিত হতে পারে।</li>
<li><b>তৈরি হওয়া ভিডিও:</b> সার্ভারে সাময়িকভাবে রাখা হয়, ডাউনলোড করার পর আর দরকার নেই।</li>
</ul>

<h2>২. আমরা কী করি না</h2>
<ul>
<li>❌ কোনো অ্যাকাউন্ট, পাসওয়ার্ড, ইমেইল বা ফোন নম্বর চাই না</li>
<li>❌ বিজ্ঞাপন দেখাই না, কোনো ডেটা বিক্রি করি না</li>
<li>❌ তৃতীয় পক্ষের ট্র্যাকিং SDK নেই</li>
</ul>

<h2>৩. তৃতীয় পক্ষের সার্ভিস</h2>
<ul>
<li><b>Pollinations.ai</b> — ফ্রি AI ছবি তৈরির জন্য (প্রম্পট পাঠানো হয়)</li>
<li><b>Microsoft Edge TTS</b> — ভয়েস তৈরির জন্য (শুধু টেক্সট পাঠানো হয়)</li>
</ul>

<h2>৪. ডেটা রাখা ও মুছে ফেলা</h2>
<p>ভিডিও ও অডিও ফাইল সার্ভারে সাময়িকভাবে থাকে। কেউ অ্যাডমিনের মাধ্যমে অ্যাক্সেস বাতিল করলে ঐ ইউজারের কোড-তথ্য মুছে ফেলা যায়। নিজের ডেটা মুছতে চাইলে ডেভেলপারকে জানাও।</p>

<h2>৫. শিশুদের গোপনীয়তা</h2>
<p>অ্যাপটি ১৩ বছরের কম বয়সীদের জন্য নয়। আমরা জেনে শুনে শিশুদের ব্যক্তিগত তথ্য সংগ্রহ করি না।</p>

<h2>৬. যোগাযোগ</h2>
<p>প্রশ্ন থাকলে: <b>Md.Forhad Hossain</b> — অ্যাপের অ্যাডমিন প্যানেলের মাধ্যমে যোগাযোগ করো।</p>

<div class="mut" style="margin-top:30px">👨‍💻 Creator by: <b>Md.Forhad Hossain</b> · <a href="/">← অ্যাপে ফিরো</a></div>
</body></html>"""

@app.get("/privacy")
def privacy():
    return render_template_string(PRIVACY_HTML)

# ---------- activation API ----------
@app.post("/api/activate")
def api_activate():
    d = request.get_json(force=True, silent=True) or {}
    code = (d.get("code") or "").strip().upper()
    name = (d.get("name") or "").strip()[:40] or "User"
    with LIC_LOCK:
        if code == MASTER_CODE:
            codes = load_codes()
            e = codes.get("MASTER", {"note": "owner (master)", "created": time.time(), "status": "unused"})
            e.update(status="active", user=name, activated=time.time(),
                     ip=request.remote_addr or "")
            codes["MASTER"] = e
            save_codes(codes)
            return jsonify(ok=True, owner=True)
        codes = load_codes()
        c = codes.get(code)
        if not c:
            return jsonify(ok=False, error="কোডটি পাওয়া যায়নি। অ্যাডমিনের কাছ থেকে সঠিক কোড নাও।"), 400
        if c.get("status") == "active":
            return jsonify(ok=False, error="এই কোডটি ইতিমধ্যে অন্য কেউ ব্যবহার করেছে। নতুন কোড নাও।"), 400
        if c.get("status") == "revoked":
            return jsonify(ok=False, error="কোডটি বাতিল করা হয়েছে।"), 400
        c.update(status="active", user=name, activated=time.time(),
                 ip=request.remote_addr or "")
        codes[code] = c
        save_codes(codes)
        return jsonify(ok=True)

@app.post("/api/verify")
def api_verify():
    d = request.get_json(force=True, silent=True) or {}
    code = (d.get("code") or "").strip().upper()
    if code == MASTER_CODE:
        return jsonify(valid=True, user="Owner")
    c = load_codes().get(code)
    if c and c.get("status") == "active":
        return jsonify(valid=True, user=c.get("user", ""), notices=load_notices())
    return jsonify(valid=False, revoked=(c is not None and c.get("status") == "revoked"))

@app.get("/api/notices")
def api_notices():
    return jsonify(notices=load_notices())

# ---------- admin API ----------
def admin_ok():
    return request.cookies.get("oshimo_admin", "") in ADMIN_TOKENS

@app.post("/api/admin/login")
def admin_login():
    d = request.get_json(force=True, silent=True) or {}
    m = (d.get("master") or "").strip()
    if not hmac.compare_digest(m, MASTER_CODE):
        return jsonify(ok=False, error="মাস্টার কোড ভুল হয়েছে।"), 403
    tok = secrets.token_hex(16)
    ADMIN_TOKENS.add(tok)
    resp = jsonify(ok=True)
    resp.set_cookie("oshimo_admin", tok, httponly=True, samesite="Lax")
    return resp

@app.get("/api/admin/stats")
def admin_stats():
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    codes = load_codes()
    meta = load_meta()
    items = []
    for k, v in codes.items():
        if k == "MASTER":
            continue
        items.append(dict(code=k, note=v.get("note", ""), status=v.get("status", "unused"),
                          user=v.get("user", ""), activated=v.get("activated", 0),
                          ip=v.get("ip", "")))
    items.sort(key=lambda x: -(x.get("activated") or 0))
    recent = [i for i in items if i.get("activated")][:25]
    new = [i for i in recent if (i.get("activated") or 0) > meta.get("seen", 0)]
    return jsonify(total=len(items),
                   active=sum(1 for i in items if i["status"] == "active"),
                   unused=sum(1 for i in items if i["status"] == "unused"),
                   revoked=sum(1 for i in items if i["status"] == "revoked"),
                   new=len(new), recent=recent,
                   notices=load_notices(),
                   master_active=codes.get("MASTER", {}).get("status") == "active")

@app.post("/api/admin/notice")
def admin_notice():
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    d = request.get_json(force=True, silent=True) or {}
    act = d.get("act") or "add"
    if act == "add":
        text = (d.get("text") or "").strip()
        if len(text) < 3:
            return jsonify(ok=False, error="আপডেটটা লেখো (অন্তত ৩ অক্ষর)।"), 400
        push_notice(text)
    elif act == "del":
        nid = (d.get("id") or "").strip()
        n = [x for x in load_notices() if x.get("id") != nid]
        save_notices(n)
    elif act == "clear":
        save_notices([])
    else:
        return jsonify(ok=False, error="unknown action"), 400
    return jsonify(ok=True, notices=load_notices())

@app.post("/api/admin/refer")
def admin_refer():
    """বন্ধুকে রেফার — একটা কোড তৈরি করে, বন্ধুর নাম সহ শেয়ার-তথ্য ফেরত দেয়।"""
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    d = request.get_json(force=True, silent=True) or {}
    friend = (d.get("name") or "").strip()[:40]
    note = ("ref: " + friend) if friend else "referral"
    with LIC_LOCK:
        codes = load_codes()
        c = new_code()
        while c in codes:
            c = new_code()
        codes[c] = dict(note=note, created=time.time(), status="unused")
        save_codes(codes)
    return jsonify(ok=True, code=c, friend=friend)

@app.post("/api/admin/kick")
def admin_kick():
    """ইউজার বাদ দাও — কোড বাতিল + সব সেশন/ডিভাইস থেকে লগআউট।"""
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    d = request.get_json(force=True, silent=True) or {}
    code = (d.get("code") or "").strip().upper()
    with LIC_LOCK:
        codes = load_codes()
        c = codes.get(code)
        if not c:
            return jsonify(ok=False, error="কোড পাওয়া যায়নি।"), 404
        was = c.get("user", "")
        c.update(status="revoked", kicked_at=time.time())
        codes[code] = c
        save_codes(codes)
    return jsonify(ok=True, user=was)

@app.post("/api/admin/codes")
def admin_codes():
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    d = request.get_json(force=True, silent=True) or {}
    try:
        n = int(d.get("count") or 5)
    except Exception:
        n = 5
    n = max(1, min(20, n))
    note = (d.get("note") or "").strip()[:60]
    with LIC_LOCK:
        codes = load_codes()
        made = []
        for _ in range(n):
            c = new_code()
            while c in codes:
                c = new_code()
            codes[c] = dict(note=note, created=time.time(), status="unused")
            made.append(c)
        save_codes(codes)
    return jsonify(ok=True, codes=made)

@app.post("/api/admin/action")
def admin_action():
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    d = request.get_json(force=True, silent=True) or {}
    code = (d.get("code") or "").strip().upper()
    act = d.get("act")
    with LIC_LOCK:
        codes = load_codes()
        c = codes.get(code)
        if not c:
            return jsonify(ok=False, error="কোড পাওয়া যায়নি।"), 404
        if act == "revoke":
            c["status"] = "revoked"
        elif act == "reset":
            c.update(status="unused", user="", activated=0, ip="")
        else:
            return jsonify(ok=False, error="unknown action"), 400
        codes[code] = c
        save_codes(codes)
    return jsonify(ok=True)

@app.post("/api/admin/seen")
def admin_seen():
    if not admin_ok():
        return jsonify(error="forbidden"), 403
    m = load_meta()
    m["seen"] = time.time()
    save_meta(m)
    return jsonify(ok=True)

@app.get("/admin")
def admin_page():
    return render_template_string(ADMIN_PAGE)

PAGE = r"""<!doctype html>
<html lang="bn">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>অসীম স্টুডিও — আনলিমিটেড AI ভিডিও</title>
<link rel="manifest" href="/manifest.json">
<meta name="theme-color" content="#0b1020">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="অসীম স্টুডিও">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="apple-touch-icon" href="/static/icon-192.png">
<link rel="icon" type="image/png" href="/static/icon-192.png">
<style>
  :root{--bg:#0b1020;--card:#141b31;--acc:#7c5cff;--acc2:#00e5c7;--tx:#eef1ff;--mut:#9aa3c7}
  *{box-sizing:border-box}
  body{margin:0;background:radial-gradient(1200px 600px at 80% -10%,#1d2650 0%,var(--bg) 55%);color:var(--tx);font-family:'Segoe UI',Noto Sans Bengali,sans-serif;min-height:100vh}
  .wrap{max-width:880px;margin:0 auto;padding:28px 18px 60px}
  h1{font-size:34px;margin:6px 0 2px;letter-spacing:.5px}
  h1 span{background:linear-gradient(90deg,var(--acc),var(--acc2));-webkit-background-clip:text;background-clip:text;color:transparent}
  .sub{color:var(--mut);margin-bottom:18px;font-size:15px}
  .pill{display:inline-block;background:#00e5c718;color:var(--acc2);border:1px solid #00e5c755;border-radius:99px;padding:4px 12px;font-size:13px;margin-bottom:14px}
  .card{background:var(--card);border:1px solid #26304f;border-radius:16px;padding:20px;margin-bottom:16px;box-shadow:0 10px 30px #0006}
  label{display:block;font-size:14px;color:var(--mut);margin:12px 0 6px}
  textarea{width:100%;min-height:170px;background:#0c1226;color:var(--tx);border:1px solid #2b3559;border-radius:10px;padding:14px;font-size:15px;line-height:1.7;resize:vertical}
  select{width:100%;background:#0c1226;color:var(--tx);border:1px solid #2b3559;border-radius:10px;padding:12px;font-size:15px}
  .row{display:flex;gap:14px}.row>div{flex:1}
  button{margin-top:18px;width:100%;padding:15px;font-size:17px;font-weight:700;border:0;border-radius:12px;cursor:pointer;background:linear-gradient(90deg,var(--acc),#4f8cff);color:#fff;transition:.15s}
  button:hover{filter:brightness(1.12)}button:disabled{opacity:.5;cursor:not-allowed}
  .prog{display:none}.prog.on{display:block}
  .bar{height:14px;background:#0c1226;border-radius:99px;overflow:hidden;border:1px solid #2b3559}
  .fill{height:100%;width:0%;background:linear-gradient(90deg,var(--acc),var(--acc2));transition:width .6s;border-radius:99px}
  .msg{margin-top:10px;color:var(--mut);font-size:14px}
  .done{display:none}.done.on{display:block}
  video{width:100%;border-radius:12px;background:#000;margin-top:8px}
  .dl{display:inline-block;margin-top:10px;padding:11px 18px;border-radius:10px;background:#00e5c718;color:var(--acc2);border:1px solid #00e5c755;text-decoration:none;font-weight:600}
  .err{color:#ff7b8a;font-size:14px;margin-top:10px}
  .hint{font-size:13px;color:var(--mut);margin-top:8px}
  footer{color:#5c6690;font-size:13px;text-align:center;margin-top:26px;line-height:1.8}
</style>
</head>
<body>
<div id="lock" style="display:none;position:fixed;inset:0;background:rgba(7,10,22,.97);z-index:99;align-items:center;justify-content:center;padding:18px">
  <div style="max-width:420px;width:100%;background:#141b31;border:1px solid #26304f;border-radius:18px;padding:26px;text-align:center;box-shadow:0 20px 60px #000a">
    <div style="font-size:44px">♾️</div>
    <h2 style="margin:8px 0 4px">অসীম স্টুডিও</h2>
    <div style="color:#9aa3c7;font-size:14px;margin-bottom:16px">অ্যাক্টিভেশন কোড দিয়ে চালু করো</div>
    <input id="lkcode" placeholder="অ্যাক্টিভেশন কোড (OSH-...)" style="width:100%;background:#0c1226;color:#eef1ff;border:1px solid #2b3559;border-radius:10px;padding:13px;font-size:15px;margin-bottom:10px;text-transform:uppercase">
    <input id="lkname" placeholder="তোমার নাম (ঐচ্ছিক)" style="width:100%;background:#0c1226;color:#eef1ff;border:1px solid #2b3559;border-radius:10px;padding:13px;font-size:15px">
    <button onclick="doActivate()" style="margin-top:6px;width:100%;padding:14px;font-size:16px;font-weight:700;border:0;border-radius:10px;cursor:pointer;background:linear-gradient(90deg,#7c5cff,#4f8cff);color:#fff">🔓 চালু করো</button>
    <div id="lkerr" style="color:#ff7b8a;font-size:13px;margin-top:10px"></div>
    <div style="color:#5c6690;font-size:12px;margin-top:18px">👨‍💻 Creator by: <b style="color:#9aa3c7">Md.Forhad Hossain</b></div>
  </div>
</div>
<div class="wrap">
  <div id="noticeBar" style="display:none;background:linear-gradient(90deg,#7c5cff22,#00e5c718);border:1px solid #7c5cff66;border-radius:14px;padding:12px 16px;margin-bottom:14px;position:relative">
    <div style="font-size:12px;color:#00e5c7;font-weight:700;margin-bottom:3px">📢 অ্যাডমিনের আপডেট <span id="noticeBadge" style="display:none;background:#ff5d76;color:#fff;border-radius:99px;font-size:10px;padding:1px 7px;margin-left:6px">নতুন</span></div>
    <div id="noticeTxt" style="font-size:14px;line-height:1.6;white-space:pre-wrap"></div>
    <div id="noticeMore" style="display:none;font-size:12px;color:#9aa3c7;margin-top:6px;cursor:pointer" onclick="toggleNotices()">আরও দেখো ▾</div>
    <div id="noticeList" style="display:none;margin-top:8px;border-top:1px solid #26304f;padding-top:8px;font-size:13px;color:#9aa3c7"></div>
  </div>
  <div class="pill">♾️ আনলিমিটেড · কোনো ক্রেডিট লিমিট নেই · ১০০% ফ্রি</div>
  <h1>অসীম <span>স্টুডিও</span></h1>
  <div class="sub">গল্প লিখো → ভয়েস + AI ছবি + অ্যানিমেশন দিয়ে ভিডিও তৈরি। যত খুশি ভিডিও, যত দিনই হোক।</div>

  <div class="card">
    <label>📝 তোমার গল্প / স্ক্রিপ্ট (বাংলা বা English)</label>
    <textarea id="story" placeholder="এখানে গল্প লিখো...&#10;&#10;উদাহরণ: পৌষের শীতে, কুয়াশাভরা এক গ্রামের রাত। মাটির ঘরের জানালা দিয়ে ঠান্ডা হাওয়া ঢুকছে। তখন একটা ছোট মেয়ে তার মায়ের কাছে জানতে চায়, অতীতে মানুষ কীভাবে শীত কাটাত? মা হেসে বলল, আগুন আর গল্পের আলোয়..."></textarea>
    <div class="row">
      <div>
        <label>🎙️ কণ্ঠ</label>
        <select id="voice">
          {% for k,v in voices.items() %}<option value="{{k}}" {% if k=='bn-f' %}selected{% endif %}>{{v[1]}}</option>{% endfor %}
        </select>
      </div>
      <div>
        <label>🎨 ছবির স্টাইল</label>
        <select id="style">
          <option value="cinema">সিনেমাটিক (আসল দৃশ্য)</option>
          <option value="docu">ডকুমেন্টারি (পুরনো ছবি)</option>
          <option value="cartoon">কার্টুন</option>
          <option value="paint">ওয়াটারকালার পেইন্টিং</option>
          <option value="anime">অ্যানিমে</option>
        </select>
      </div>
    </div>
    <button id="go" onclick="go()">🎬 ভিডিও বানাও</button>
    <div class="hint">⏱️ প্রতি ছবি ফ্রি সার্ভিসের লিমিটে ~৪৫ সেকেন্ড লাগে — ৫ দৃশ্যের ভিডিওতে মোট ~৪-৬ মিনিট।</div>
  </div>

  <div class="card prog" id="prog">
    <div style="display:flex;justify-content:space-between;font-size:14px;color:var(--mut)">
      <span id="stage">শুরু হচ্ছে...</span><span id="pct">০%</span>
    </div>
    <div class="bar" style="margin-top:8px"><div class="fill" id="fill"></div></div>
    <div class="msg" id="msg"></div>
    <div class="err" id="err"></div>
  </div>

  <div class="card done" id="done">
    <div style="font-weight:700;font-size:18px">✅ তোমার ভিডিও তৈরি!</div>
    <div class="msg" id="meta"></div>
    <video id="player" controls></video>
    <a class="dl" id="dl" download>⬇️ ডাউনলোড করো (MP4)</a>
  </div>

  <footer>
    👨‍💻 Creator by: <b style="color:#eef1ff">Md.Forhad Hossain</b> · <a href="/admin" style="color:#7c5cff;text-decoration:none">🛡️ অ্যাডমিন প্যানেল</a><br>
    ছবি: Pollinations.ai (ফ্রি) · কণ্ঠ: Microsoft neural voices · রেন্ডার: local FFmpeg<br>
    কোনো অ্যাকাউন্ট নেই, কোনো ক্রেডিট নেই — যত খুশি ভিডিও বানাও।
  </footer>
</div>
<script>
if('serviceWorker' in navigator){window.addEventListener('load',()=>navigator.serviceWorker.register('/sw.js').catch(()=>{}));}
let timer=null;
function bn(n){return String(n).replace(/\d/g,d=>"০১২৩৪৫৬৭৮৯"[d])}
async function go(){
  const story=document.getElementById('story').value.trim();
  const err=document.getElementById('err'); err.textContent='';
  if(story.length<20){err.textContent='গল্পটা একটু বড় লিখো (অন্তত ২০ অক্ষর)।';return}
  document.getElementById('go').disabled=true;
  document.getElementById('done').classList.remove('on');
  document.getElementById('prog').classList.add('on');
  try{
    const r=await fetch('/api/generate',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({story,voice:document.getElementById('voice').value,style:document.getElementById('style').value,license:localStorage.getItem('oshimo_code')||''})});
    const d=await r.json();
    if(r.status===403&&d.locked){localStorage.removeItem('oshimo_code');showLock(d.error);document.getElementById('go').disabled=false;return}
    if(!r.ok){err.textContent=d.error||'সমস্যা হয়েছে';document.getElementById('go').disabled=false;return}
    timer=setInterval(()=>poll(d.id),2000);
  }catch(e){err.textContent='সংযোগ সমস্যা: '+e;document.getElementById('go').disabled=false}
}
async function poll(id){
  try{
    const r=await fetch('/api/status/'+id); const d=await r.json();
    document.getElementById('fill').style.width=(d.progress||0)+'%';
    document.getElementById('pct').textContent=bn(d.progress||0)+'%';
    document.getElementById('msg').textContent=d.message||'';
    document.getElementById('stage').textContent={queued:'কিউ',voice:'🎙️ কণ্ঠ',images:'🎨 ছবি',video:'🎬 ভিডিও',done:'সম্পন্ন',error:'সমস্যা'}[d.status]||'...';
    if(d.status==='done'){
      clearInterval(timer);timer=null;
      document.getElementById('go').disabled=false;
      document.getElementById('done').classList.add('on');
      document.getElementById('player').src=d.video;
      document.getElementById('dl').href=d.video;
      document.getElementById('meta').textContent=`দৈর্ঘ্য ${bn(d.duration)} সেকেন্ড · ${bn(d.scenes)}টি দৃশ্য`;
      document.getElementById('done').scrollIntoView({behavior:'smooth'});
    }
    if(d.status==='error'){
      clearInterval(timer);timer=null;
      document.getElementById('go').disabled=false;
      document.getElementById('err').textContent=d.message||'সমস্যা হয়েছে';
    }
  }catch(e){}
}
function showLock(msg){const l=document.getElementById('lock');l.style.display='flex';if(msg)document.getElementById('lkerr').textContent=msg;}
function hideLock(){document.getElementById('lock').style.display='none';}
let NOTICES=[],seenTs=+(localStorage.getItemshimo_seen_notice')||0);
function renderNotices(ns){
  NOTICES=ns||[];
  const bar=document.getElementById('noticeBar');
  if(!NOTICES.length){bar.style.display='none';return}
  bar.style.display='block';
  document.getElementById('noticeTxt').textContent=NOTICES[0].text;
  const unseen=NOTICES.some(n=>n.ts>seenTs);
  document.getElementById('noticeBadge').style.display=unseen?'inline-block':'none';
  if(unseen){localStorage.setItem('oshimo_seen_notice',String(Date.now()))}
  document.getElementById('noticeMore').style.display=NOTICES.length>1?'block':'none';
  document.getElementById('noticeList').innerHTML=NOTICES.slice(1).map(n=>'• '+n.text+' <span style="color:#5c6690">('+new Date(n.ts*1000).toLocaleDateString('bn-BD')+')</span>').join('<br style="margin:4px 0">');
}
function toggleNotices(){const el=document.getElementById('noticeList');el.style.display=el.style.display==='none'?'block':'none';}
async function loadNotices(){
  try{const r=await fetch('/api/notices');const d=await r.json();renderNotices(d.notices||[]);}catch(e){}
}
async function checkLicense(){
  const c=localStorage.getItem('oshimo_code');
  if(!c){showLock();return;}
  try{
    const r=await fetch('/api/verify',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:c})});
    const d=await r.json();
    if(d.valid){hideLock();renderNotices(d.notices||NOTICES);return;}
    localStorage.removeItem('oshimo_code');
    showLock((d.revoked?'তোমাকে সরিয়ে দেওয়া হয়েছে — অ্যাডমিনের কাছ থেকে নতুন কোড নাও।':'কোডটি বাতিল হয়েছে — অ্যাডমিনের কাছ থেকে নতুন কোড নাও।'));
  }catch(e){hideLock();}
}
async function doActivate(){
  const code=document.getElementById('lkcode').value.trim().toUpperCase();
  const name=document.getElementById('lkname').value.trim();
  const err=document.getElementById('lkerr');err.textContent='';
  if(code.length<8){err.textContent='কোডটা ঠিকমতো লিখো।';return;}
  try{
    const r=await fetch('/api/activate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code,name})});
    const d=await r.json();
    if(!r.ok||!d.ok){err.textContent=d.error||'কোড গ্রহণ করা হয়নি।';return;}
    localStorage.setItem('oshimo_code',code);
    hideLock();
  }catch(e){err.textContent='সার্ভারে যোগাযোগ হয়নি।';}
}
checkLicense();
loadNotices();
setInterval(checkLicense,20000);
setInterval(loadNotices,20000);
</script>
</body>
</html>"""

ADMIN_PAGE = r"""<!doctype html>
<html lang="bn"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>অ্যাডমিন — অসীম স্টুডিও</title>
<style>
:root{--bg:#0b1020;--card:#141b31;--acc:#7c5cff;--acc2:#00e5c7;--tx:#eef1ff;--mut:#9aa3c7}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 80% -10%,#1d2650 0%,var(--bg) 55%);color:var(--tx);font-family:'Segoe UI','Noto Sans Bengali',sans-serif}
.wrap{max-width:960px;margin:0 auto;padding:26px 16px 60px}
h1{font-size:26px;margin:0 0 4px}.mut{color:var(--mut);font-size:14px}
.card{background:var(--card);border:1px solid #26304f;border-radius:16px;padding:18px;margin-bottom:16px}
input{background:#0c1226;color:var(--tx);border:1px solid #2b3559;border-radius:10px;padding:12px;font-size:15px}
button{cursor:pointer;border:0;border-radius:10px;padding:12px 18px;font-weight:700;font-size:15px;background:linear-gradient(90deg,var(--acc),#4f8cff);color:#fff}
button.gh{background:#0c1226;border:1px solid #2b3559;color:var(--mut);font-weight:500;padding:7px 12px;font-size:13px}
.stats{display:flex;gap:12px;flex-wrap:wrap}
.st{flex:1;min-width:140px;background:#0c1226;border:1px solid #2b3559;border-radius:12px;padding:14px}
.st b{font-size:26px;display:block;margin-top:4px}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{padding:10px 8px;border-bottom:1px solid #26304f;text-align:left}
th{color:var(--mut);font-weight:500}
.badge{padding:3px 10px;border-radius:99px;font-size:12px}
.g{background:#00e5c718;color:#00e5c7}.y{background:#ffd16618;color:#ffd166}.r{background:#ff5c7a18;color:#ff7b8a}
.cnt{background:#ff5c7a;color:#fff;border-radius:99px;padding:1px 8px;font-size:12px;margin-left:6px}
code{background:#0c1226;padding:3px 8px;border-radius:6px;font-size:13px;word-break:break-all}
a{color:var(--acc2)}
#made code{display:inline-block;margin:3px 4px 3px 0}
</style></head><body><div class="wrap">
<h1>🛡️ অ্যাডমিন প্যানেল</h1>
<div class="mut">অসীম স্টুডিও · 👨‍💻 Creator by <b>Md.Forhad Hossain</b> · <a href="/">← অ্যাপে ফিরো</a></div>

<div class="card" id="loginBox" style="margin-top:18px;max-width:430px">
  <div class="mut" style="margin-bottom:10px">মাস্টার কোড দিয়ে লগইন করো</div>
  <input id="mst" type="password" placeholder="মাস্টার কোড" style="width:100%" onkeydown="if(event.key==='Enter')login()">
  <button onclick="login()" style="margin-top:10px;width:100%">লগইন</button>
  <div id="lerr" style="color:#ff7b8a;font-size:13px;margin-top:8px"></div>
</div>

<div id="dash" style="display:none">
  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
      <div>🔔 নতুন অ্যাক্টিভেশন <span class="cnt" id="newCnt">০</span></div>
      <button class="gh" onclick="seen()">সব পড়া হয়েছে ✓</button>
    </div>
    <div id="notif" class="mut" style="margin-top:10px">কোনো নতুন অ্যাক্টিভেশন নেই।</div>
  </div>

  <div class="card">
    <b>🔗 বন্ধুকে রেফার করো</b>
    <div style="display:flex;gap:10px;margin-top:10px;flex-wrap:wrap">
      <input id="refName" placeholder="বন্ধুর নাম" style="flex:1;min-width:160px">
      <button onclick="doRefer()">🎟️ কোড তৈরি + মেসেজ</button>
    </div>
    <div class="mut" style="margin-top:8px">কোড তৈরি হবে → শেয়ার মেসেজ কপি করে হোয়াটসঅ্যাপে পাঠাও → বন্ধু ওই কোড দিয়ে চালু করবে। বন্ধু ঢুকলে এখানে 🔔 দেখবে।</div>
    <div id="refOut" style="margin-top:12px"></div>
  </div>

  <div class="card">
    <b>📢 আপডেট / নোটিশ পাঠাও (সব ইউজার দেখবে)</b>
    <textarea id="noticeTxt" placeholder="যেমন: নতুন ভয়েস যোগ হয়েছে! / কাল রাত ১০টা থেকে সার্ভার আপডেটের জন্য অ্যাপ বন্ধ থাকবে।" style="width:100%;min-height:80px;background:#0c1226;color:var(--tx);border:1px solid #2b3559;border-radius:10px;padding:12px;font-size:15px;margin-top:10px;resize:vertical"></textarea>
    <button onclick="sendNotice()" style="margin-top:8px">📤 সবাইকে পাঠাও</button>
    <div id="noticeList2" class="mut" style="margin-top:12px"></div>
  </div>

  <div class="stats" style="margin-bottom:16px">
    <div class="st"><span class="mut">মোট কোড</span><b id="sTotal">০</b></div>
    <div class="st"><span class="mut">সক্রিয় ইউজার</span><b id="sActive" style="color:#00e5c7">০</b></div>
    <div class="st"><span class="mut">অব্যবহৃত</span><b id="sUnused" style="color:#ffd166">০</b></div>
    <div class="st"><span class="mut">বাতিল</span><b id="sRev" style="color:#ff7b8a">০</b></div>
  </div>

  <div class="card">
    <b>➕ নতুন অ্যাক্টিভেশন কোড তৈরি</b>
    <div style="display:flex;gap:10px;margin-top:10px;flex-wrap:wrap">
      <input id="gCount" type="number" value="5" min="1" max="20" style="width:90px">
      <input id="gNote" placeholder="কার জন্য? (যেমন: রাহুল)" style="flex:1;min-width:180px">
      <button onclick="gen()">তৈরি করো</button>
    </div>
    <div id="made" style="margin-top:12px"></div>
  </div>

  <div class="card">
    <b>📋 সব কোড</b>
    <div style="overflow-x:auto;margin-top:8px">
    <table><thead><tr><th>কোড</th><th>নাম/নোট</th><th>স্ট্যাটাস</th><th>সময়</th><th>একশন</th></tr></thead>
    <tbody id="rows"><tr><td colspan="5" class="mut">লোড হচ্ছে...</td></tr></tbody></table>
    <div class="mut" style="margin-top:10px;font-size:13px">🗑️ <b>বাদ দাও</b> চাপলে ইউজারের কোড সাথে সাথে বাতিল হবে — তার অ্যাপ ২০ সেকেন্ডের মধ্যে লক হয়ে যাবে।</div>
    </div>
  </div>
</div>
</div>
<script>
const bn=n=>String(n).replace(/\d/g,d=>"০১২৩৪৫৬৭৮৯"[d]);
const ts=t=>t?new Date(t*1000).toLocaleString('bn-BD'):'—';
async function api(p,b){
  const r=await fetch(p,{method:b?'POST':'GET',headers:b?{'Content-Type':'application/json'}:undefined,body:b?JSON.stringify(b):undefined});
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.error||'সমস্যা হয়েছে');
  return d;
}
async function login(){
  try{
    const d=await api('/api/admin/login',{master:document.getElementById('mst').value.trim()});
    if(d.ok)refresh();
  }catch(e){document.getElementById('lerr').textContent=e.message;}
}
function appUrl(){return location.origin+'/';}
async function copyShare(){
  try{await navigator.clipboard.writeText(appUrl());alert('✅ লিংক কপি হয়েছে — এখন যাকে পাঠাবে সেখানে পেস্ট করো।');}
  catch(e){prompt('কপি করো:',appUrl());}
}
async function shareMsg(){
  const txt='♾️ অসীম স্টুডিও — আনলিমিটেড AI ভিডিও মেকার!\n\n📲 অ্যাপ খোলো:\n'+appUrl()+'\n\n🔓 অ্যাক্টিভেশন কোড ছাড়া চলবে না — কোড নিতে আমাকে (Md.Forhad Hossain) জানাও।';
  try{await navigator.clipboard.writeText(txt);alert('✅ মেসেজ কপি হয়েছে — হোয়াটসঅ্যাপ/ফেসবুকে পেস্ট করে পাঠাও।');}
  catch(e){prompt('কপি করো:',txt);}
}
async function refresh(){
  try{
    const d=await api('/api/admin/stats');
    document.getElementById('loginBox').style.display='none';
    document.getElementById('dash').style.display='block';
    document.getElementById('lerr').textContent='';
    document.getElementById('sTotal').textContent=bn(d.total);
    document.getElementById('sActive').textContent=bn(d.active);
    document.getElementById('sUnused').textContent=bn(d.unused);
    document.getElementById('sRev').textContent=bn(d.revoked);
    document.getElementById('newCnt').textContent=bn(d.new);
    const news=d.recent.filter(x=>x.activated);
    document.getElementById('notif').innerHTML = news.length
      ? news.slice(0,6).map(x=>'🔔 <b>'+(x.user||'?</b>')+'</b> — <code>'+x.code+'</code> <span class="mut">('+ts(x.activated)+')</span>').join('<br>')
      : 'কোনো অ্যাক্টিভেশন নেই।';
    document.getElementById('rows').innerHTML = d.recent.map(x=>{
      const cls=x.status==='active'?'g':x.status==='revoked'?'r':'y';
      const lbl=x.status==='active'?'সক্রিয়':x.status==='revoked'?'বাতিল':'অব্যবহৃত';
      const act=x.status==='active'
        ? '<button class="gh" style="color:#ff7b8a;border-color:#ff5c7a55" onclick="kick(\''+x.code+'\',\''+(x.user||'').replace(/'/g,"")+'\')">🗑️ বাদ দাও</button>'
        : x.status==='revoked'
          ? '<button class="gh" onclick="act(\''+x.code+'\',\'reset\')">ফিরিয়ে আনো</button>'
          : '<button class="gh" onclick="act(\''+x.code+'\',\'revoke\')">বাতিল</button>';
      return '<tr><td><code>'+x.code+'</code></td><td>'+(x.user||x.note||'—')+'</td><td><span class="badge '+cls+'">'+lbl+'</span></td><td class="mut">'+ts(x.activated||0)+'</td><td>'+act+'</td></tr>';
    }).join('') || '<tr><td colspan="5" class="mut">এখনো কোড তৈরি হয়নি। উপর থেকে নতুন কোড তৈরি করো।</td></tr>';
    const ns=d.notices||[];
    document.getElementById('noticeList2').innerHTML = ns.length
      ? '<b style="color:#eef1ff">📢 এখন যেসব আপডেট লাইভ:</b><br>'+ns.map(n=>
          '<div style="margin-top:6px;display:flex;gap:8px;align-items:start"><span style="flex:1">• '+n.text.replace(/</g,'&lt;')+' <span style="color:#5c6690;font-size:12px">('+ts(n.ts)+')</span></span>'+
          '<button class="gh" onclick="delNotice(\''+n.id+'\')" style="padding:3px 8px;font-size:11px">✕</button></div>')
        .join('')
      : 'এখনো কোনো আপডেট পাঠানো হয়নি।';
  }catch(e){/* stay on login */}
}
async function gen(){
  try{
    const d=await api('/api/admin/codes',{count:+document.getElementById('gCount').value||5,note:document.getElementById('gNote').value});
    document.getElementById('made').innerHTML='✅ তৈরি হলো:<br>'+d.codes.map(c=>'<code>'+c+'</code>').join(' ');
    refresh();
  }catch(e){alert(e.message);}
}
async function act(code,a){try{await api('/api/admin/action',{code:code,act:a});refresh();}catch(e){alert(e.message);}}
async function kick(code,user){
  if(!confirm('"'+(user||code)+'"-কে বাদ দিতে চাও? তার অ্যাপ সাথে সাথে বন্ধ হবে।'))return;
  try{await api('/api/admin/kick',{code:code});refresh();}catch(e){alert(e.message);}
}
async function doRefer(){
  const name=document.getElementById('refName').value.trim();
  try{
    const d=await api('/api/admin/refer',{name:name});
    const url=location.origin+'/';
    const txt='♾️ অসীম স্টুডিও — আনলিমিটেড AI ভিডিও মেকার!\n\n📲 অ্যাপ খোলো:\n'+url+'\n\n🔑 তোমার অ্যাক্টিভেশন কোড:\n'+d.code+'\n\n(কোডটা লিখে "চালু করো" চাপো — ব্যস!)\n— Md.Forhad Hossain';
    document.getElementById('refOut').innerHTML=
      '<div style="background:#0c1226;border:1px solid #2b3559;border-radius:12px;padding:14px">'+
      '<div class="mut">নতুন কোড '+(d.friend?'('+d.friend+')':'')+':</div>'+
      '<div style="font-size:20px;font-weight:700;letter-spacing:1px;margin:6px 0"><code style="font-size:18px">'+d.code+'</code></div>'+
      '<button onclick="copyRef(\''+d.code+'\')" style="margin-top:6px">💬 শেয়ার মেসেজ কপি</button>'+
      '<div style="font-size:12px;color:#5c6690;margin-top:8px">মেসেজে লিংক + কোড দুটোই থাকবে — বন্ধু পেস্ট করলেই কাজ শেষ</div>'+
      '</div>';
    document.getElementById('refName').value='';
    refresh();
  }catch(e){alert(e.message);}
}
async function copyRef(code){
  const url=location.origin+'/';
  const txt='♾️ অসীম স্টুডিও — আনলিমিটেড AI ভিডিও মেকার!\n\n📲 অ্যাপ খোলো:\n'+url+'\n\n🔑 তোমার অ্যাক্টিভেশন কোড:\n'+code+'\n\n(কোডটা লিখে "চালু করো" চাপো — ব্যস!)\n— Md.Forhad Hossain';
  try{await navigator.clipboard.writeText(txt);alert('✅ শেয়ার মেসেজ কপি হয়েছে — হোয়াটসঅ্যাপে পেস্ট করে পাঠাও।');}
  catch(e){prompt('কপি করো:',txt);}
}
async function sendNotice(){
  const t=document.getElementById('noticeTxt').value.trim();
  if(t.length<3){alert('আপডেটটা লেখো');return;}
  try{
    await api('/api/admin/notice',{act:'add',text:t});
    document.getElementById('noticeTxt').value='';
    refresh();
    alert('✅ পাঠানো হয়েছে — সব ইউজারের অ্যাপে এখনই দেখাবে।');
  }catch(e){alert(e.message);}
}
async function delNotice(id){
  try{await api('/api/admin/notice',{act:'del',id:id});refresh();}catch(e){alert(e.message);}
}
async function seen(){try{await api('/api/admin/seen',{});refresh();}catch(e){}}
refresh();
setInterval(refresh,15000);
</script>
</body></html>"""

PORT = int(os.environ.get("PORT", "7860"))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)
