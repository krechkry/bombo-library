#!/usr/bin/env python3
"""Builds the Bombo Library: downloads every source in sources.json, keeps only files whose license is
verifiably CC0 or public domain (composition and recording), converts them to AAC .m4a and writes
site/manifest.json, site/report.md and site/starter.json.

Needs Python 3.9+ and ffmpeg / ffprobe. Standard library only.

    python3 tools/build.py [--out site] [--only-sfx] [--limit N]

Checks:
- OpenGameArt: the page's License(s) field must say CC0 (CC0 alone, or CC0 among the offered licenses:
  then the file may be used under CC0). A license file inside a zip that names another license drops the zip.
- Wikimedia Commons: the recording must be CC0, or public domain released by its author (PD-author,
  PD-self, PD-Musopen, PD-release, CC-zero templates). A file that is only "public domain in the US"
  (US government, PD-US, old recording) is left out, so it's free in the EU as well. The composition must be
  public domain: the composer died more than 70 years ago (sources.json) or Commons tags it PD-old.
Every kept file gets its source page, original file URL, author, license and the date it was checked.
"""
import argparse
import datetime
import hashlib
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
import unicodedata
import urllib.parse
import urllib.request
import zipfile

UA = "bombo-library-build/1.0 (+https://github.com/krechkry/bombo-library)"
TODAY = datetime.date.today().isoformat()
AUDIO_EXT = (".ogg", ".oga", ".wav", ".mp3", ".flac", ".m4a", ".aif", ".aiff", ".opus")
CC0_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
PD_URL = "https://creativecommons.org/publicdomain/mark/1.0/"
# Commons: templates that put the recording itself in the public domain everywhere
REC_OK = ("Template:Cc-zero", "Template:CC-zero", "Template:PD-author", "Template:PD-self",
          "Template:PD-Musopen", "Template:PD-release")
# Commons: templates that say "public domain only in the US" (or only by age of the recording)
REC_US_ONLY = ("Template:PD-USGov", "Template:PD-US-not-renewed", "Template:PD-US-no-notice",
               "Template:PD-US-record", "Template:PD-1923", "Template:PD-US-expired", "Template:PD-US-1978-89")
MAX_MUSIC_SECONDS = 7 * 60
MAX_SFX_SECONDS = 30


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # network hiccup: wait and try again
            last = e
            time.sleep(2 + 3 * i)
    raise RuntimeError(f"download failed: {url}: {last}")


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:48].strip("-") or "x"


def nice_title(name):
    stem = os.path.splitext(os.path.basename(name))[0]
    stem = re.sub(r"_\d$", "", stem)                    # OpenGameArt's duplicate suffix
    stem = re.sub(r"([a-z])([A-Z])", r"\1 \2", stem)    # camelCase
    stem = re.sub(r"[_\-]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    stem = re.sub(r"\b0+(\d)", r"\1", stem)             # click 002 -> click 2
    return stem[:1].upper() + stem[1:]


# SFX: a category from the file name when it clearly says what it is, else the source's own category
KEYWORDS = [
    ("Whoosh", r"whoosh|swoosh|swish|swing|woosh|wind"),
    ("Hits", r"impact|hit|punch|thud|slam|smash|crash|break|knock|bump"),
    ("UI", r"click|switch|select|confirm|toggle|tick|tap|button|back|error|open|close|scroll|drop"),
    ("Funny", r"boing|spring|fart|honk|squeak|pop|cartoon|silly|laugh|bonk"),
    ("Cinematic", r"explosion|boom|riser|rumble|drum|cannon"),
    ("Sci-fi", r"laser|phaser|zap|power|computer|engine|space"),
]


def sfx_category(name, default):
    n = name.lower()
    if default in ("Jingles",):
        return default
    for cat, rx in KEYWORDS:
        if re.search(rx, n):
            return cat
    return default


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
                         capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout)["format"]["duration"])
    except Exception:
        return None


def convert(src, dst, music):
    af = ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"] if music else []
    br = "128k" if music else "96k"
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vn", *af, "-ar", "44100",
                        "-c:a", "aac", "-b:a", br, "-movflags", "+faststart", dst], capture_output=True, text=True)
    return r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0


# MARK: OpenGameArt

