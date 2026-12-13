#!/usr/bin/env python3
"""Builds the curated Bombo Library (version 2): a small hand-picked set for video editing, in the order a
curator chose, with categories and subtypes. Reads curated.json, writes <out>/manifest.json, <out>/starter.json,
<out>/report.md, <out>/index.html (a page to listen to everything) and <out>/audio/*.m4a.

    python3 tools/curated.py [--out site/v2] [--only ID ...]

Every file is checked again on every build, the same way as tools/build.py:
- oga: the OpenGameArt page's License(s) field must say CC0.
- fma: the Free Music Archive track page must link CC0 1.0, say "AI generated? No" and name the file.
- sonicpi: a Sonic Pi sample; its README must still say the samples are Creative Commons 0 and name the original
  (Freesound, CC0), which becomes the source page.
- archive: the archive.org item's licenseurl must be CC0 (publicdomain/zero) or the public domain mark.
- commons: the Wikimedia Commons file must be CC0 or released into the public domain by its author.
- synth: made by tools/synth.py from plain math, CC0 like the rest of this repo.
A file that fails its check is left out and listed in report.md.

Sound: silence trimmed at both ends, effects brought to the same loudness (peak at most -1 dBFS), music and
ambiences loudness-normalized (EBU R128, two passes), AAC in .m4a, mono when the source is mono.
Needs ffmpeg, numpy, scipy.
"""
import argparse
import datetime
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import wave
import zipfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build  # noqa: E402
from build import oga_page, commons, REC_OK, REC_US_ONLY, CC0_URL, PD_URL  # noqa: E402

TODAY = datetime.date.today().isoformat()
CACHE = os.environ.get("BOMBO_CACHE")   # local runs: keep downloaded originals between runs


def get(url):
    """Download (pages are never cached, audio files are when BOMBO_CACHE is set)."""
    audio = url.lower().split("?")[0].endswith(build.AUDIO_EXT + (".zip", ".7z"))
    if CACHE and audio:
        import hashlib
        p = os.path.join(CACHE, hashlib.sha1(url.encode()).hexdigest())
        if os.path.exists(p):
            return open(p, "rb").read()
        data = build.get(url)
        os.makedirs(CACHE, exist_ok=True)
        open(p, "wb").write(data)
        return data
    return build.get(url)
SR = 44100
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
STARTER_MAX_BYTES = 9_000_000


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# MARK: license checks (cached per page)

_oga, _archive = {}, {}


def check_oga(page):
    if page not in _oga:
        title, licenses, author, files = oga_page(page)
        _oga[page] = (licenses, author, files)
        time.sleep(1)
    licenses, author, files = _oga[page]
    if "CC0" not in licenses:
        raise ValueError(f"license {licenses or 'unknown'} on {page}, not CC0")
    return author, files


def check_archive(item):
    if item not in _archive:
        _archive[item] = json.loads(get(f"https://archive.org/metadata/{urllib.parse.quote(item)}"))
    md = _archive[item].get("metadata", {})
    lic = md.get("licenseurl", "") or ""
    if "publicdomain/zero" in lic:
        return "CC0-1.0", CC0_URL, md
    if "publicdomain/mark" in lic:
        return "Public domain", PD_URL, md
    raise ValueError(f"archive.org {item}: licenseurl {lic or 'missing'}, not CC0 / public domain")


SONICPI = "https://raw.githubusercontent.com/sonic-pi-net/sonic-pi/main/etc/samples/"
_fma = {}


def check_fma(page, file_url):
    """Free Music Archive track page: the CC0 1.0 license link, not marked as AI generated, and the file is this
    track's file."""
    if page not in _fma:
        _fma[page] = get(page).decode("utf-8", "replace")
        time.sleep(1)
    s = _fma[page]
    if 'rel="license" href="https://creativecommons.org/publicdomain/zero/1.0/"' not in s:
        raise ValueError(f"{page}: no CC0 1.0 license on the track page")
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s))
    if not re.search(r"AI generated\? No\b", plain):
        raise ValueError(f"{page}: not marked 'AI generated? No'")
    name = urllib.parse.unquote(file_url.rsplit("/", 1)[1])
    if name not in s and urllib.parse.quote(name) not in s and name not in plain:
        raise ValueError(f"{page}: {name} is not this track's file")
    m = re.search(r'property="cc:attributionName">\s*([^<]+?)\s*</a>', s)
    return html.unescape(m.group(1)) if m else None


