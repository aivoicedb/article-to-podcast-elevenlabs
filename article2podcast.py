#!/usr/bin/env python3
"""Turn articles, newsletters and feeds into podcast episodes with ElevenLabs. Python 3.9+, no dependencies."""
import argparse
import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import formatdate
from html.parser import HTMLParser
from pathlib import Path

# AIVoiceDB catalog voices. We promote these and may earn rewards when you use them. Marcus, Colby and Tim Hook earn us more.
VOICES = {
    "marcus": ("egdQA558M1sKeWXK6DIf", "news, tech and business", 206),
    "colby": ("XXxEgZQUteXm4aqJs5PQ", "essays, history and long reads", 177),
    "tim-hook": ("apOzcbHULxCnvWfHPd41", "short, high-energy pieces", 215),
    "miles": ("vSjOBQp24DUB2COr2xI9", "relaxed, chatty newsletters", 212),
    "don": ("8IbUB2LiiCZ85IJAHNnZ", "steady long reads", 161),
}
# These have a custom rate, so ElevenLabs charges extra credits. The multiplier can vary by plan.
DOUBLE_CREDITS = {VOICES[name][0] for name in ("marcus", "colby", "tim-hook")}
# Characters per request that ElevenLabs allows: https://elevenlabs.io/docs/overview/models
LIMITS = {
    "eleven_v4": 100000,
    "eleven_v4_turbo": 100000,
    "eleven_v3": 5000,
    "eleven_flash_v2_5": 40000,
    "eleven_multilingual_v2": 10000,
}
NO_STITCHING = {"eleven_v3"}
CHUNK = 5000
MAX_PAGE = 10_000_000  # bytes read from one page or feed
SHORT = 200  # a page with less text than this is probably not an article
TEXT_TAGS = {"p", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd"}
SKIP = {"script", "style", "noscript", "template", "svg", "math", "nav", "aside", "footer", "form", "button",
        "figure", "table", "pre", "select", "iframe"}
BOXES = {"div", "section", "article", "main", "header", "ul", "ol", "dl", "table", "tr", "td"}
CLUTTER = {"reference", "references", "reflist", "refbegin", "navbox", "catlinks", "toc", "mw-editsection", "mw-jump-link", "hatnote",
           "sidebar", "share", "sharing", "social", "social-share", "related", "related-posts", "comments", "comment-list",
           "breadcrumb", "breadcrumbs", "newsletter-signup", "subscribe", "cookie-banner", "sr-only", "visually-hidden", "screen-reader-text"}
VOID = {"br", "hr", "img", "meta", "link", "input", "col", "wbr", "source", "area", "base", "embed", "track", "param"}


class Problem(Exception):
    """An error with a message for the user."""


class Page(HTMLParser):
    """Collects the title and the text of an article. Uses <article> or <main> when the page has one."""

    def __init__(self, tables=False):
        super().__init__(convert_charrefs=True)
        self.found = {"article": [], "main": [], "body": []}  # (text, is it in a paragraph, heading or list)
        self.open, self.block, self.links = [], None, 0
        self.skipping, self.depth, self.buffer, self.linked = None, 0, [], 0
        self.names, self.title, self.in_title = {}, "", False
        self.tables = tables

    def flush(self):
        text = re.sub(r"\s+", " ", "".join(self.buffer)).strip()
        mostly_links = self.linked > 0.6 * len(text)
        if self.block == "h1" and text:
            self.names.setdefault("h1", text)
        if text and not (mostly_links and (self.block in (None, "li") or len(text) < 40 and self.block == "p")):
            for name in {"body", *self.open}:
                self.found[name].append((text, bool(self.block)))
        self.buffer, self.linked = [], 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("property") == "og:title":
            self.names["og"] = attrs.get("content") or ""
        if tag in VOID:
            if tag == "br":
                self.buffer.append(" ")
            return
        if self.skipping:
            self.depth += tag == self.skipping
            return
        if tag == "title":
            self.in_title = True
        layout = tag == "table" and (self.tables or attrs.get("role") in ("presentation", "none"))  # newsletters are built from tables
        words = set(re.split(r"\s+", (attrs.get("class") or "").lower()))
        if (tag in SKIP and not layout) or attrs.get("role") in ("navigation", "search", "complementary") or (words & CLUTTER and tag not in TEXT_TAGS | {"body", "html", "article", "main"}):
            self.flush()
            self.skipping, self.depth = tag, 1
            return
        self.links += tag == "a"
        if tag in TEXT_TAGS | BOXES:
            self.flush()
            self.block = tag if tag in TEXT_TAGS else None
        if tag in ("article", "main"):
            self.open.append(tag)

    def handle_endtag(self, tag):
        if self.skipping:
            self.depth -= tag == self.skipping
            if not self.depth:
                self.skipping = None
            return
        if tag == "title":
            self.in_title = False
        self.links -= tag == "a" and self.links > 0
        if tag in TEXT_TAGS | BOXES:
            self.flush()
            self.block = None
        if tag in self.open:
            self.open.remove(tag)

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skipping:
            self.buffer.append(data)
            self.linked += len(data.strip()) if self.links else 0

    def result(self):
        self.close()
        self.flush()
        for name in ("article", "main", "body"):
            blocks = self.found[name]
            text = [text for text, in_block in blocks if in_block]
            if sum(map(len, text)) < SHORT:
                text = [text for text, _ in blocks]
            if sum(map(len, text)) >= SHORT:
                break
        text = [re.sub(r"\[(?:\d+|[a-z]|update|edit|citation needed)\]", "", line) for line in text if not re.match(r"The post .* appeared first on .*\.$", line)]
        for number, line in enumerate(text):
            if number >= len(text) / 2 and line.strip(" :").lower() in ("references", "see also", "notes", "further reading", "external links"):
                text = text[:number]
                break
        title = self.names.get("og") or self.title
        heading = self.names.get("h1", "")
        if not title or len(heading) > 3 and title.strip().startswith(heading):
            title = heading
        return re.sub(r"\s+", " ", title).strip(), text


def read_html(text):
    for tables in (False, True):  # some old pages and newsletters keep their text in tables
        page = Page(tables)
        page.feed(text)
        title, paragraphs = page.result()
        if sum(map(len, paragraphs)) >= SHORT:
            break
    return title, paragraphs


def read_markdown(text):
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)  # front matter
    text = re.sub(r"^(```|~~~).*?^\1[^\n]*$", "", text, flags=re.S | re.M)  # code blocks
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)|<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<(https?://)[^>]*>", "", text)
    title = re.search(r"^#\s+(.+?)\s*#*$", text, flags=re.M)
    paragraphs = []
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+]|\d+\.)\s|#)", text):
        if re.fullmatch(r"\s*(?:[-*_]\s*){3,}", block) or re.search(r"^\s*\|.*\|\s*$", block, flags=re.M):
            continue  # a line across the page, or a table
        block = re.sub(r"^\s*(?:#+\s+|>\s?|[-*+]\s+)", "", block, flags=re.M)
        block = re.sub(r"(\*\*|__|`)(.+?)\1", r"\2", block, flags=re.S)
        block = re.sub(r"(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\1(?![\w*])", r"\2", block, flags=re.S)
        block = re.sub(r"\s+", " ", block).strip()
        if block:
            paragraphs.append(block)
    return title[1] if title else "", paragraphs


