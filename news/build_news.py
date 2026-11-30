#!/usr/bin/env python3
"""Builds the "Daily News" EPUB for Gatefold Reader from sources that allow free reuse.

Sources (see SOURCES): US federal agencies (their own news releases are US government works) and Wikinews (CC BY 2.5).
Every article keeps its credit line and a link to the original.  No images are copied.
Run by .github/workflows/daily-news.yml every morning; writes news/news-YYYY-MM-DD.epub and news/latest.json.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import zoneinfo

import feedparser
import requests
from ebooklib import epub
from lxml import html as lh

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
UA = "GatefoldReaderNewsBot/1.0 (+https://jeff2earth.github.io/GatefoldReader/)"
KEEP_ISSUES = 5

# kind: "feed" = RSS/Atom, "wikinews" = MediaWiki API
SOURCES = [
    dict(key="nasa", name="NASA", kind="feed", url="https://www.nasa.gov/news-release/feed/",
         max_items=7, max_age_days=4,
         credit="NASA news and features. Text by NASA, a US government agency; NASA content is generally not copyrighted in the US. "
                "NASA does not endorse Gatefold Reader."),
    dict(key="noaa", name="NOAA", kind="feed", url="https://www.noaa.gov/rss.xml",
         max_items=5, max_age_days=6,
         credit="NOAA news. Text by the National Oceanic and Atmospheric Administration, a US government agency. "
                "NOAA does not endorse Gatefold Reader."),
    dict(key="nih", name="NIH", kind="feed", url="https://www.nih.gov/news-releases/feed.xml",
         max_items=3, max_age_days=21,
         credit="NIH news releases. Text by the National Institutes of Health, a US government agency. "
                "NIH does not endorse Gatefold Reader."),
    dict(key="usgs", name="USGS", kind="feed", url="https://www.usgs.gov/news/national-news-release/feed",
         max_items=3, max_age_days=21,
         credit="USGS news releases. Text by the US Geological Survey, a US government agency. "
                "USGS does not endorse Gatefold Reader."),
    dict(key="voa", name="Voice of America", kind="feed", no_wire=True,
         urls=["https://www.voanews.com/api/ztbopl-vomx-tpekvmm", "https://www.voanews.com/api/zqboml-vomx-tpeivmy",
               "https://www.voanews.com/api/zyritl-vomx-tpettmq"],
         max_items=6, max_age_days=3,
         credit="Voice of America (VOA) news. Text produced exclusively by VOA, a US government agency, which states it is in the public domain. "
                "Stories that include material from AP, Reuters, AFP or other outside sources are left out. VOA does not endorse Gatefold Reader."),
    dict(key="wikinews", name="Wikinews", kind="wikinews", url="https://en.wikinews.org/w/api.php",
         max_items=6, max_age_days=10,
         credit="Wikinews, the free news source. Text by Wikinews contributors, licensed CC BY 2.5 "
                "(https://creativecommons.org/licenses/by/2.5/). Each story links to its original page and history."),
]

DROP_TAGS = ["script", "style", "nav", "footer", "aside", "form", "button", "svg", "figure", "img", "picture",
             "iframe", "noscript", "header", "video", "audio", "table"]
KEEP_BLOCKS = {"p", "h2", "h3", "h4", "li", "blockquote"}
JUNK_LINE = re.compile(r"^(share|print|email|tweet|facebook|x|read more|related|subscribe|follow|image credit.*|credit:.*|"
                       r"download.*|media contact.*|-end-|###)$", re.I)


def log(*a):
    print(*a, flush=True)


def http_get(url, params=None):
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": UA}, timeout=30)
            if r.status_code == 200:
                return r.content
            log(f"  HTTP {r.status_code} for {url}")
        except Exception as e:  # network trouble: try again, then give up on this item
            log(f"  fetch error {e!r} for {url}")
        time.sleep(2 * (attempt + 1))
    return None


def clean_paragraphs(fragment_html):
    """HTML (a fragment or a whole page) -> list of (kind, text); only real text blocks survive."""
    if not fragment_html:
        return []
    if isinstance(fragment_html, bytes):
        fragment_html = fragment_html.decode("utf-8", "replace")
    try:
        root = lh.fromstring("<div>" + fragment_html + "</div>")
    except Exception:
        return []
    for t in DROP_TAGS:
        for el in root.iter(t):
            el.drop_tree()
    out = []
    for el in root.iter():
        if not isinstance(el.tag, str) or el.tag not in KEEP_BLOCKS:
            continue
        # skip a block that only wraps other blocks (its children are counted on their own)
        if el.tag in ("blockquote", "li") and any(c.tag in KEEP_BLOCKS for c in el.iterdescendants() if isinstance(c.tag, str)):
            continue
        txt = re.sub(r"\s+", " ", el.text_content()).strip()
        if not txt or JUNK_LINE.match(txt):
            continue
        if el.tag == "li" and len(txt) < 25:
            continue
        out.append(("h" if el.tag.startswith("h") else "p", txt))
    return out


def page_paragraphs(url, raw=None):
    """Fetch the article page and pull its text with trafilatura (fallback: the same cleaner)."""
    raw = raw or http_get(url)
    if not raw:
        return []
    try:
        import trafilatura
        txt = trafilatura.extract(raw, include_comments=False, include_tables=False, include_links=False,
                                  favor_precision=True)
        if txt:
            return [("p", re.sub(r"\s+", " ", p).strip()) for p in txt.split("\n") if len(p.strip()) > 1]
    except Exception as e:
        log("  trafilatura failed:", repr(e))
    return clean_paragraphs(raw)


WIRE_RX = re.compile(r"\b(Associated Press|Reuters|AFP|Agence France|Bloomberg|Getty Images|contributed to this report|wire services?)\b|\(AP\)|\bAP\b", re.I)

SKIP_TITLE = re.compile(r"\b(APOD|Astronomy Picture of the Day)\b|\b(Division|Directorate|Program Office|Office of [A-Z]\w+)$", re.I)


TAIL_HEAD = re.compile(r"^(references?( (&|and) resources)?|resources|related (links|stories|articles|content)|more information|"
                       r"for more information|media contacts?|downloads?|image credits?|share this( story)?|sources)\s*:?$", re.I)
FILE_LINE = re.compile(r"^(JPEG|JPG|PNG|TIFF?|GIF|PDF|MP4|MOV|WEBM|KMZ|ZIP)\b.*\(\s*[\d.,]+\s*(KB|MB|GB)\s*\)\s*$", re.I)
DATE_LINE = re.compile(r"^(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}$")


def tidy(paras):
    """Remove page furniture: download lines like 'JPEG (4.42 MB)', bare dates, and everything after a References/Resources heading."""
    out = []
    for kind, txt in paras:
        t = txt.strip()
        if len(t) < 45 and TAIL_HEAD.match(t):
            break
        if FILE_LINE.match(t) or (len(t) < 30 and DATE_LINE.match(t)):
            continue
        out.append((kind, txt))
    return out


def trim_lead(paras, title):
    """Drop leading label lines (section tags, a repeat of the title) that come before the first real paragraph."""
    i = 0
    t = re.sub(r"\W+", " ", title).strip().lower()
    while i < len(paras) - 1:
        kind, txt = paras[i]
        short_label = kind == "p" and len(txt) < 60 and not re.search(r"[.!?\"\u201d]$", txt)
        same_title = re.sub(r"\W+", " ", txt).strip().lower() == t
        if kind == "h" or short_label or same_title:
            i += 1
        else:
            break
    return paras[i:]


def real_paragraphs(paras):
    return sum(1 for k, t in paras if k == "p" and len(t) >= 80)


GOV_HOSTS = {"nasa": ("nasa.gov",), "noaa": ("noaa.gov",), "nih": ("nih.gov", "nlm.nih.gov"), "usgs": ("usgs.gov", "prd-wret.s3.us-west-2.amazonaws.com", "d9-wret.s3.us-west-2.amazonaws.com")}
CREDIT_RX = re.compile(r"(?:Image|Photo|Photograph|Illustration)?\s*Credits?\s*:\s*([^\n\r|]{3,140})", re.I)
CREDIT_OK = re.compile(r"\b(NASA|NOAA|USGS|NIH|NIAID|NCI|NIEHS|NHLBI|NIA|NIMH|NINDS|U\.?S\.? (?:Geological|Navy|Air Force|Army|Coast Guard)|"
                       r"National (?:Aeronautics|Oceanic|Institutes|Science)|JPL|Goddard|Marshall|Ames|Langley|Johnson Space|Kennedy Space|"
                       r"Hubble|Webb|Chandra|Spitzer|Landsat|Department of)\b")
CREDIT_BAD = re.compile(r"(\u00a9|\(c\)|copyright|getty|shutterstock|istock|alamy|reuters|\bAP\b|\bAFP\b|adobe stock|"
                        r"permission|licensed|used with|\bESA\b|\bCSA\b|\bJAXA\b|SpaceX|Boeing|Blue Origin|Rocket Lab|"
                        r"university|institute of technology|\bMIT\b|\bUC[A-Z]?\b|foundation|wikimedia|\bCC BY|"
                        r"courtesy of (?!NASA|NOAA|USGS|NIH))", re.I)
MAX_IMG_BYTES = 260_000


def shrink_image(raw):
    """Resize to at most 900 px wide and re-save as a small JPEG.  Returns bytes, or None when Pillow is missing or the image is unusable."""
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(raw))
        im.load()
        if im.width < 300 or im.height < 180:
            return None
        if im.mode not in ("RGB", "L"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        elif im.mode == "L":
            im = im.convert("RGB")
        if im.width > 900:
            im = im.resize((900, int(im.height * 900 / im.width)))
        for q in (74, 62, 50):
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=q, optimize=True)
            if buf.tell() <= MAX_IMG_BYTES:
                return buf.getvalue()
        return None
    except Exception as e:
        log("  image skipped:", repr(e))
        return None


def find_image(src, page_html, page_url):
    """One picture for a story, only when it is hosted by the agency and the page credits it to a government source."""
    from urllib.parse import urljoin, urlparse
    hosts = GOV_HOSTS.get(src["key"])
    if not hosts:
        return None
    if not page_html:
        log('  picture: page not loaded')
        return None
    try:
        doc = lh.fromstring(page_html)
    except Exception:
        log('  picture: page not readable')
        return None
    cands = list(doc.xpath('//meta[@property="og:image" or @name="twitter:image"]/@content'))
    cands += list(doc.xpath('//article//img/@src | //main//img/@src'))
    img_url = None
    for c in cands:
        u = urljoin(page_url, c.strip())
        p = urlparse(u)
        host = (p.hostname or "").lower()
        if p.scheme == "https" and any(host == h or host.endswith("." + h) for h in hosts) \
           and not re.search(r"(logo|icon|sprite|avatar|placeholder|share-default|default-image)", p.path.rsplit("/", 1)[-1], re.I):
            img_url = u
            break
    if not img_url:
        log(f'  picture: no agency-hosted image found ({len(cands)} candidates, e.g. {cands[:1]})')
        return None
    text = re.sub(r"[ \t]+", " ", doc.text_content())
    cred = None
    for m in CREDIT_RX.finditer(text):
        c = re.sub(r"\s+", " ", m.group(1)).strip(" .;")
        if c:
            cred = c
            break
    if not cred:
        for m in re.finditer(r"\(\s*((?:NASA|NOAA|USGS|NIH|NIAID|NCI)[^)\n]{0,70})\)|(?:Photo|Image|Illustration)\s*(?:by|:)\s*([^\n.|]{3,80})", text):
            c = re.sub(r"\s+", " ", (m.group(1) or m.group(2) or "")).strip(" .;")
            if c and CREDIT_OK.search(c):
                cred = c
                break
    if not cred or CREDIT_BAD.search(cred) or not CREDIT_OK.search(cred):
        log(f"  no usable government credit, no picture ({cred!r})")
        return None
    raw = http_get(img_url)
    if not raw or len(raw) > 15_000_000:
        log(f'  picture: download failed or too large ({img_url})')
        return None
    data = shrink_image(raw)
    if not data:
        log(f'  picture: could not be shrunk ({img_url})')
        return None
    log(f'  picture OK: {cred[:60]!r}, {len(data)//1024} KB')
    alt = ""
    for m in doc.xpath('//meta[@property="og:image:alt"]/@content'):
        alt = re.sub(r"\s+", " ", m).strip()
        break
    return dict(data=data, credit=cred[:140], alt=alt[:200])


def total_chars(paras):
    return sum(len(t) for k, t in paras if k == "p")


def parse_date(entry):
    for k in ("published_parsed", "updated_parsed"):
        v = entry.get(k)
        if v:
            return dt.datetime(*v[:6], tzinfo=dt.timezone.utc)
    # NIH uses "Fri, 10/23/2026 - 13:00"
    s = (entry.get("published") or entry.get("updated") or "").strip()
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})\s*-\s*(\d{1,2}):(\d{2})", s)
    if m:
        mo, d, y, h, mi = map(int, m.groups())
        return dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone.utc)
    return None


def feed_items(src, now):
    entries = []
    for u in (src.get("urls") or [src["url"]]):
        raw = http_get(u)
        if not raw:
            log(f"[{src['name']}] feed unavailable, skipped: {u}")
            continue
        entries.extend(feedparser.parse(raw).entries)
    if not entries:
        return []
    seen_links = set()
    items = []
    for e in entries:
        d = parse_date(e)
        if d and (now - d).days > src["max_age_days"]:
            continue
        title = re.sub(r"\s+", " ", html.unescape(e.get("title", ""))).strip()
        link = (e.get("link") or "").strip()
        link = re.sub(r"[?&]utm_[^&]+", "", link).rstrip("?&")
        if not title or not link or link in seen_links:
            continue
        seen_links.add(link)
        body = ""
        if e.get("content"):
            body = e["content"][0].get("value", "")
        if not body:
            body = e.get("summary", "") or e.get("description", "")
        paras = clean_paragraphs(body)
        page_raw = None
        if src.get("no_wire") or total_chars(paras) < 500:  # only a teaser (or a source that needs a full wire-credit check): open the article page for the full text
            page_raw = http_get(link)
            full = page_paragraphs(link, page_raw)
            if total_chars(full) > total_chars(paras):
                paras = full
        if src.get("no_wire") and WIRE_RX.search(" ".join(t for _, t in paras)):
            log(f"[{src['name']}] contains outside wire material, skipped: {title[:60]}")
            continue
        paras = trim_lead(tidy(paras), title)
        if SKIP_TITLE.search(title) or total_chars(paras) < 400 or real_paragraphs(paras) < 2:
            log(f"[{src['name']}] not a real news story, skipped: {title[:60]}")
            continue
        img = None
        try:
            img = find_image(src, page_raw or http_get(link), link)
        except Exception as ex:
            log("  image lookup failed:", repr(ex))
        items.append(dict(title=title, link=link, date=d, paras=paras, image=img))
        if len(items) >= src["max_items"]:
            break
    log(f"[{src['name']}] {len(items)} items")
    return items


def wikinews_items(src, now):
    api = src["url"]
    raw = http_get(api, params=dict(action="query", list="categorymembers", cmtitle="Category:Published",
                                    cmsort="timestamp", cmdir="desc", cmlimit=str(src["max_items"] + 6),
                                    cmnamespace="0", format="json"))
    if not raw:
        log("[Wikinews] API unavailable, skipped")
        return []
    items = []
    for m in json.loads(raw).get("query", {}).get("categorymembers", []):
        title = m["title"]
        pr = http_get(api, params=dict(action="parse", page=title, prop="text|displaytitle", format="json",
                                       disableeditsection="1", redirects="1"))
        if not pr:
            continue
        data = json.loads(pr).get("parse", {})
        text_html = data.get("text", {}).get("*", "")
        paras = clean_paragraphs(text_html)
        # drop the "sources" / "related news" boilerplate lines at the end
        cut = None
        for i, (k, t) in enumerate(paras):
            if k == "h" and re.match(r"(sources|related news|external links|references)", t, re.I):
                cut = i
                break
        if cut is not None:
            paras = paras[:cut]
        if total_chars(paras) < 300:
            continue
        # publication date appears as a first-line "Month D, YYYY" in the article body
        d = None
        for k, t in paras[:4]:
            mm = re.match(r"^(?:\w+day,\s*)?(\w+ \d{1,2}, \d{4})", t)
            if mm:
                try:
                    d = dt.datetime.strptime(mm.group(1), "%B %d, %Y").replace(tzinfo=dt.timezone.utc)
                except ValueError:
                    pass
                break
        if d and (now - d).days > src["max_age_days"]:
            continue
        link = "https://en.wikinews.org/wiki/" + title.replace(" ", "_")
        items.append(dict(title=title, link=link, date=d, paras=paras))
        if len(items) >= src["max_items"]:
            break
    log(f"[Wikinews] {len(items)} items")
    return items


CSS = """
body{font-family:serif;line-height:1.5}
h1{font-size:1.35em;margin:0 0 .3em}
h2{font-size:1.1em;margin:1em 0 .3em}
.meta{font-size:.85em;color:#555;margin:0 0 1em}
figure{margin:0 0 1em;text-align:center}
figure img{max-width:100%;height:auto}
figcaption{font-size:.8em;color:#555}
.src{font-size:.85em;color:#555;margin-top:1.2em;border-top:1px solid #bbb;padding-top:.6em}
"""


def esc(t):
    # An invisible character after a colon between digits ("10:30") keeps the reader's Bible-verse filter from
    # deleting times when reading aloud; it changes nothing visually.
    t = re.sub(r"(\d):(?=\d)", "\\1:\u200b", t)
    return html.escape(t, quote=False)


def article_xhtml(src, it):
    parts = [f"<h1>{esc(it['title'])}</h1>"]
    date_txt = it["date"].strftime("%B %-d, %Y") if it["date"] else ""
    parts.append(f"<p class='meta'>{esc(src['name'])}{' · ' + date_txt if date_txt else ''}</p>")
    if it.get("image_file"):
        im = it["image"]
        parts.append(f"<figure><img src='{it['image_file']}' alt='{html.escape(im.get('alt') or it['title'], quote=True)}'/>"
                     f"<figcaption>Image credit: {esc(im['credit'])}</figcaption></figure>")
    first = True
    for k, t in it["paras"]:
        if first and k == "p" and t.strip().lower() == it["title"].strip().lower():
            first = False
            continue
        first = False
        parts.append(f"<h2>{esc(t)}</h2>" if k == "h" else f"<p>{esc(t)}</p>")
    parts.append(f"<p class='src'>Source: {esc(src['name'])}. <a href='{html.escape(it['link'], quote=True)}'>Read the original</a>.</p>")
    return "\n".join(parts)


def build_epub(issue_date, sections, path):
    nice = issue_date.strftime("%B %-d, %Y")
    book = epub.EpubBook()
    book.set_identifier("gatefold-news-" + issue_date.strftime("%Y-%m-%d"))
    book.set_title(f"Daily News — {nice}")
    book.set_language("en")
    book.add_author("Gatefold Reader (compiled from public sources)")
    css = epub.EpubItem(uid="css", file_name="style.css", media_type="text/css", content=CSS)
    book.add_item(css)

    def chap(fname, title, body):
        c = epub.EpubHtml(title=title, file_name=fname, lang="en")
        c.content = f"<html><head><title>{esc(title)}</title></head><body>{body}</body></html>"
        c.add_item(css)
        book.add_item(c)
        return c

    count = sum(len(items) for _, items in sections)
    intro = [f"<p>{count} stories from sources that allow free reuse.</p>"]
    intro_c = chap("intro.xhtml", "Daily News", "\n".join(intro))

    spine = ["nav", intro_c]
    toc = [intro_c]
    n = 0
    for src, items in sections:
        kids = []
        for it in items:
            n += 1
            if it.get("image"):
                fn = f"images/a{n:03d}.jpg"
                book.add_item(epub.EpubItem(uid=f"img{n:03d}", file_name=fn, media_type="image/jpeg", content=it["image"]["data"]))
                it["image_file"] = fn
            c = chap(f"a{n:03d}.xhtml", it["title"], article_xhtml(src, it))
            kids.append(c)
            spine.append(c)
        toc.append((epub.Section(src["name"]), kids))

    lic = ["<h1>Sources and licenses</h1>",
           "<p>Gatefold Reader compiles these stories automatically. It does not edit them. Please read the original for the full, current version, including all photos and graphics. A picture appears here only when the agency page credits it to a US government source; the credit is printed under it.</p>"]
    for src, _ in sections:
        lic.append(f"<h2>{esc(src['name'])}</h2><p>{esc(src['credit'])}</p>")
    lic_c = chap("licenses.xhtml", "Sources and licenses", "\n".join(lic))
    spine.append(lic_c)
    toc.append(lic_c)

    book.toc = toc
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = spine
    epub.write_epub(path, book, {})
    return count


def main():
    tz = zoneinfo.ZoneInfo("America/New_York")
    now = dt.datetime.now(dt.timezone.utc)
    issue_date = now.astimezone(tz).date()
    sections = []
    for src in SOURCES:
        try:
            items = feed_items(src, now) if src["kind"] == "feed" else wikinews_items(src, now)
        except Exception as e:
            log(f"[{src['name']}] failed: {e!r}")
            items = []
        if items:
            sections.append((src, items))
    total = sum(len(i) for _, i in sections)
    if total < 3:
        log("Fewer than 3 stories found; leaving yesterday's issue in place.")
        return 0
    fname = f"news-{issue_date.isoformat()}.epub"
    build_epub(issue_date, sections, os.path.join(OUT_DIR, fname))
    with open(os.path.join(OUT_DIR, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(dict(file=fname, title=f"Daily News — {issue_date.strftime('%B %-d, %Y')}",
                       built=now.isoformat(timespec="seconds"), stories=total), f)
    olds = sorted(p for p in os.listdir(OUT_DIR) if re.fullmatch(r"news-\d{4}-\d{2}-\d{2}\.epub", p))
    for p in olds[:-KEEP_ISSUES]:
        os.remove(os.path.join(OUT_DIR, p))
    pics = sum(1 for _, its in sections for it in its if it.get('image'))
    log(f"Built {fname}: {total} stories, {pics} with pictures")
    return 0


if __name__ == "__main__":
    sys.exit(main())
