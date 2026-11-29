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


def page_paragraphs(url):
    """Fetch the article page and pull its text with trafilatura (fallback: the same cleaner)."""
    raw = http_get(url)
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


SKIP_TITLE = re.compile(r"\b(APOD|Astronomy Picture of the Day)\b|\b(Division|Directorate|Program Office|Office of [A-Z]\w+)$", re.I)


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
    raw = http_get(src["url"])
    if not raw:
        log(f"[{src['name']}] feed unavailable, skipped")
        return []
    fp = feedparser.parse(raw)
    items = []
    for e in fp.entries:
        d = parse_date(e)
        if d and (now - d).days > src["max_age_days"]:
            continue
        title = re.sub(r"\s+", " ", html.unescape(e.get("title", ""))).strip()
        link = (e.get("link") or "").strip()
        link = re.sub(r"[?&]utm_[^&]+", "", link).rstrip("?&")
        if not title or not link:
            continue
        body = ""
        if e.get("content"):
            body = e["content"][0].get("value", "")
        if not body:
            body = e.get("summary", "") or e.get("description", "")
        paras = clean_paragraphs(body)
        if total_chars(paras) < 500:  # only a teaser: open the article page for the full text
            full = page_paragraphs(link)
            if total_chars(full) > total_chars(paras):
                paras = full
        paras = trim_lead(paras, title)
        if SKIP_TITLE.search(title) or total_chars(paras) < 400 or real_paragraphs(paras) < 2:
            log(f"[{src['name']}] not a real news story, skipped: {title[:60]}")
            continue
        items.append(dict(title=title, link=link, date=d, paras=paras))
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
    intro = [f"<h1>Daily News</h1><p class='meta'>{esc(nice)}</p>",
             f"<p>{count} stories from sources that allow free reuse. Every story gives its source and a link to the original.</p>",
             "<h2>In this issue</h2>"]
    for src, items in sections:
        intro.append(f"<p>{esc(src['name'])}: {len(items)} {'story' if len(items) == 1 else 'stories'}.</p>")
    intro_c = chap("intro.xhtml", "Daily News", "\n".join(intro))

    spine = ["nav", intro_c]
    toc = [intro_c]
    n = 0
    for src, items in sections:
        kids = []
        for it in items:
            n += 1
            c = chap(f"a{n:03d}.xhtml", it["title"], article_xhtml(src, it))
            kids.append(c)
            spine.append(c)
        toc.append((epub.Section(src["name"]), kids))

    lic = ["<h1>Sources and licenses</h1>",
           "<p>Gatefold Reader compiles these stories automatically. It does not edit them. Please read the original for the full, current version, including any photos and graphics, which are not included here.</p>"]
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
    log(f"Built {fname}: {total} stories")
    return 0


if __name__ == "__main__":
    sys.exit(main())