def check_commons(title):
    d = commons({"action": "query", "titles": title, "prop": "imageinfo|templates", "tllimit": "500",
                 "tlnamespace": "10", "iiprop": "url|extmetadata", "iiextmetadatafilter": "License|Artist"})
    p = d["query"]["pages"][0]
    info = (p.get("imageinfo") or [{}])[0]
    lic = ((info.get("extmetadata") or {}).get("License") or {}).get("value", "")
    tpl = {t["title"] for t in p.get("templates", [])}
    if lic == "cc0":
        return "CC0-1.0", CC0_URL, info
    if lic == "pd" and tpl & set(REC_OK) and not tpl & set(REC_US_ONLY):
        return "Public domain", PD_URL, info
    raise ValueError(f"{title}: license {lic or 'unknown'}, not CC0 / worldwide public domain")


# MARK: getting the original file

_zips = {}


def fetch(it, work):
    """Downloads (or makes) the original file, checks its license. Returns (path, license, licenseURL, author,
    source page, original file URL)."""
    src = it["from"]
    kind = src["type"]
    ext = ".wav"
    if kind == "synth":
        import synth
        path = synth.make(src["name"], work)
        return path, "CC0-1.0", CC0_URL, "Bombo Library", \
            "https://github.com/krechkry/bombo-library/blob/main/tools/synth.py", None
    if kind == "oga":
        author, files = check_oga(src["page"])
        url = src["file"]
        if url not in files:
            raise ValueError(f"{url} is not a file of {src['page']}")
        if src.get("entry") and url.lower().endswith(".7z"):
            arc = os.path.join(work, "arc-" + str(abs(hash(url))) + ".7z")
            if not os.path.exists(arc):
                open(arc, "wb").write(get(url))
            r = subprocess.run(["bsdtar", "-xOf", arc, src["entry"]], capture_output=True)
            if r.returncode or not r.stdout:
                raise ValueError(f"{src['entry']} not in {url}")
            data = r.stdout
            ext = os.path.splitext(src["entry"])[1].lower()
        elif src.get("entry"):
            if url not in _zips:
                _zips[url] = zipfile.ZipFile(io.BytesIO(get(url)))
            data = _zips[url].read(src["entry"])
            ext = os.path.splitext(src["entry"])[1].lower()
        else:
            data = get(url)
            ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
        path = os.path.join(work, it["id"] + ext)
        open(path, "wb").write(data)
        return path, "CC0-1.0", CC0_URL, src.get("author") or author, src["page"], url
    if kind == "archive":
        lic, lic_url, md = check_archive(src["item"])
        url = f"https://archive.org/download/{urllib.parse.quote(src['item'])}/{urllib.parse.quote(src['file'])}"
        ext = os.path.splitext(src["file"])[1].lower()
        path = os.path.join(work, it["id"] + ext)
        open(path, "wb").write(get(url))
        creator = md.get("creator")
        creator = creator[0] if isinstance(creator, list) else creator
        return path, lic, lic_url, src.get("author") or creator or "unknown", \
            f"https://archive.org/details/{src['item']}", url
    if kind == "fma":
        author = check_fma(src["page"], src["file"])
        ext = os.path.splitext(urllib.parse.urlparse(src["file"]).path)[1].lower() or ".mp3"
        path = os.path.join(work, it["id"] + ext)
        open(path, "wb").write(get(src["file"]))
        return path, "CC0-1.0", CC0_URL, src.get("author") or author or "unknown", src["page"], src["file"]
    if kind == "sonicpi":
        readme = get(SONICPI + "README.md").decode("utf-8", "replace")
        if "Creative Commons 0" not in readme:
            raise ValueError("Sonic Pi samples README no longer says Creative Commons 0")
        names = [src["name"], re.sub(r"(\D)(\d+)$", r"\1_\2", src["name"])]   # perc_impact1 is :perc_impact_1
        m = None
        for n in names:
            m = m or re.search(r"`:" + re.escape(n) + r"`\s*-\s*(https?://\S+)", readme)
        if not m:
            raise ValueError(f"Sonic Pi README has no source for {src['name']}")
        orig = m.group(1).replace("http://www.", "https://").replace("http://", "https://")
        user = re.search(r"/people/([^/]+)/", orig)
        url = SONICPI + src["name"] + ".flac"
        path = os.path.join(work, it["id"] + ".flac")
        open(path, "wb").write(get(url))
        return path, "CC0-1.0", CC0_URL, (user.group(1) if user else "Sonic Pi samples"), orig, url
    if kind == "commons":
        lic, lic_url, info = check_commons(src["title"])
        url = info["url"]
        time.sleep(2)   # Wikimedia limits how fast files may be fetched
        ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
        path = os.path.join(work, it["id"] + ext)
        open(path, "wb").write(get(url))
        artist = re.sub(r"<[^>]+>", "", html.unescape(((info.get("extmetadata") or {}).get("Artist") or {})
                                                     .get("value", ""))).strip()
        return path, lic, lic_url, src.get("author") or artist or "unknown", info.get("descriptionurl") or url, url
    raise ValueError(f"unknown source type {kind}")


