import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import article2podcast as a

BODY = "This sentence is here to make the article long enough to count as one. " * 4
PAGE = f"""<html><head><title>Rain &amp; Sun | Site</title><style>p{{}}</style></head><body><nav><ul><li>Menu item</li></ul></nav>
<article><h1>Rain &amp; Sun</h1><p>It rained.<br>Then it <a href="/x">stopped</a>.[1]</p><p>{BODY}</p>
<ul><li><a href="/a">Only a link</a></li><li>A real point</li></ul><pre>code()</pre><div class="related"><div>Read next</div><p>Another story</p></div>
<p>The end.</p></article><p>{BODY} Outside.</p><footer><p>Copyright</p></footer></body></html>"""
TABLE = f"<html><title>Old</title><body><table><tr><td><font>{BODY}<br>Last words.</font></td></tr></table></body></html>"


class Web(BaseHTTPRequestHandler):
    pages, gets, calls, script = {}, [], [], []

    def reply(self, status, kind, data, **headers):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.gets.append((self.path, self.headers["xi-api-key"]))
        kind, text = self.pages.get(self.path, (None, ""))
        self.reply(200 if kind else 404, kind or "text/plain", text if isinstance(text, bytes) else text.encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, self.headers["xi-api-key"], body))
        status = self.script.pop(0) if self.script else 200
        data = f"<{len(self.calls)}>".encode() if status == 200 else b'{"detail": {"code": "paid_plan_required"}}'
        self.reply(status, "audio/mpeg", data, request_id=f"req{len(self.calls)}", character_cost=str(2 * len(body["text"])), **({"Location": "/a"} if status == 302 else {}))

    def log_message(self, *args):
        pass


class Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.out = self.dir / "out"
        server = HTTPServer(("127.0.0.1", 0), Web)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.web = f"http://127.0.0.1:{server.server_port}"
        Web.pages, Web.gets, Web.calls, Web.script = {"/a": ("text/html; charset=utf-8", PAGE)}, [], [], []
        patch = unittest.mock.patch.dict(os.environ, ELEVENLABS_BASE_URL=self.web, ELEVENLABS_API_KEY="k", ARTICLE2PODCAST_WAIT="0", no_proxy="127.0.0.1")
        patch.start()
        self.addCleanup(patch.stop)

    def go(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = a.main([*args, "--out", str(self.out)])
        return code, out.getvalue(), err.getvalue()

    def file(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_page_text(self):
        title, text = a.read_html(PAGE)
        self.assertEqual(title, "Rain & Sun")
        self.assertEqual(text, ["Rain & Sun", "It rained. Then it stopped.", BODY.strip(), "A real point", "The end."])

    def test_text_in_tables_and_reference_lists(self):
        self.assertIn("Last words.", a.read_html(TABLE)[1][0])
        page = f"<main><p>{BODY}</p><p>Two</p><h2>References</h2><p>Smith 2020</p></main>"
        self.assertEqual(a.read_html(page)[1], [BODY.strip(), "Two"])

    def test_markdown(self):
        text = "---\nlayout: post\n---\n# My *Post*\n\nSome **bold** and [a link](http://x) with snake_case_name.\n\n```\ncode\n```\n![pic](p.png)\n\n- one\n- two\n\n---\n\n| a | b |\n|---|---|\n\n> Quoted"
        self.assertEqual(a.read_markdown(text), ("My *Post*", ["My Post", "Some bold and a link with snake_case_name.", "one", "two", "Quoted"]))

    def test_plan_sends_nothing(self):
        code, out, err = self.go(self.web + "/a")
        self.assertEqual((code, err, Web.calls), (0, "", []))
        self.assertIn("Nothing was sent", out)
        self.assertFalse(self.out.exists())

    def test_make_then_run_again_costs_nothing(self):
        code, out, err = self.go(self.web + "/a", "--make", "--yes", "--site", "https://me.example/pod", "--name", "Mine & yours")
        self.assertEqual((code, err, len(Web.calls)), (0, "", 1))
        path, key, body = Web.calls[0]
        self.assertEqual(path, "/v1/text-to-speech/egdQA558M1sKeWXK6DIf?output_format=mp3_44100_128")
        self.assertEqual((key, body["model_id"]), ("k", "eleven_v4"))
        self.assertTrue(body["text"].startswith("Rain & Sun\n\nIt rained."))
        self.assertEqual([key for _, key in Web.gets], [None])  # the key never goes to the article's site
        mp3 = next(self.out.glob("*.mp3"))
        self.assertTrue(mp3.name.startswith("Rain Sun "))
        channel = ET.parse(self.out / "feed.xml").getroot()[0]
        self.assertEqual(channel.find("title").text, "Mine & yours")
        enclosure = channel.find("item/enclosure")
        self.assertEqual(enclosure.get("url").replace("%20", " "), "https://me.example/pod/" + mp3.name)
        self.assertEqual(enclosure.get("length"), str(mp3.stat().st_size))
        code, out, _ = self.go(self.web + "/a", "--make", "--yes")
        self.assertEqual((code, len(Web.calls), len(Web.gets)), (0, 1, 1))
        self.assertIn("Already made", out)

    def test_another_voice_makes_a_new_episode(self):
        self.go(self.web + "/a", "--make", "--yes")
        self.go(self.web + "/a", "--make", "--yes", "--voice", "don")
        self.assertEqual(len(Web.calls), 2)
        self.assertEqual(len(list(self.out.glob("*.mp3"))), 2)

    def test_feed_uses_full_text_or_opens_the_page(self):
        full = BODY.replace("sentence", "feed sentence")
        Web.pages["/feed"] = ("application/rss+xml", f"""<?xml version="1.0" encoding="utf-8"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>F</title>
<item><title>Full</title><link>{self.web}/full</link><description>Short</description><content:encoded><![CDATA[<p>{full}</p>]]></content:encoded></item>
<item><title>Summary</title><link>/a</link><description>{full} Read more...</description></item>
<item><title>Third</title><link>{self.web}/c</link></item></channel></rss>""")
        code, out, err = self.go(self.web + "/feed", "--latest", "2", "--show")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([path for path, _ in Web.gets], ["/feed", "/a"])
        self.assertLess(out.index("Summary\n"), out.index("Full\n"))
        self.assertIn("feed sentence", out)
        self.assertIn("It rained.", out)
        self.assertNotIn("Third", out)

    def test_atom_feed(self):
        Web.pages["/atom"] = ("text/xml", f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title type="html">A &lt;b&gt;b&lt;/b&gt; c</title><link rel="self" href="/no"/><link href="/yes"/>
<content type="html">&lt;p&gt;{BODY}&lt;/p&gt;</content></entry></feed>""")
        code, out, err = self.go(self.web + "/atom")
        self.assertEqual((code, err, len(Web.gets)), (0, "", 1))
        self.assertIn("A b c\n", out)

    def feed(self, items, head='<?xml version="1.0"?>'):
        Web.pages["/f"] = ("application/rss+xml", f'{head}<rss xmlns:media="http://search.yahoo.com/mrss/" xmlns:a="http://www.w3.org/2005/Atom"><channel>{items}</channel></rss>')
        return self.go(self.web + "/f", "--show")

    def test_feed_entries_without_links(self):
        same = "".join(f"<item><title>Weekly</title><guid>{n}</guid><description>{BODY}{n}</description></item>" for n in (1, 2))
        self.assertEqual(self.feed(same)[1].count("Weekly\n"), 2)
        bare = "".join(f"<item><description>{BODY}{n}</description></item>" for n in (1, 2))
        self.assertEqual(self.feed(bare)[1].count("characters, about"), 2)

    def test_media_captions_do_not_replace_the_title(self):
        out = self.feed(f"<item><title>Real</title><media:title>A much longer caption</media:title><link>/x</link><description>{BODY}</description></item>")[1]
        self.assertTrue(out.startswith("Real\n"))
        self.assertNotIn("caption", out)

    def test_atom_with_real_markup_keeps_paragraphs(self):
        Web.pages["/x"] = ("application/atom+xml", f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title><link href=" /y "/>
<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>First.</p><p>{BODY}</p><pre>code()</pre></div></content></entry></feed>""")
        out = self.go(self.web + "/x", "--show")[1]
        self.assertIn(f"T.\n\nFirst.\n\n{BODY.strip()}\n", out)
        self.assertNotIn("code()", out)

    def test_feed_with_a_byte_order_mark_and_loose_text(self):
        text = "\ufeff<rss><channel><item><title>T</title><description>A &lt; b <p>Body</p></description></item></channel></rss>"
        self.assertEqual(a.read_feed("x", text, 1)[0][3], "A &lt; b <p>Body</p>")

    def test_old_encodings(self):
        Web.pages["/old"] = ("text/html", f'<META CHARSET="windows-1252"><p>Caf\u00e9 {BODY}</p>'.encode("cp1252"))
        Web.pages["/f"] = ("application/rss+xml", f'<?xml version="1.0" encoding = "ISO-8859-1"?><rss><channel><item><title>Caf\u00e9</title><description>{BODY}</description></item></channel></rss>'.encode("latin-1"))
        out = self.go(self.web + "/old", self.web + "/f")[1]
        self.assertEqual(out.count("Caf\u00e9"), out.count("Caf"))

    def test_feed_file_is_valid_with_odd_titles(self):
        self.assertEqual(self.go(self.file("a.md", f"# - Odd \x08 title\n\n{BODY}"), "--make", "--yes", "--site", "https://me.example")[0], 0)
        item = ET.parse(self.out / "feed.xml").getroot().find("channel/item")
        self.assertTrue(item.find("pubDate").text.endswith("GMT"))
        self.assertTrue(next(self.out.glob("*.mp3")).name.startswith("Odd title "))
        self.assertIn("must start with", self.go(self.web + "/a", "--site", "me.example")[2])

    def test_one_bad_address_does_not_stop_the_rest(self):
        Web.pages["/empty"] = ("text/html", "<p>Sign in</p>")
        code, out, err = self.go(self.web + "/missing", self.web + "/empty", self.web + "/a", self.file("x.pdf", "x"))
        self.assertEqual(code, 2)
        self.assertIn("HTTP 404", err)
        self.assertIn("almost no article text", err)
        self.assertIn("Use a web address", err)
        self.assertIn("Rain & Sun", out)

    def test_a_feed_with_entities_is_refused(self):
        Web.pages["/bomb"] = ("application/rss+xml", '<!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>')
        code, _, err = self.go(self.web + "/bomb")
        self.assertEqual(code, 2)
        self.assertIn("XML features", err)

    def test_edited_file_is_a_new_episode(self):
        for text in (BODY, BODY + "More.", BODY + "More."):
            self.assertEqual(self.go(self.file("my-note.txt", text), "--make", "--yes")[0], 0)
        self.assertEqual(len(Web.calls), 2)
        self.assertTrue(Web.calls[0][2]["text"].startswith("my note.\n\n"))

    def test_double_credits_are_shown_before_paying(self):
        for voice, double in (("marcus", True), ("colby", True), ("tim-hook", True), ("miles", False), ("don", False), ("egdQA558M1sKeWXK6DIf", True)):
            self.assertEqual("uses 2x credits" in self.go(self.web + "/a", "--voice", voice)[1], double, voice)
            with unittest.mock.patch("builtins.input", return_value="y") as ask:
                self.assertEqual(self.go(self.web + "/a", "--make", "--voice", voice)[0], 1)
            self.assertEqual("at 2x" in ask.call_args[0][0], double, voice)
        self.assertEqual(Web.calls, [])

    def test_failed_run_continues_without_paying_twice(self):
        path = self.file("long.txt", "\n\n".join([BODY.strip()] * 25))
        Web.script = [200, 402]
        code, _, err = self.go(path, "--make", "--yes")
        self.assertEqual(code, 2)
        self.assertIn("paid ElevenLabs plan", err)
        self.assertEqual(list(self.out.glob("*.mp3")), [])
        self.assertEqual(self.go(path, "--make", "--yes")[0], 0)
        self.assertEqual(len(Web.calls), 3)
        self.assertEqual(next(self.out.glob("*.mp3")).read_bytes(), b"<1><3>")

    def test_key_does_not_follow_a_redirect(self):
        Web.script = [302]
        self.assertEqual(self.go(self.file("x.txt", BODY), "--make", "--yes")[0], 2)
        self.assertEqual(Web.gets, [])

    def test_feed_keeps_earlier_episodes_newest_first(self):
        for name in ("one.txt", "two.txt"):
            self.go(self.file(name, BODY + name), "--make", "--yes", "--site", "https://me.example")
        titles = [item.text for item in ET.parse(self.out / "feed.xml").getroot().iterfind("channel/item/title")]
        self.assertEqual(titles, ["two", "one"])

    def test_no_key(self):
        os.environ["ELEVENLABS_API_KEY"] = ""
        self.assertIn("Set ELEVENLABS_API_KEY", self.go(self.web + "/a", "--make", "--yes")[2])


if __name__ == "__main__":
    unittest.main()
