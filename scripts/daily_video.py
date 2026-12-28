#!/usr/bin/env python3
"""Daily quick-lesson video builder for Self-Assembly Lab.

Modeled on the hyperscale-prep Learn (Socratic) builder: 1280x720 dark slide
cards (Pillow + Inter), Kokoro TTS narration, ffmpeg H.264 + AAC with a soft
caption track, a WebVTT caption file and a poster PNG.

Turns a small lesson spec for one day (YAML or JSON) into:
  * scripts/video-work/<date>/   render cache: slides, TTS cache, narration.wav,
                                 captions.vtt, script.txt, poster.png, daily-<date>.mp4
  * public/videos/<date>-poster.png and public/videos/<date>.vtt   (committed)
  * GitHub Release asset daily-<date>.mp4 on tag daily-videos-v1
and prints a ready-to-paste MDX <video> snippet for content/latest/<date>.mdx.

Usage (through the wrapper, which uses the Kokoro venv):
  scripts/daily-video check   SPEC|DATE
  scripts/daily-video render  SPEC|DATE
  scripts/daily-video publish SPEC|DATE     # copy poster/VTT, upload, verify
  scripts/daily-video verify  SPEC|DATE [--live]
  scripts/daily-video snippet SPEC|DATE
  scripts/daily-video build   SPEC|DATE     # check + render + copy poster/VTT + snippet
  scripts/daily-video ship    SPEC|DATE     # build + upload + verify

DATE (YYYY-MM-DD) resolves to scripts/video-specs/DATE.yaml|.yml|.json.
See scripts/daily-video.README.md for the spec format.
"""
import argparse, datetime, hashlib, json, os, re, shutil, subprocess, sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HERE = REPO / "scripts"
SPECS = HERE / "video-specs"
WORK = HERE / "video-work"                 # gitignored render cache
PUBLIC_DIR = REPO / "public"
VIDEOS = PUBLIC_DIR / "videos"
LEXICON = HERE / "video-lexicon.yaml"      # optional pronunciation fixes
TTS_HOME = Path(os.environ.get("LEARN_TTS_HOME", "/home/box/learn-tts"))
GH_REPO = os.environ.get("DAILY_GH_REPO", "caretak3r/self-assembly-lab")
TAG = os.environ.get("DAILY_RELEASE_TAG", "daily-videos-v1")
VOICE = os.environ.get("LEARN_VOICE", "af_heart")
SPEED = float(os.environ.get("LEARN_SPEED", "1.0"))
BASE = "/self-assembly-lab"
SITE = "https://silent.engineer" + BASE
W, H = 1280, 720
SR = 24000
KINDS = ("title", "question", "answer", "diagram", "recap", "points")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---------------------------------------------------------------- helpers

def die(msg):
    print("ERROR: " + msg, file=sys.stderr); sys.exit(1)

def load_spec_file(p):
    p = Path(p)
    text = p.read_text()
    if p.suffix.lower() == ".json":
        return json.loads(text)
    import yaml
    return yaml.safe_load(text)

def resolve_spec(target):
    """Return (spec_path, date_or_None). target is a path or a YYYY-MM-DD date."""
    p = Path(target)
    if p.suffix.lower() in (".yaml", ".yml", ".json") or p.exists():
        if not p.exists(): die("spec not found: %s" % target)
        return p, None
    if DATE_RE.match(target):
        for ext in (".yaml", ".yml", ".json"):
            c = SPECS / (target + ext)
            if c.exists(): return c, target
        die("no spec for %s in %s (expected %s.yaml or .json)" % (target, SPECS.relative_to(REPO), target))
    die("give a spec path (.yaml/.yml/.json) or a date YYYY-MM-DD, got %r" % target)

def strip_md(s):
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", str(s))
    return s.replace("**", "").replace(chr(96), "").replace("*", "").strip()

def sentences(text):
    text = " ".join(text.split())
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"'(])", text)
    return [p.strip() for p in parts if p.strip()]

def fmt_ts(t):
    h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return "%02d:%02d:%06.3f" % (h, m, s)