def fetch(url):
    """Return (address after redirects, content type, text)."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "article2podcast/1.0", "Accept": "text/html, application/rss+xml, application/atom+xml, */*;q=0.5"})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read(MAX_PAGE + 1)
            kind, charset, address = response.headers.get_content_type(), response.headers.get_content_charset(), response.url
    except urllib.error.HTTPError as error:
        raise Problem(f"{url} returned HTTP {error.code}.")
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
        raise Problem(f"Can't open {url}: {getattr(error, 'reason', error)}")
    if len(data) > MAX_PAGE:
        raise Problem(f"{url} is too large.")
    if not charset:
        found = re.search(rb"(?:charset|encoding)\s*=\s*[\"']?([\w-]+)", data[:2000], flags=re.I)
        charset = found[1].decode() if found else "utf-8"
    try:
        return address, kind, data.decode(charset, "replace")
    except LookupError:
        return address, kind, data.decode("utf-8", "replace")


def is_feed(kind, text):
    start = re.sub(r"\A\s*(?:<\?xml.*?\?>|<!--.*?-->|<\?.*?\?>|\s)*", "", text[:5000].lstrip("\ufeff"), flags=re.S)
    return kind in ("application/rss+xml", "application/atom+xml") or bool(re.match(r"<(?:rss|feed|rdf:RDF)\b", start))


FEED_NS = {"", "http://www.w3.org/2005/Atom", "http://purl.org/rss/1.0/", "http://purl.org/rss/1.0/modules/content/"}


def read_feed(address, text, latest):
    """Return the newest entries as (title, link, id, text inside the feed)."""
    if "<!ENTITY" in text:
        raise Problem(f"{address} uses XML features this tool doesn't read.")
    try:
        xml_text = re.sub(r"\A\s*<\?xml\b.*?\?>", "", text.lstrip("\ufeff"), flags=re.S).lstrip()
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        raise Problem(f"{address} looks like a feed, but it isn't valid XML.")
    name = lambda node: node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""
    space = lambda node: node.tag[1:].split("}", 1)[0] if isinstance(node.tag, str) and node.tag.startswith("{") else ""
    entries = []
    for node in root.iter():
        if name(node) not in ("item", "entry"):
            continue
        fields = {}
        for child in node:
            if space(child) not in FEED_NS:
                continue
            key = name(child)
            if key in ("content", "summary", "description", "encoded") and len(child):
                for element in child.iter():
                    if isinstance(element.tag, str) and "}" in element.tag:
                        element.tag = element.tag.rsplit("}", 1)[-1]
                value = html.escape(child.text or "") + "".join(ET.tostring(part, encoding="unicode", method="html") for part in child)
            else:
                value = "".join(child.itertext()).strip()
            if key == "link" and child.get("href"):
                if child.get("rel", "alternate") != "alternate":
                    continue
                value = child.get("href").strip()
            if value and (key not in fields or len(value) > len(fields[key]) and key != "link"):
                fields[key] = value
        link = urllib.parse.urljoin(address, fields.get("link", "")) if fields.get("link") else ""
        guid = fields.get("guid") or fields.get("id") or ""
        body = max((fields.get(key, "") for key in ("encoded", "content", "description", "summary")), key=len)
        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", fields.get("title", "")))).strip()
        entries.append((title, link, guid, body))
    if not entries:
        raise Problem(f"{address} has no entries.")
    return entries[:latest][::-1]  # oldest first, so the newest is made last


def split_long(text, size):
    """Split one paragraph at sentence ends, then at spaces, then anywhere."""
    while len(text) > size:
        window = text[:size]
        ends = [m.end() for m in re.finditer(r"[.!?。！？][\"'”’)]*(?:\s|(?<=[。！？]))", window)]
        cut = ends[-1] if ends else window.rfind(" ") + 1 or size
        yield text[:cut].strip()
        text = text[cut:].strip()
    if text:
        yield text


def chunks(paragraphs, size):
    """Join paragraphs into pieces of at most `size` characters."""
    piece = ""
    for paragraph in paragraphs:
        for part in split_long(paragraph, size):
            if piece and len(piece) + 2 + len(part) > size:
                yield piece
                piece = part
            else:
                piece = f"{piece}\n\n{part}" if piece else part
    if piece:
        yield piece


def explain(status, body):
    try:
        detail = json.loads(body).get("detail")
        code = (detail.get("code") or detail.get("status") or "") if isinstance(detail, dict) else str(detail or "")
    except (ValueError, AttributeError):
        code = ""
    if status == 401:
        return "ElevenLabs rejected the key, or the account is out of credits." + (f" ({code})" if code else "")
    if status == 402:
        if code not in ("", "paid_plan_required"):
            return f"ElevenLabs asked for payment. (402 {code})"
        return "This voice needs a paid ElevenLabs plan over the API. (402)"
    if status == 404:
        if code not in ("", "voice_not_found"):
            return f"ElevenLabs can't find something in this request. (404 {code})"
        return "ElevenLabs can't find this voice ID. (404)"
    return f"ElevenLabs returned HTTP {status}." + (f" ({code})" if code else "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect, because that would send the API key to another address."""

    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def speak(text, voice, model, key, previous):
    """Return (mp3 bytes, request id, characters charged). Retries only when told to slow down."""
    base = os.environ.get("ELEVENLABS_BASE_URL", "https://api.elevenlabs.io").rstrip("/")
    body = {"text": text, "model_id": model}
    if previous and model not in NO_STITCHING:
        body["previous_request_ids"] = previous[-3:]
    request = urllib.request.Request(
        f"{base}/v1/text-to-speech/{urllib.parse.quote(voice, safe='')}?output_format=mp3_44100_128",
        data=json.dumps(body).encode(),
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
    )
    for wait in (5, 20, None):
        try:
            with OPENER.open(request, timeout=600) as response:
                audio = response.read()
                if not audio:
                    raise Problem("ElevenLabs returned no audio.")
                return audio, response.headers.get("request-id"), response.headers.get("character-cost")
        except urllib.error.HTTPError as error:
            message = explain(error.code, error.read())
            if error.code != 429 or wait is None:
                raise Problem(message)
            print(f"  ElevenLabs asked us to slow down. Trying again in {wait} seconds.")
            time.sleep(float(os.environ.get("ARTICLE2PODCAST_WAIT", wait)))
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            raise Problem(f"Connection to ElevenLabs failed: {getattr(error, 'reason', error)}")