# MARK: sound processing

def decode(path, start=None, length=None):
    args = [FFMPEG, "-nostdin", "-v", "error"]
    if start:
        args += ["-ss", str(start)]
    args += ["-i", path]
    if length:
        args += ["-t", str(length)]
    args += ["-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(args, capture_output=True)
    if r.returncode:
        raise ValueError("could not decode: " + r.stderr.decode()[-300:])
    return np.frombuffer(r.stdout, dtype="<f4").reshape(-1, 2).astype(np.float64)


def trim(x, db=-50, keep=0.01):
    """Silence off both ends (a hair of room kept)."""
    a = np.abs(x).max(1)
    on = np.where(a > 10 ** (db / 20))[0]
    if not len(on):
        raise ValueError("silent")
    k = int(keep * SR)
    return x[max(0, on[0] - k): on[-1] + k + 1]


def fades(x, fin, fout):
    x = x.copy()
    a, b = min(int(fin * SR), len(x) // 2), min(int(fout * SR), len(x) // 2)
    if a:
        x[:a] *= np.linspace(0, 1, a)[:, None]
    if b:
        x[-b:] *= np.linspace(1, 0, b)[:, None]
    return x


def level_sfx(x, target_db=-16.0, peak_db=-1.0):
    """Same loudness for short effects: RMS of the loud part to target, never over the peak limit."""
    a = np.sqrt((x ** 2).mean(1))
    w = int(0.05 * SR)
    if len(a) > w:
        env = np.convolve(a ** 2, np.ones(w) / w, "same") ** 0.5
        active = env[env > env.max() * 0.1]
        rms = np.sqrt(np.mean(active ** 2))
    else:
        rms = np.sqrt(np.mean(a ** 2))
    peak = np.abs(x).max()
    g = min(10 ** (target_db / 20) / (rms + 1e-12), 10 ** (peak_db / 20) / (peak + 1e-12))
    return x * g


def write_wav(path, x, mono):
    x = np.clip(x, -1, 1)
    if mono:
        x = x.mean(1, keepdims=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(x.shape[1])
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype("<i2").tobytes())


def loudnorm(src, dst_wav, target):
    """EBU R128 two passes (music and ambiences)."""
    f = f"loudnorm=I={target}:TP=-1.5:LRA=11"
    r = subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-i", src, "-af", f + ":print_format=json", "-f", "null",
                        "-"], capture_output=True, text=True)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr)
    if m:
        j = json.loads(m.group(0))
        f += (f":measured_I={j['input_i']}:measured_TP={j['input_tp']}:measured_LRA={j['input_lra']}"
              f":measured_thresh={j['input_thresh']}:offset={j['target_offset']}:linear=true")
    r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-i", src, "-af", f, "-ar", str(SR), dst_wav],
                       capture_output=True, text=True)
    if r.returncode:
        raise ValueError("loudnorm failed: " + r.stderr[-300:])


def encode(src_wav, dst, bitrate):
    r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-i", src_wav, "-c:a", "aac", "-b:a", bitrate,
                        "-movflags", "+faststart", dst], capture_output=True, text=True)
    if r.returncode or not os.path.exists(dst):
        raise ValueError("encode failed: " + r.stderr[-300:])


def process(it, path, kind, work, out_audio):
    """-> (duration, bytes)"""
    x = decode(path, it.get("start"), it.get("length"))
    x = trim(x)
    if it.get("reverse"):   # a real recording played backwards (a reverse cymbal)
        x = trim(x[::-1].copy())
    if it.get("length") or it.get("start"):
        x = fades(x, 0.01 if it.get("start") else 0.002, 0.3 if kind != "sfx" else 0.05)
    else:
        x = fades(x, 0.001, 0.01)
    mono = bool(np.allclose(x[:, 0], x[:, 1], atol=1e-4))
    long_sound = kind == "music" or it.get("ambience") or len(x) / SR > 8
    tmp = os.path.join(work, it["id"] + ".pre.wav")
    write_wav(tmp, x, mono)
    final = tmp
    if long_sound:
        final = os.path.join(work, it["id"] + ".ln.wav")
        loudnorm(tmp, final, -16 if kind == "music" else -20)
    else:
        y = level_sfx(x, it.get("level", -16.0))
        write_wav(tmp, y, mono)
    dst = os.path.join(out_audio, it["id"] + ".m4a")
    rate = ("96k" if mono else "128k") if kind == "music" else ("64k" if mono else "96k")
    encode(final, dst, rate)
    return round(len(x) / SR, 3), os.path.getsize(dst), mono