def oga_page(url):
    s = get(url).decode("utf-8", "replace")
    title = html.unescape(re.search(r"<title>(.*?)\s*\|", s).group(1)).strip()
    lic_block = s[s.find("field-name-field-art-licenses"):][:3000]
    licenses = re.findall(r"license-name'>([^<]+)<", lic_block)
    auth_block = s[s.find("author-submitter"):][:800]
    m = re.search(r"/users/[^\"]+\">([^<]+)</a>", auth_block)
    author = html.unescape(m.group(1)).strip() if m else "unknown"
    files_block = s[s.find("field-name-field-art-files"):]
    files_block = files_block[:files_block.find("field-name-", 30)] if "field-name-" in files_block[30:] else files_block
    files = re.findall(r'href="(https://opengameart\.org/sites/default/files/[^"]+)"', files_block)
    return title, [l.strip() for l in licenses], author, files


def license_file_bad(z):
    """A license text inside the zip that names something other than CC0 / public domain."""
    for n in z.namelist():
        if re.search(r"licen[cs]e|readme", n, re.I) and n.lower().endswith((".txt", ".md", "")) and not n.endswith("/"):
            try:
                t = z.read(n).decode("utf-8", "replace").lower()
            except Exception:
                continue
            if ("creative commons zero" in t or "cc0" in t or "public domain" in t):
                continue
            if re.search(r"cc[- ]by|attribution|gpl|all rights reserved|non-?commercial", t):
                return n
    return None


def pick_audio(names):
    """One file per sound: prefer lossless, drop duplicates in other formats."""
    rank = {".wav": 0, ".flac": 1, ".aif": 2, ".aiff": 2, ".ogg": 3, ".oga": 3, ".opus": 4, ".m4a": 5, ".mp3": 6}
    best = {}
    for n in names:
        ext = os.path.splitext(n)[1].lower()
        if ext not in AUDIO_EXT or "__MACOSX" in n or os.path.basename(n).startswith("."):
            continue
        key = re.sub(r"_\d$", "", os.path.splitext(os.path.basename(n))[0]).lower()
        if key not in best or rank[ext] < rank[os.path.splitext(best[key])[1].lower()]:
            best[key] = n
    return sorted(best.values())


def from_opengameart(src, work, report):
    url = src["page"]
    try:
        title, licenses, author, files = oga_page(url)
    except Exception as e:
        report.append(f"- SKIP {url}: page not read ({e})")
        return []
    if "CC0" not in licenses:
        report.append(f"- SKIP {url}: license {licenses or 'unknown'}, not CC0")
        return []
    pack = src.get("pack") or title
    out = []
    for f in files:
        name = urllib.parse.unquote(f.rsplit("/", 1)[1])
        data = get(f)
        if name.lower().endswith(".zip"):
            try:
                z = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                report.append(f"- SKIP {f}: broken zip")
                continue
            bad = license_file_bad(z)
            if bad:
                report.append(f"- SKIP {f}: {bad} names another license")
                continue
            for n in pick_audio(z.namelist()):
                p = os.path.join(work, slug(pack) + "-" + slug(n) + os.path.splitext(n)[1].lower())
                with open(p, "wb") as fh:
                    fh.write(z.read(n))
                out.append((p, n, f))
        elif name.lower().endswith(AUDIO_EXT):
            p = os.path.join(work, slug(pack) + "-" + slug(name) + os.path.splitext(name)[1].lower())
            with open(p, "wb") as fh:
                fh.write(data)
            out.append((p, name, f))
    names = pick_audio([o[1] for o in out])
    out = [o for o in out if o[1] in names]
    if src.get("max"):
        out = out[: src["max"]]
    items = []
    for path, name, file_url in out:
        items.append({
            "path": path, "kind": src["kind"],
            "category": sfx_category(name, src["category"]) if src["kind"] == "sfx" else src["category"],
            "title": nice_title(name), "pack": pack, "author": author,
            "license": "CC0-1.0", "licenseURL": CC0_URL, "source": url, "sourceFile": file_url,
            "flagged": False, "idBase": "oga-" + slug(pack) + "-" + slug(os.path.splitext(name)[0]),
        })
    time.sleep(1)  # be gentle with OpenGameArt
    return items


# MARK: Wikimedia Commons