def save(path, data):
    """Write to a temporary file first, so a stopped run never leaves half a file."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def bare_mp3(data):
    """Drop tags and the length header, so joined parts play and show the right length."""
    if data[:3] == b"ID3" and len(data) > 10:
        size = (data[6] & 127) << 21 | (data[7] & 127) << 14 | (data[8] & 127) << 7 | data[9] & 127
        data = data[10 + size + (10 if data[5] & 16 else 0):]
    if data[-128:-125] == b"TAG":
        data = data[:-128]
    if len(data) > 40 and data[0] == 0xFF and data[1] & 0xE6 == 0xE2 and data[1] & 0x18 != 0x08:  # MPEG layer III
        mpeg1, mono = data[1] & 0x18 == 0x18, data[3] >> 6 == 3
        start = 4 + (0 if data[1] & 1 else 2) + ((17 if mono else 32) if mpeg1 else (9 if mono else 17))
        rates = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320) if mpeg1 else (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        rate, hertz = data[2] >> 4, data[2] >> 2 & 3
        if data[start:start + 4] in (b"Xing", b"Info") and 0 < rate < 15 and hertz < 3:
            hertz = (44100, 48000, 32000)[hertz] // {3: 1, 2: 2, 0: 4}.get(data[1] >> 3 & 3, 1)
            data = data[(144 if mpeg1 else 72) * rates[rate - 1] * 1000 // hertz + (data[2] >> 1 & 1):]
    return data


def join(paths, target):
    temporary = target.with_name(target.name + ".tmp")
    with open(temporary, "wb") as file:
        for path in paths:
            file.write(bare_mp3(path.read_bytes()))
    os.replace(temporary, target)




def article(title, paragraphs, source):
    """Put the title first, once. Raise a Problem if there is too little to read."""
    if sum(map(len, paragraphs)) < SHORT:
        raise Problem(f"Found almost no article text in {source}. The page may need a sign-in or JavaScript. Save the text to a .txt file and use that.")
    same = lambda text: re.sub(r"\W+", "", text).casefold()
    if title and same(title) not in {same(p) for p in paragraphs[:3]}:
        paragraphs = [title if title[-1] in ".!?" else title + ".", *paragraphs]
    return title or paragraphs[0][:60], paragraphs


def gather(sources, latest, done, failed):
    """Yield (source id, title, paragraphs) for each article. Paragraphs are None when it was already made."""
    for source in sources:
        try:
            yield from read(source, latest, done, failed)
        except Problem as problem:
            print(f"Skipped: {problem}\n", file=sys.stderr)
            failed.append(source)


def read(source, latest, done, failed):
    if not re.match(r"https?://", source, flags=re.I):
        path = Path(source)
        kind = path.suffix.lower()
        if kind not in (".html", ".htm", ".md", ".markdown", ".txt"):
            raise Problem(f"Can't read {source}. Use a web address or a .txt, .md or .html file.")
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
        except OSError as error:
            raise Problem(f"Can't read {source}: {error.strerror}")
        if kind in (".html", ".htm"):
            title, paragraphs = read_html(text)
        elif kind in (".md", ".markdown"):
            title, paragraphs = read_markdown(text)
        else:
            title, paragraphs = "", [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        fallback = re.sub(r"\s+", " ", path.stem.replace("-", " ").replace("_", " ")).strip()
        title, paragraphs = article(title or fallback, paragraphs, source)
        yield hashlib.sha256("\n".join(paragraphs).encode()).hexdigest(), title, paragraphs
        return
    if done(source):
        yield source, source, None
        return
    address, kind, text = fetch(source)
    if not is_feed(kind, text):
        yield (source, *article(*read_html(text), source))
        return
    for title, link, guid, body in read_feed(address, text, latest):
        entry = link or guid or title or hashlib.sha256(body.encode()).hexdigest()
        if done(entry):
            yield entry, title or entry, None
            continue
        _, paragraphs = read_html(body)
        cut = sum(map(len, paragraphs)) < SHORT or re.search(r"(?:…|\.\.\.|\[…\]|\[\.\.\.\]|read more|continue reading)\W*$", paragraphs[-1], flags=re.I)
        if cut and re.match(r"https?://", link, flags=re.I):  # the feed only has a summary
            try:
                page_title, whole = read_html(fetch(link)[2])
                if sum(map(len, whole)) > sum(map(len, paragraphs)):
                    title, paragraphs = title or page_title, whole
            except Problem as problem:
                print(f"Using the text in the feed. {problem}", file=sys.stderr)
        try:
            yield (entry, *article(title, paragraphs, entry))
        except Problem as problem:
            print(f"Skipped: {problem}\n", file=sys.stderr)
            failed.append(entry)


def file_name(title, code):
    clean = re.sub(r"\s+", " ", re.sub(r"[^\w\- ]+", "", title)).strip(" -")[:60].strip(" -")
    return f"{clean} {code[:8]}".strip() + ".mp3"


def write_feed(out, episodes, site, name):
    """Write feed.xml, so a podcast app can play the folder once it is online."""
    site = site.rstrip("/") + "/"
    esc = lambda text: html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text), quote=True)
    items = []
    for episode in reversed(episodes):
        path = out / episode["file"]
        if path.exists():
            link = f"<link>{esc(episode['source'])}</link>" if re.match(r"https?://", episode["source"], flags=re.I) else ""
            items.append(f"<item><title>{esc(episode['title'])}</title>{link}<guid isPermaLink=\"false\">{esc(episode['id'])}</guid>"
                         f"<pubDate>{formatdate(episode['made'], usegmt=True)}</pubDate>"
                         f"<enclosure url=\"{esc(site + urllib.parse.quote(episode['file']))}\" length=\"{path.stat().st_size}\" type=\"audio/mpeg\"/></item>")
    text = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<rss version=\"2.0\" xmlns:itunes=\"http://www.itunes.com/dtds/podcast-1.0.dtd\"><channel>"
            f"<title>{esc(name)}</title><link>{esc(site)}</link><description>Articles read by an AI voice.</description><language>en</language>"
            "<itunes:block>Yes</itunes:block>\n" + "\n".join(items) + "\n</channel></rss>\n")
    save(out / "feed.xml", text.encode())


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Turn articles, newsletters and feeds into podcast episodes with ElevenLabs.")
    parser.add_argument("sources", nargs="+", metavar="source", help="an article or feed address, or a .txt, .md or .html file")
    parser.add_argument("--make", action="store_true", help="create the audio; without this, only show the plan")
    parser.add_argument("--voice", default="marcus", help=f"{', '.join(VOICES)}, or any ElevenLabs voice ID (default: marcus)")
    parser.add_argument("--model", default="eleven_v4", choices=sorted(LIMITS), help="default: eleven_v4")
    parser.add_argument("--latest", type=int, default=3, help="how many of the newest entries to take from a feed (default: 3)")
    parser.add_argument("--out", default="podcast", help="output folder (default: podcast)")
    parser.add_argument("--show", action="store_true", help="print the full text of each article")
    parser.add_argument("--site", help="the web address the folder will have; writes feed.xml for podcast apps")
    parser.add_argument("--name", default="My reading list", help="podcast name in feed.xml")
    parser.add_argument("--yes", action="store_true", help="don't ask before spending credits")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Problem as problem:
        print(f"Error: {problem}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue.", file=sys.stderr)
        return 130


def run(args):
    if args.latest < 1:
        raise Problem("--latest must be 1 or more.")
    if args.site and not re.match(r"https?://", args.site, flags=re.I):
        raise Problem("--site must start with http:// or https://.")
    voice, note, wpm = VOICES.get(args.voice.lower(), (args.voice, "your own choice", 160))
    out = Path(args.out)
    parts, index = out / "parts", out / "episodes.json"
    try:
        episodes = json.loads(index.read_text(encoding="utf-8")) if index.exists() else []
        if not isinstance(episodes, list):
            raise ValueError
    except (OSError, ValueError):
        raise Problem(f"{index} is damaged. Move it away and run this again.")
    code = lambda source: hashlib.sha256(json.dumps([voice, args.model, source]).encode()).hexdigest()[:16]
    made = {episode["id"] for episode in episodes if (out / episode["file"]).exists()}
    size = min(CHUNK, LIMITS[args.model])
    plan, missing, failed = [], {}, []
    for source, title, paragraphs in gather(args.sources, args.latest, lambda source: code(source) in made, failed):
        if code(source) in made or paragraphs is None:
            print(f"{title[:60]}\n  Already made.\n")
            continue
        if any(code(source) == other[0] for other in plan):
            continue
        pieces = []
        for text in chunks(paragraphs, size):
            path = parts / (hashlib.sha256(json.dumps([voice, args.model, text]).encode()).hexdigest()[:24] + ".mp3")
            pieces.append((text, path))
            if not path.exists():
                missing[path] = len(text)
        plan.append((code(source), source, title, pieces))
        whole = "\n\n".join(paragraphs)
        words = len(whole.split())
        print(f"{title[:60]}\n  {len(whole):,} characters, about {max(1, round(words / wpm))} min")
        print(f"\n{whole}\n" if args.show else f"  Starts: {' '.join(whole.split())[:90]}\n  Ends:   {' '.join(whole.split())[-90:]}\n")
    new = sum(missing.values())
    if plan:
        print(f"Voice: {args.voice} ({note}). Model: {args.model}.")
        print(f"To create: {new:,} characters.")
        if voice in DOUBLE_CREDITS:
            print("This voice uses 2x credits, though that can vary by plan. For the standard rate, use --voice miles.")
    if not args.make:
        print("Nothing was sent. Add --make to create the audio." if plan else "Nothing new.")
        return 2 if failed else 0
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if new and not api_key:
        raise Problem("Set ELEVENLABS_API_KEY first.")
    if new and not all(33 <= ord(letter) <= 126 for letter in api_key):
        raise Problem("ELEVENLABS_API_KEY has a space, line break or other character that can't be in a key.")
    if new and not args.yes:
        try:
            answer = input(f"\nThis uses your ElevenLabs credits for {new:,} characters{' at 2x' if voice in DOUBLE_CREDITS else ''}. Type yes to continue: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "yes":
            print("Nothing was sent.")
            return 1
    if plan:
        parts.mkdir(parents=True, exist_ok=True)
    charged = 0
    for key, source, title, pieces in plan:
        previous = []
        for number, (text, path) in enumerate(pieces, 1):
            if path.exists():
                previous = []
                continue
            print(f"  {title[:50]}, part {number} of {len(pieces)}")
            audio, request_id, cost = speak(text, voice, args.model, api_key, previous)
            save(path, audio)
            charged += int(cost) if (cost or "").isdigit() else 0
            previous = (previous + [request_id])[-3:] if request_id else []
        name = file_name(title, key)
        join([path for _, path in pieces], out / name)
        episodes = [episode for episode in episodes if episode["id"] != key]
        episodes.append({"id": key, "title": title, "source": source, "file": name, "made": int(time.time())})
        save(index, json.dumps(episodes, ensure_ascii=False, indent=2).encode())
    print(f"\nDone: {len(plan)} new in {out}" if plan else "Nothing new.")
    if charged:
        print(f"ElevenLabs reported a cost of {charged:,} characters.")
    if args.site and episodes:
        write_feed(out, episodes, args.site, args.name)
        print(f"Wrote {out / 'feed.xml'}")
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