def mmss(t):
    r = int(round(t % 60))
    return "%d:%02d" % (int(t // 60) + (1 if r == 60 else 0), 0 if r == 60 else r)

def pretty_date(date):
    d = datetime.date.fromisoformat(date)
    return d.strftime("%B ") + str(d.day) + d.strftime(", %Y")

def work_dir(date):
    return WORK / date

def video_name(date):
    return "daily-%s.mp4" % date

def video_url(date):
    return "https://github.com/%s/releases/download/%s/%s" % (GH_REPO, TAG, video_name(date))

# ---------------------------------------------------------------- check

def beat_kind(b):
    return b.get("slide") or b.get("type") or b.get("kind")

def diagram_path(b):
    """Resolve a diagram image given relative to public/ (or public/<path>)."""
    raw = b.get("image") or b.get("png") or b.get("src")
    if not raw: return None
    raw = str(raw).strip()
    if raw.startswith(BASE + "/"): raw = raw[len(BASE) + 1:]
    raw = raw.lstrip("/")
    if raw.startswith("public/"): raw = raw[len("public/"):]
    return (PUBLIC_DIR / raw).resolve()

def inside_public(p):
    try:
        Path(p).relative_to(PUBLIC_DIR.resolve()); return True
    except ValueError:
        return False

def check(target, quiet=False):
    path, date_arg = resolve_spec(target)
    spec = load_spec_file(path)
    errs, warns = [], []
    if not isinstance(spec, dict): die("%s: spec must be a mapping" % path)
    date = str(spec.get("date") or date_arg or "")
    if not DATE_RE.match(date):
        errs.append("spec needs date: YYYY-MM-DD (or pass the date as the target)")
    else:
        try: datetime.date.fromisoformat(date)
        except ValueError: errs.append("date %s is not a real calendar date" % date)
    if date_arg and date and date_arg != date:
        errs.append("spec date %s does not match requested date %s" % (date, date_arg))
    if not spec.get("title"): errs.append("spec needs title")
    beats = spec.get("beats", spec.get("video"))
    if not isinstance(beats, list) or not beats:
        errs.append("spec needs a non-empty beats: list")
        beats = []
    nq = 0
    for i, b in enumerate(beats):
        if not isinstance(b, dict): errs.append("beats[%d] must be a mapping" % i); continue
        k = beat_kind(b)
        b["slide"] = k
        if k not in KINDS: errs.append("beats[%d]: unknown beat type %r (use %s)" % (i, k, ", ".join(KINDS))); continue
        if k == "question":
            nq += 1
            if not b.get("q"): errs.append("beats[%d] question needs q" % i)
            try:
                pz = int(b.get("pause", 6))
                if not 0 <= pz <= 30: errs.append("beats[%d] pause must be 0-30 seconds" % i)
            except (TypeError, ValueError):
                errs.append("beats[%d] pause must be an integer" % i)
        if k in ("answer", "recap", "points") and not (b.get("heading") or b.get("bullets")):
            errs.append("beats[%d] %s needs heading and/or bullets" % (i, k))
        if k == "diagram":
            p = diagram_path(b)
            if p is None: errs.append("beats[%d] diagram needs image (path under public/)" % i)
            elif not inside_public(p): errs.append("beats[%d] diagram image must live under public/: %s" % (i, p))
            elif not p.exists(): errs.append("beats[%d] diagram image not found: %s" % (i, p.relative_to(REPO)))
        if not (b.get("say") or b.get("q")):
            warns.append("beats[%d] %s has no say text (slide will be silent)" % (i, k))
    if beats and isinstance(beats[0], dict) and beat_kind(beats[0]) != "title":
        warns.append("first beat is not a title (poster uses a generated title card)")
    if nq == 0: warns.append("no question beats; the Socratic pause is what makes it a quick lesson")
    if beats and isinstance(beats[-1], dict) and beat_kind(beats[-1]) != "recap":
        warns.append("last beat is not a recap")
    words = sum(len(strip_md(b.get("say") or b.get("q") or "").split()) for b in beats if isinstance(b, dict))
    pauses = 0
    for b in beats:
        if isinstance(b, dict) and beat_kind(b) == "question":
            try: pauses += max(0, int(b.get("pause", 6)))
            except (TypeError, ValueError): pass
    est = words / 2.55 + pauses + len(beats) * 1.1
    if est > 365: warns.append("estimated length %.0fs is long for a quick lesson (%d words)" % (est, words))
    spec["date"] = date; spec["beats"] = beats; spec["_path"] = str(path)
    for e in errs: print("ERR  " + e)
    if not quiet:
        for w in warns: print("warn " + w)
    if errs: die("%s: %d error(s)" % (path, len(errs)))
    if not quiet:
        print("%s check ok: %d beats, %d question(s), ~%d spoken words, est. %s" % (date, len(beats), nq, words, mmss(est)))
    return spec

# ---------------------------------------------------------------- slides

FONT_DIR = Path("/usr/share/fonts/truetype")
def font(size, weight="Regular", mono=False):
    from PIL import ImageFont
    if mono:
        return ImageFont.truetype(str(FONT_DIR / "dejavu/DejaVuSansMono.ttf"), size)
    static = TTS_HOME / "fonts" / ("Inter-%s.ttf" % weight)
    if static.exists():
        return ImageFont.truetype(str(static), size)
    return ImageFont.truetype(str(FONT_DIR / ("dejavu/DejaVuSans%s.ttf" % ("-Bold" if weight == "Bold" else ""))), size)

BG = (13, 17, 23); FG = (230, 237, 243); DIM = (139, 148, 158); ACC = (88, 166, 255); WARN = (240, 180, 80); OK = (63, 185, 80)

def wrap(draw, text, f, maxw):
    lines = []
    for para in str(text).split("\n"):
        cur = ""
        for word in para.split():
            t = (cur + " " + word).strip()
            if draw.textlength(t, font=f) <= maxw: cur = t
            else:
                if cur: lines.append(cur)
                cur = word
        lines.append(cur)
    return lines

def base_canvas(spec, idx, total, label=None):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
    d.text((48, 28), "SELF-ASSEMBLY LAB · %s" % pretty_date(spec["date"]).upper(), font=font(18, "SemiBold"), fill=DIM)
    d.text((W - 48, 28), "Daily quick lesson", font=font(18, "SemiBold"), fill=ACC, anchor="ra")
    if label: d.text((48, 74), label, font=font(22, "Bold"), fill=ACC)
    d.rectangle([48, H - 30, W - 48, H - 26], fill=(33, 38, 45))
    if total: d.rectangle([48, H - 30, 48 + int((W - 96) * (idx + 1) / total), H - 26], fill=ACC)
    return im, d

def draw_block(d, lines, f, x, y, fill, lh):
    for ln in lines:
        d.text((x, y), ln, font=f, fill=fill); y += lh
    return y

def fit_text(d, text, maxw, maxh, sizes=(52, 46, 40, 36, 32, 28), weight="Bold"):
    for s in sizes:
        f = font(s, weight); lines = wrap(d, text, f, maxw)
        if len(lines) * int(s * 1.3) <= maxh: return f, lines, int(s * 1.3)
    f = font(sizes[-1], weight); return f, wrap(d, text, f, maxw), int(sizes[-1] * 1.3)

def load_image(p, cache_dir):
    """Open a raster image, or rasterize an SVG (cairosvg, else rsvg-convert)."""
    from PIL import Image
    p = Path(p)
    if p.suffix.lower() == ".svg":
        cache_dir.mkdir(parents=True, exist_ok=True)
        out = cache_dir / (p.stem + ".svg.png")
        if not out.exists() or out.stat().st_mtime < p.stat().st_mtime:
            try:
                import cairosvg
                cairosvg.svg2png(url=str(p), write_to=str(out), output_width=1600, background_color="white")
            except ImportError:
                if not shutil.which("rsvg-convert"):
                    die("diagram %s is an SVG; install cairosvg in the TTS venv "
                        "(pip install cairosvg) or export the figure as PNG" % p.name)
                subprocess.run(["rsvg-convert", "-w", "1600", "-b", "white", "-o", str(out), str(p)], check=True)
        return Image.open(out)
    return Image.open(p)

def render_slide(spec, b, idx, total, qnum=None, countdown=None, poster_dur=None, cache_dir=None):
    from PIL import Image
    kind = b["slide"]
    if kind == "title":
        im, d = base_canvas(spec, idx, total)
        d.text((80, 200), pretty_date(spec["date"]), font=font(30, "SemiBold"), fill=ACC)
        f, lines, lh = fit_text(d, strip_md(b.get("heading") or spec["title"]), W - 160, 220, (64, 56, 48, 42))
        y = draw_block(d, lines, f, 80, 250, FG, lh)
        if b.get("sub"):
            f2 = font(28); draw_block(d, wrap(d, strip_md(b["sub"]), f2, W - 160), f2, 80, y + 24, DIM, 38)
        if poster_dur:
            d.rounded_rectangle([80, H - 150, 560, H - 90], radius=12, fill=(31, 111, 235))
            d.text((104, H - 135), "▶  Narrated quick lesson · %s" % mmss(poster_dur), font=font(22, "SemiBold"), fill=(255, 255, 255))
        return im
    if kind == "question":
        im, d = base_canvas(spec, idx, total, "QUESTION %d" % qnum)
        f, lines, lh = fit_text(d, strip_md(b["q"]), W - 160, 360)
        y = 150 + max(0, (380 - len(lines) * lh) // 2)
        draw_block(d, lines, f, 80, y, FG if countdown is None else DIM, lh)
        if countdown is not None:
            d.rounded_rectangle([80, H - 170, W - 80, H - 70], radius=16, fill=(22, 27, 34), outline=WARN, width=2)
            d.text((110, H - 138), "Pause and think — answer it out loud before I do.", font=font(30, "SemiBold"), fill=WARN)
            d.text((W - 110, H - 150), str(countdown), font=font(64, "Bold"), fill=WARN, anchor="ra")
        return im
    if kind == "diagram":
        im, d = base_canvas(spec, idx, total, strip_md(b.get("heading", "Look at the figure")).upper())
        p = diagram_path(b)
        cap_h = 40 if b.get("caption") else 0
        if p and p.exists() and inside_public(p):
            dg = load_image(p, cache_dir or work_dir(spec["date"]))
            if dg.mode in ("RGBA", "LA", "P"):
                dg = dg.convert("RGBA")
                bg = Image.new("RGBA", dg.size, (255, 255, 255, 255)); bg.alpha_composite(dg); dg = bg
            dg = dg.convert("RGB")
            maxw, maxh = W - 96, H - 200 - cap_h
            sc = min(maxw / dg.width, maxh / dg.height)
            dg = dg.resize((max(1, int(dg.width * sc)), max(1, int(dg.height * sc))), Image.LANCZOS)
            top = 112 + max(0, (maxh - dg.height) // 2)
            im.paste(dg, ((W - dg.width) // 2, top))
        if b.get("caption"):
            f = font(22, "Medium")
            line = wrap(d, strip_md(b["caption"]), f, W - 96)[0]
            d.text((W // 2, H - 44), line, font=f, fill=DIM, anchor="mb")
        return im
    # answer / recap / points
    label = {"answer": "REASONING", "recap": "RECAP", "points": None}.get(kind)
    im, d = base_canvas(spec, idx, total, label or strip_md(b.get("kicker", "")).upper() or None)
    y = 118
    if b.get("heading"):
        f, lines, lh = fit_text(d, strip_md(b["heading"]), W - 160, 130, (44, 40, 36, 32))
        y = draw_block(d, lines, f, 80, y, FG, lh) + 18
    bullets = [strip_md(x) for x in b.get("bullets", []) or []]
    wrapped, fb, lh, need = [], font(24, "Medium"), 32, 0
    for size in (36, 34, 32, 30, 28, 26, 24):
        fb = font(size, "Medium"); lh = int(size * 1.35)
        wrapped = [wrap(d, x, fb, W - 220) for x in bullets]
        need = sum(len(w_) * lh + 22 for w_ in wrapped)
        if need <= H - 70 - y: break
    y += max(0, (H - 70 - y - need) // 3)
    for w_ in wrapped:
        d.ellipse([92, y + lh // 2 - 5, 102, y + lh // 2 + 5], fill=ACC)
        y = draw_block(d, w_, fb, 124, y, FG, lh) + 22
    return im

# ---------------------------------------------------------------- tts

_kokoro = None
def tts(text, cache):
    import soundfile as sf
    global _kokoro
    lex = {}
    if LEXICON.exists():
        import yaml
        lex = yaml.safe_load(LEXICON.read_text()) or {}
    spoken = text
    for k, v in lex.items():
        spoken = re.sub(r"(?<![\w-])" + re.escape(str(k)) + r"(?![\w-])", str(v), spoken)
    key = hashlib.sha1(("%s|%s|%s" % (VOICE, SPEED, spoken)).encode()).hexdigest()[:16]
    f = cache / (key + ".wav")
    if f.exists():
        a, _ = sf.read(str(f), dtype="float32"); return a
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        for m in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
            if not (TTS_HOME / "models" / m).exists(): die("missing %s (LEARN_TTS_HOME=%s)" % (TTS_HOME / "models" / m, TTS_HOME))
        _kokoro = Kokoro(str(TTS_HOME / "models/kokoro-v1.0.onnx"), str(TTS_HOME / "models/voices-v1.0.bin"))
    a, sr = _kokoro.create(spoken, voice=VOICE, speed=SPEED, lang="en-us")
    assert sr == SR
    sf.write(str(f), a, SR)
    return a.astype("float32")

def cue_split(text, dur, maxc=84):
    """Split one sentence into balanced caption chunks (<= maxc chars each), timed by character share."""
    import math
    words = text.split(); k = max(1, math.ceil(len(text) / maxc))
    target = len(text) / k; chunks, cur = [], ""
    for w_ in words:
        if cur and (len(cur) + 1 + len(w_) > maxc or (len(chunks) < k - 1 and len(cur) >= target)):
            chunks.append(cur); cur = w_
        else:
            cur = (cur + " " + w_).strip()
    if cur: chunks.append(cur)
    tot = sum(len(c) for c in chunks) or 1; t = 0.0; out = []
    for c in chunks:
        d_ = dur * len(c) / tot; out.append((t, t + d_, c)); t += d_
    return out

# ---------------------------------------------------------------- render

def render(spec):
    import numpy as np, soundfile as sf
    date = spec["date"]
    d = work_dir(date); slides = d / "slides"; cache = d / "tts"
    if slides.exists(): shutil.rmtree(slides)
    slides.mkdir(parents=True); cache.mkdir(parents=True, exist_ok=True)
    beats = spec["beats"]
    GAP_S, GAP_SLIDE, LEAD = 0.28, 0.7, 0.4
    audio, frames, cues, script_lines = [], [], [], []
    t = 0.0; qn = 0; total = len(beats)
    def sil(sec): return np.zeros(int(sec * SR), dtype="float32")
    for idx, b in enumerate(beats):
        if b["slide"] == "question": qn += 1
        say = strip_md(b.get("say") or b.get("q") or "")
        p = slides / ("s%03d.png" % idx)
        render_slide(spec, b, idx, total, qnum=qn, cache_dir=d).save(p)
        start = t
        seg = [sil(LEAD)]; t += LEAD
        for snt in sentences(say):
            a = tts(snt, cache); dur = len(a) / SR
            for (s0, s1, c) in cue_split(snt, dur): cues.append((t + s0, t + s1, c))
            seg += [a, sil(GAP_S)]; t += dur + GAP_S
            script_lines.append(snt)
        seg.append(sil(GAP_SLIDE)); t += GAP_SLIDE
        audio += seg; frames.append((p, t - start))
        if b["slide"] == "question":
            secs = int(b.get("pause", 6))
            if secs > 0:
                cues.append((t, t + secs, "[Pause and think — %d seconds]" % secs))
                script_lines.append("[Pause and think — %d seconds]" % secs)
                for k in range(secs, 0, -1):
                    pp = slides / ("s%03d_p%d.png" % (idx, k))
                    render_slide(spec, b, idx, total, qnum=qn, countdown=k).save(pp)
                    frames.append((pp, 1.0)); audio.append(sil(1.0)); t += 1.0
    wav = np.concatenate(audio); sf.write(str(d / "narration.wav"), wav, SR)
    total_t = len(wav) / SR
    vtt = ["WEBVTT", ""]
    for i, (s0, s1, c) in enumerate(cues, 1):
        vtt += [str(i), "%s --> %s" % (fmt_ts(s0), fmt_ts(min(s1, total_t))), c, ""]
    (d / "captions.vtt").write_text("\n".join(vtt))
    (d / "script.txt").write_text("\n".join(script_lines) + "\n")
    lines = ["ffconcat version 1.0"]
    for p, dur in frames: lines += ["file '%s'" % p, "duration %.3f" % dur]
    lines += ["file '%s'" % frames[-1][0]]
    (d / "slides.ffconcat").write_text("\n".join(lines) + "\n")
    mp4 = d / video_name(date)
    title = "%s — %s (Self-Assembly Lab daily quick lesson)" % (date, spec["title"])
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(d / "slides.ffconcat"),
           "-i", str(d / "narration.wav"), "-i", str(d / "captions.vtt"),
           "-map", "0:v", "-map", "1:a", "-map", "2:s",
           "-vf", "fps=24,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "28", "-tune", "stillimage",
           "-profile:v", "high", "-x264-params", "keyint=240:min-keyint=24",
           "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "48000",
           "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", "-metadata", "title=" + title,
           "-movflags", "+faststart", "-t", "%.3f" % total_t, str(mp4)]
    subprocess.run(cmd, check=True)
    first = beats[0] if beats[0]["slide"] == "title" else {"slide": "title"}
    render_slide(spec, first, 0, 0, poster_dur=total_t).save(d / "poster.png", optimize=True)
    info = probe(mp4)
    (d / "render.json").write_text(json.dumps(info, indent=2))
    print("%s render -> %s  %s  %.1f MB  %s  audio=%s subs=%s" % (date, mp4.relative_to(REPO), mmss(info["duration"]), info["size"] / 1e6, info["video"], info["audio"], info["subs"]))
    if info["size"] > 15e6: print("   warn: over 15 MB")
    return info

def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size:stream=codec_type,codec_name,width,height,sample_rate",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    j = json.loads(out); st = j["streams"]
    v = next((s for s in st if s["codec_type"] == "video"), {})
    return {"duration": float(j["format"]["duration"]), "size": int(j["format"]["size"]),
            "video": "%s %sx%s" % (v.get("codec_name"), v.get("width"), v.get("height")),
            "audio": next(("%s %sHz" % (s["codec_name"], s["sample_rate"]) for s in st if s["codec_type"] == "audio"), None),
            "subs": next((s["codec_name"] for s in st if s["codec_type"] == "subtitle"), None)}

# ---------------------------------------------------------------- publish assets / snippet

def stage_assets(date):
    d = work_dir(date)
    if not (d / "poster.png").exists() or not (d / "captions.vtt").exists(): die("render %s first" % date)
    VIDEOS.mkdir(parents=True, exist_ok=True)
    shutil.copy(d / "poster.png", VIDEOS / ("%s-poster.png" % date))
    shutil.copy(d / "captions.vtt", VIDEOS / ("%s.vtt" % date))
    print("%s assets -> public/videos/%s-poster.png, public/videos/%s.vtt" % (date, date, date))

def snippet(date):
    d = work_dir(date)
    info = json.loads((d / "render.json").read_text()) if (d / "render.json").exists() else None
    dur = " (%s)" % mmss(info["duration"]) if info else ""
    size = " (%.1f MB)" % (info["size"] / 1e6) if info else ""
    return "\n".join([
        "## Watch: today's quick lesson%s" % dur,
        "",
        '<video controls preload="metadata" playsInline poster="%s/videos/%s-poster.png" style={{width: "100%%", borderRadius: 8, background: "#0d1117"}}>' % (BASE, date),
        '  <source src="%s" type="video/mp4" />' % video_url(date),
        '  <track kind="captions" src="%s/videos/%s.vtt" srcLang="en" label="English" default />' % (BASE, date),
        "</video>",
        "",
        "Captions are on by default (CC button to toggle). If the video won't play inline, [download the MP4](%s)%s." % (video_url(date), size),
    ])

# ---------------------------------------------------------------- upload / verify

def gh(*args, check=True):
    # The box exports a GITHUB_TOKEN that GitHub rejects; gh's stored login (caretak3r) works without it.
    env = dict(os.environ); env.pop("GITHUB_TOKEN", None); env.pop("GH_TOKEN", None)
    r = subprocess.run(["gh", *args], capture_output=True, text=True, env=env)
    if check and r.returncode != 0: die("gh %s failed: %s" % (" ".join(args), (r.stderr or r.stdout).strip()))
    return r

def ensure_release():
    if gh("release", "view", TAG, "-R", GH_REPO, check=False).returncode != 0:
        gh("release", "create", TAG, "-R", GH_REPO, "--title", "Self-Assembly Lab daily quick-lesson videos v1",
           "--notes", "Narrated daily quick-lesson videos embedded by the Latest pages of %s/latest/. Assets are build outputs of scripts/daily_video.py." % SITE)
        print("created release " + TAG)

def upload(date):
    mp4 = work_dir(date) / video_name(date)
    if not mp4.exists(): die("render %s first" % date)
    ensure_release()
    gh("release", "upload", TAG, str(mp4), "-R", GH_REPO, "--clobber")
    print("%s upload -> %s" % (date, video_url(date)))

def verify(date, live=False):
    d = work_dir(date); tmp = d / "downloaded.mp4"
    d.mkdir(parents=True, exist_ok=True)
    code = subprocess.run(["curl", "-sL", "-o", str(tmp), "-w", "%{http_code}", video_url(date)], capture_output=True, text=True).stdout
    ok = code == "200"
    msg = "%s video %s" % (date, code)
    if ok:
        try:
            info = probe(tmp)
        except subprocess.CalledProcessError:
            info = None
        if info is None:
            msg += "  ffprobe failed"; ok = False
        else:
            local = d / video_name(date)
            same = local.exists() and tmp.stat().st_size == local.stat().st_size
            msg += "  %s  %.1f MB  %s  audio=%s subs=%s  matches_local=%s  ffprobe=ok" % (mmss(info["duration"]), info["size"] / 1e6, info["video"], info["audio"], info["subs"], same)
            vtt_path = VIDEOS / ("%s.vtt" % date)
            if vtt_path.exists() and (d / "script.txt").exists():
                vtt = " ".join(l for l in vtt_path.read_text().splitlines() if l and "-->" not in l and not l.isdigit())
                vtt = " ".join(vtt.split())
                missing = [s for s in (d / "script.txt").read_text().splitlines() if s and " ".join(s.split()) not in vtt]
                msg += "  captions_match_script=%s" % (not missing)
                ok = ok and not missing
            ok = ok and same and info["audio"] is not None and info["video"].startswith("h264")
    if live:
        for label, url in (("poster", "%s/videos/%s-poster.png" % (SITE, date)), ("vtt", "%s/videos/%s.vtt" % (SITE, date)), ("page", "%s/latest/%s/" % (SITE, date))):
            pc = subprocess.run(["curl", "-sL", "-o", "/dev/null", "-w", "%{http_code}", url], capture_output=True, text=True).stdout
            msg += "  %s=%s" % (label, pc); ok = ok and pc == "200"
    print(msg + ("" if ok else "  <-- FAIL"))
    return ok

# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "render", "publish", "upload", "verify", "snippet", "build", "ship"])
    ap.add_argument("target", help="spec path (.yaml/.yml/.json) or date YYYY-MM-DD (scripts/video-specs/DATE.yaml)")
    ap.add_argument("--live", action="store_true", help="verify: also check the deployed page, poster and VTT return 200")
    ap.add_argument("--no-upload", action="store_true", help="ship/publish: stage poster/VTT and print the snippet, but skip the release upload")
    a = ap.parse_args()
    if a.command == "check":
        check(a.target); return
    spec = check(a.target, quiet=True); date = spec["date"]
    if a.command == "render":
        render(spec)
    elif a.command == "snippet":
        print(snippet(date))
    elif a.command == "upload":
        upload(date)
    elif a.command == "verify":
        sys.exit(0 if verify(date, a.live) else 1)
    elif a.command in ("publish", "build", "ship"):
        if a.command in ("build", "ship"): render(spec)
        stage_assets(date)
        if a.command in ("publish", "ship") and not a.no_upload: upload(date)
        print("\n--- MDX snippet for content/latest/%s.mdx ---\n%s\n--- end snippet ---" % (date, snippet(date)))
        if a.command in ("publish", "ship") and not a.no_upload:
            sys.exit(0 if verify(date, a.live) else 1)

if __name__ == "__main__":
    main()