def clean_title(t, composer):
    """'Antonin Dvorak symphony no. 9 ... (Musopen Symphony)' -> 'Symphony no. 9 ...'"""
    t = re.sub(r"\((?:\d{4}|musopen[^)]*|[^)]*orchestra[^)]*)\)", "", t, flags=re.I).replace('"', "")
    plain = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    for part in [composer] + composer.split()[-1:]:
        p = unicodedata.normalize("NFKD", part).encode("ascii", "ignore").decode().lower()
        i = plain.find(p)
        if i == 0 or (0 <= i <= 3):
            t = t[i + len(p):]
            plain = plain[i + len(p):]
    t = re.sub(r"\s+", " ", t).strip(" ,-:.")
    t = re.sub(r"^by\s+", "", t, flags=re.I)
    return (t[:1].upper() + t[1:])[:80] or composer


API = "https://commons.wikimedia.org/w/api.php"


def commons(params):
    q = urllib.parse.urlencode({**params, "format": "json", "formatversion": "2"})
    return json.loads(get(API + "?" + q))


def from_commons(src, work, report):
    year = datetime.date.today().year
    if src["died"] > year - 71:
        report.append(f"- SKIP {src['category']}: {src['composer']} died {src['died']}, under 70 years")
        return []
    titles, cont = [], {}
    while True:
        d = commons({"action": "query", "list": "categorymembers", "cmtitle": src["category"],
                     "cmtype": "file", "cmlimit": "500", **cont})
        titles += [m["title"] for m in d["query"]["categorymembers"]]
        if "continue" not in d:
            break
        cont = d["continue"]
    titles = [t for t in titles if t.lower().endswith(AUDIO_EXT)]
    pages = []
    for i in range(0, len(titles), 40):
        d = commons({"action": "query", "titles": "|".join(titles[i:i + 40]), "prop": "imageinfo|templates",
                     "tllimit": "500", "tlnamespace": "10", "iiprop": "url|size|mime|extmetadata",
                     "iiextmetadatafilter": "License|LicenseShortName|Artist"})
        pages += d["query"]["pages"]
        time.sleep(0.5)
    ok = []
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = (meta.get("License") or {}).get("value", "")
        tpl = {t["title"] for t in p.get("templates", [])}
        rec_ok = lic == "cc0" or (lic == "pd" and tpl & set(REC_OK) and not tpl & set(REC_US_ONLY))
        if not rec_ok:
            report.append(f"- SKIP {p['title']}: recording license {lic or 'unknown'} not CC0 / worldwide PD")
            continue
        if info.get("size", 0) > 60_000_000:
            report.append(f"- SKIP {p['title']}: too big")
            continue
        artist = re.sub(r"<[^>]+>", "", html.unescape((meta.get("Artist") or {}).get("value", ""))).strip()
        ok.append((p, info, lic, artist))
    prefer = [w.lower() for w in src.get("prefer", [])]
    # only the pieces asked for by name: a composer's category also holds arrangements, mashups and pieces by
    # other (living) composers, which the composer's dates don't cover
    def asked(x):
        t = x[0]["title"].lower()
        return any(w in t for w in prefer) and not re.search(r"\bvs\.?\b|remix|mashup|medley", t)
    for x in ok:
        if not asked(x):
            report.append(f"- SKIP {x[0]['title']}: not one of the pieces picked in sources.json")
    ok = [x for x in ok if asked(x)]

    def rank(x):
        t = x[0]["title"].lower()
        hits = [i for i, w in enumerate(prefer) if w in t]
        return (min(hits) if hits else len(prefer), x[1].get("size", 0))
    ok.sort(key=rank)
    items = []
    for p, info, lic, artist in ok:
        if len(items) >= src.get("max", 3):
            break
        name = p["title"].split(":", 1)[1]
        path = os.path.join(work, "commons-" + hashlib.sha1(name.encode()).hexdigest()[:10] + os.path.splitext(name)[1].lower())
        with open(path, "wb") as fh:
            fh.write(get(info["url"]))
        dur = probe(path)
        if not dur or dur > MAX_MUSIC_SECONDS or dur < 30:
            report.append(f"- SKIP {p['title']}: length {dur and round(dur)} s")
            continue
        title = clean_title(nice_title(name), src["composer"])
        if "unknown" in artist.lower():
            artist = ""
        if artist and slug(src["composer"]).split("-")[-1] in slug(artist):
            artist = ""   # Commons often names the composer as the artist; the performer released it as PD
        items.append({
            "path": path, "kind": "music", "category": src["label"], "title": title,
            "pack": src["composer"], "author": f"{src['composer']} (composer){', ' + artist if artist else ''}",
            "license": "CC0-1.0" if lic == "cc0" else "Public domain",
            "licenseURL": CC0_URL if lic == "cc0" else PD_URL,
            "source": info.get("descriptionurl") or "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(p["title"]),
            "sourceFile": info["url"].split("?")[0], "flagged": True,
            "idBase": "wc-" + slug(src["composer"]) + "-" + slug(os.path.splitext(name)[0]),
        })
    return items