# MARK: the preview page

PAGE_CSS = """
body{font:15px/1.45 -apple-system,system-ui,sans-serif;background:#0d0e10;color:#eee;margin:0;padding:24px;max-width:980px}
h1{font-size:26px;margin:0 0 4px} h2{margin:34px 0 4px;font-size:21px;color:#e4ff5a} h3{margin:18px 0 6px;font-size:15px;color:#aaa;text-transform:uppercase;letter-spacing:.04em}
.row{display:flex;align-items:center;gap:12px;padding:6px 0;border-bottom:1px solid #222}
.row b{min-width:230px} .row audio{height:32px;flex:1;max-width:340px} .m{color:#888;font-size:12px}
.lic{font-size:11px;color:#888} a{color:#e4ff5a} nav a{margin-right:10px} .note{color:#aaa;max-width:760px}
"""


def page(cats, items, report_lines, starter_ids):
    by = {}
    for m in items:
        by.setdefault(m["category"], []).append(m)
    out = [f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>",
           f"<title>Bombo Library v2: náhled</title><style>{PAGE_CSS}</style>",
           "<h1>Bombo Library v2: náhled ke schválení</h1>",
           f"<p class=note>Kurátorský výběr pro střih videa ({TODAY}). {sum(1 for m in items if m['kind']=='sfx')} "
           f"efektů, {sum(1 for m in items if m['kind']=='music')} skladeb, vše CC0 nebo volné dílo. Pořadí je "
           "stejné jako v appce. Hvězdička = je v appce i bez internetu (startovní sada). Zdroj a licence je u "
           "každého zvuku. <b>Vyrobené</b> zvuky udělal skript tools/synth.py z čisté matematiky (žádná nahrávka ani AI, CC0). Swooshe a whooshe jsou jen skutečné nahrávky.</p><nav>"]
    for kind, label in (("sfx", "Efekty"), ("music", "Hudba")):
        out.append(f"<b>{label}:</b> ")
        for c in cats:
            if c["kind"] == kind and c["id"] in by:
                out.append(f"<a href='#{c['id']}'>{html.escape(c['name']['cs'])} ({len(by[c['id']])})</a>")
        out.append("<br>")
    out.append("</nav>")
    for c in cats:
        if c["id"] not in by:
            continue
        out.append(f"<h2 id='{c['id']}'>{html.escape(c['name']['cs'])} <span class=m>{html.escape(c['name']['en'])}"
                   f"</span></h2>")
        subs = {s["id"]: s for s in c.get("subtypes", [])}
        last = None
        for m in by[c["id"]]:
            if m.get("subtype") != last:
                last = m.get("subtype")
                if last in subs:
                    out.append(f"<h3>{html.escape(subs[last]['name']['cs'])}</h3>")
            star = " &#9733;" if m["id"] in starter_ids else ""
            title = (m.get("titles") or {}).get("cs") or m["title"]
            synth_tag = " <b class=m>syntetický</b>" if m["author"] == "Bombo Library" else ""
            out.append(f"<div class=row><b>{html.escape(title)}{star}</b>"
                       f"<audio controls preload=none src='{m['file']}'></audio>"
                       f"<span class=m>{m['duration']:.1f} s{synth_tag}<br><span class=lic>"
                       f"{html.escape(m['license'])}, {html.escape(m['author'])}, "
                       f"<a href='{html.escape(m['source'])}'>zdroj</a></span></span></div>")
    if report_lines:
        out.append("<h2>Vypadlo při sestavení</h2><ul>" + "".join(f"<li>{html.escape(l)}</li>" for l in report_lines)
                   + "</ul>")
    return "\n".join(out)