# MARK: Build

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--sources", default="sources.json")
    ap.add_argument("--only-sfx", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="first N sources of each kind (a quick test)")
    a = ap.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} is needed")
    src = json.load(open(a.sources))
    os.makedirs(os.path.join(a.out, "audio"), exist_ok=True)
    work = tempfile.mkdtemp(prefix="bombo-")
    report, items = [], []
    oga = src["opengameart"][: a.limit or None]
    wc = [] if a.only_sfx else src["commons"][: a.limit or None]
    for s in oga:
        log("OpenGameArt", s["page"])
        try:
            items += from_opengameart(s, work, report)
        except Exception as e:
            report.append(f"- SKIP {s['page']}: {e}")
    for s in wc:
        log("Commons", s["category"])
        try:
            items += from_commons(s, work, report)
        except Exception as e:
            report.append(f"- SKIP {s['category']}: {e}")
    manifest, used = [], set()
    for it in items:
        base = it.pop("idBase")
        i, n = base, 2
        while i in used:
            i, n = f"{base}-{n}", n + 1
        used.add(i)
        music = it["kind"] == "music"
        dst_rel = f"audio/{i}.m4a"
        dst = os.path.join(a.out, dst_rel)
        if not convert(it.pop("path"), dst, music):
            report.append(f"- SKIP {it['sourceFile']}: could not convert")
            continue
        dur = probe(dst) or 0
        if not music and dur > MAX_SFX_SECONDS:
            os.remove(dst)
            report.append(f"- SKIP {it['sourceFile']}: {round(dur)} s is long for an effect")
            continue
        manifest.append({"id": i, **it, "duration": round(dur, 3), "bpm": None, "file": dst_rel,
                         "bytes": os.path.getsize(dst), "checked": TODAY})
    manifest.sort(key=lambda m: (m["kind"], m["category"], m["title"].lower()))
    with open(os.path.join(a.out, "manifest.json"), "w") as fh:
        json.dump({"version": 1, "generated": TODAY, "items": manifest}, fh, ensure_ascii=False, indent=1)
    # the small set Bombocut carries inside the app (works with no internet)
    st = src.get("starter", {})
    starter, total, per = [], 0, {}
    for m in sorted(manifest, key=lambda m: m["duration"]):
        if m["kind"] == "sfx" and per.get(m["category"], 0) < st.get("sfx_per_category", 4):
            per[m["category"]] = per.get(m["category"], 0) + 1
            starter.append(m["id"]); total += m["bytes"]
    music = [m for m in manifest if m["kind"] == "music" and 60 <= m["duration"] <= 240]
    cats = set()
    for m in sorted(music, key=lambda m: m["bytes"]):
        if len(cats) >= st.get("music", 4):
            break
        if m["category"] in cats or total + m["bytes"] > st.get("max_bytes", 9_500_000):
            continue
        cats.add(m["category"])
        starter.append(m["id"]); total += m["bytes"]
    with open(os.path.join(a.out, "starter.json"), "w") as fh:
        json.dump({"ids": starter, "bytes": total}, fh, indent=1)
    kinds = {k: sum(1 for m in manifest if m["kind"] == k) for k in ("sfx", "music")}
    with open(os.path.join(a.out, "report.md"), "w") as fh:
        fh.write(f"# Bombo Library build {TODAY}\n\nKept: {kinds['sfx']} sound effects, {kinds['music']} music tracks. "
                 f"Starter set: {len(starter)} files, {total / 1e6:.1f} MB.\n\n## Left out\n\n" + "\n".join(report) + "\n")
    shutil.rmtree(work, ignore_errors=True)
    log(f"done: {kinds}, starter {len(starter)} files {total / 1e6:.1f} MB, {len(report)} skipped")


if __name__ == "__main__":
    main()