# MARK: main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site/v2")
    ap.add_argument("--list", default="curated.json")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--reuse", help="a finished site/v2 folder: items already there are taken over, not rebuilt "
                                    "(local runs only; the published build always rebuilds everything)")
    a = ap.parse_args()
    cur = json.load(open(a.list))
    cats = cur["categories"]
    cat_kind = {c["id"]: c["kind"] for c in cats}
    cat_order = {c["id"]: i for i, c in enumerate(cats)}
    audio = os.path.join(a.out, "audio")
    os.makedirs(audio, exist_ok=True)
    work = tempfile.mkdtemp(prefix="bombo-v2-")
    report, items, seen = [], [], set()
    reuse = {}
    if a.reuse:
        reuse = {m["id"]: m for m in json.load(open(os.path.join(a.reuse, "manifest.json")))["items"]}
    todo = [it for it in cur["items"] if not a.only or it["id"] in a.only]
    for n, it in enumerate(todo):
        if it["id"] in seen:
            sys.exit(f"duplicate id {it['id']}")
        seen.add(it["id"])
        kind = cat_kind[it["category"]]
        log(f"[{n + 1}/{len(todo)}] {it['id']}")
        if a.reuse and it["id"] in reuse:
            old = reuse[it["id"]]
            shutil.copy(os.path.join(a.reuse, old["file"]), os.path.join(audio, it["id"] + ".m4a"))
            old.update({"title": it["title"], "category": it["category"], "subtype": it.get("subtype"),
                        "order": len(items)})
            if it.get("title_cs"):
                old["titles"] = {"cs": it["title_cs"]}
            items.append(old)
            continue
        try:
            path, lic, lic_url, author, source, file_url = fetch(it, work)
            dur, size, mono = process(it, path, kind, work, audio)
        except Exception as e:
            report.append(f"{it['id']}: {e}")
            log("  SKIP", e)
            continue
        m = {"id": it["id"], "title": it["title"], "kind": kind, "category": it["category"],
             "subtype": it.get("subtype"), "order": len(items)}
        if it.get("title_cs"):
            m["titles"] = {"cs": it["title_cs"]}
        m.update({"pack": it.get("pack"), "author": author, "license": lic, "licenseURL": lic_url, "source": source,
                  "sourceFile": file_url, "flagged": False, "duration": dur, "bpm": it.get("bpm"),
                  "file": f"audio/{it['id']}.m4a", "bytes": size, "checked": TODAY})
        if it.get("tags"):
            m["tags"] = it["tags"]
        items.append(m)
    # categories in the list's order, items in curator order inside each category (stable)
    items.sort(key=lambda m: (cat_order[m["category"]], m["order"]))
    for i, m in enumerate(items):
        m["order"] = i
    manifest = {"version": 2, "generated": TODAY, "categories": cats, "items": items}
    json.dump(manifest, open(os.path.join(a.out, "manifest.json"), "w"), ensure_ascii=False, indent=1)
    # the starter set inside the app: the picks marked "starter"; music only while the set stays small
    wanted = {it["id"] for it in cur["items"] if it.get("starter")}
    starter_ids, total = [], 0
    for m in sorted((m for m in items if m["id"] in wanted), key=lambda m: (m["kind"] == "music", m["bytes"])):
        if m["kind"] == "music" and total + m["bytes"] > STARTER_MAX_BYTES:
            continue
        starter_ids.append(m["id"])
        total += m["bytes"]
    starter_ids.sort(key=lambda i: next(m["order"] for m in items if m["id"] == i))
    json.dump({"ids": starter_ids, "bytes": total}, open(os.path.join(a.out, "starter.json"), "w"), indent=1)
    counts = {}
    for m in items:
        counts[m["category"]] = counts.get(m["category"], 0) + 1
    with open(os.path.join(a.out, "report.md"), "w") as fh:
        fh.write(f"# Bombo Library v2 (curated) build {TODAY}\n\n"
                 f"Kept: {sum(1 for m in items if m['kind'] == 'sfx')} sound effects, "
                 f"{sum(1 for m in items if m['kind'] == 'music')} music tracks, "
                 f"{sum(m['bytes'] for m in items) / 1e6:.1f} MB. Starter set: {len(starter_ids)} files, "
                 f"{total / 1e6:.1f} MB.\n\n## Per category\n\n"
                 + "\n".join(f"- {c['id']}: {counts.get(c['id'], 0)}" for c in cats)
                 + "\n\n## Left out\n\n" + ("\n".join(f"- {l}" for l in report) or "- nothing") + "\n")
    open(os.path.join(a.out, "index.html"), "w").write(page(cats, items, report, set(starter_ids)))
    shutil.rmtree(work, ignore_errors=True)
    log(f"done: {len(items)} kept, {len(report)} left out, starter {len(starter_ids)} files {total / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
