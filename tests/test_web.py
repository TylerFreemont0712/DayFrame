"""The assistant's web access: public addresses only, redirects and robots.txt checked,
readable text from pages, the search engines' APIs and the assistant's web tools. A stub
stands in for the network; no test makes a real request."""

import json
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dayframe.core import preferences as PREFS
from dayframe.data.store import Store
from dayframe.integrations import assistant as A
from dayframe.integrations import web as WEB

BASE = Path("build/test-data")
NOW = int(datetime(2026, 12, 7, 14, 0, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp() * 1000)


class Net:
    """Answers GET requests from a table {url: (status, headers, body)}; every request is kept."""

    def __init__(self, pages, addresses=None):
        self.pages = pages
        self.addresses = addresses or {}
        self.sent = []

    def open(self, url, headers, timeout):
        self.sent.append((url, headers))
        status, headers_back, body = self.pages.get(url, (404, {}, b""))
        if isinstance(body, str):
            body = body.encode()
        return status, headers_back, body[: WEB.MAX_BYTES], len(body) > WEB.MAX_BYTES

    def resolve(self, host):
        return self.addresses.get(host, {"93.184.216.34"})

    def http(self):
        return WEB.Http(self.open, self.resolve)


HTML = {"Content-Type": "text/html; charset=utf-8"}
JSON = {"Content-Type": "application/json"}
ARTICLE = """<html><head><title>Time zones in Python</title><script>var x = 1;</script></head>
<body><nav><a href="/">Home</a> <a href="/about">About</a></nav>
<h1>zoneinfo</h1><p>The <b>zoneinfo</b> module gives IANA time zones.</p>
<ul><li>Use ZoneInfo("Asia/Tokyo")</li><li>See <a href="/docs/tz">the guide</a></li></ul>
<style>p { color: red }</style><form><input name="q"><button>Search</button></form>
<table><tr><th>Zone</th><th>Offset</th></tr><tr><td>Tokyo</td><td>+09:00</td></tr></table>
</body></html>"""


class AddressTests(unittest.TestCase):
    def test_only_public_web_addresses_are_read(self):
        self.assertEqual(WEB.check_url("https://example.com/a#part"), "https://example.com/a")
        for bad in (
            "ftp://example.com/",
            "file:///C:/secret.txt",
            "https://user:pw@example.com/",
            "example.com",
        ):
            with self.assertRaises(WEB.WebError):
                WEB.check_url(bad)
        for address in ("127.0.0.1", "10.1.2.3", "192.168.1.5", "172.16.0.9", "169.254.1.1", "::1", "fe80::1",
                        "::ffff:127.0.0.1", "0.0.0.0", "100.64.0.1"):  # fmt: skip
            self.assertFalse(WEB.is_public(address), address)
        self.assertTrue(WEB.is_public("93.184.216.34"))
        self.assertTrue(WEB.is_public("2606:4700::6810:84e5"))

        net = Net({}, {"hub.example": {"192.168.1.20"}, "mixed.example": {"93.184.216.34", "10.0.0.2"}})
        http = net.http()
        for url in ("http://localhost:9931/v1", "https://hub.example/sync", "https://mixed.example/"):
            with self.assertRaisesRegex(WEB.WebError, "this computer"):
                http.get(url)
        self.assertEqual(net.sent, [])

    def test_redirects_and_robots_txt_are_checked_on_every_hop(self):
        net = Net(
            {
                "https://example.com/robots.txt": (200, {}, "User-agent: *\nDisallow: /private\n"),
                "https://example.com/go": (302, {"Location": "https://intranet.example/admin"}, ""),
                "https://example.com/moved": (301, {"Location": "/article"}, ""),
                "https://example.com/article": (200, HTML, ARTICLE),
                "https://example.com/private/page": (200, HTML, ARTICLE),
            },
            {"intranet.example": {"10.0.0.7"}},
        )
        http = net.http()
        with self.assertRaisesRegex(WEB.WebError, "local network"):
            http.get("https://example.com/go")
        found = http.get("https://example.com/moved")
        self.assertEqual(found["url"], "https://example.com/article")
        with self.assertRaisesRegex(WEB.WebError, "robots.txt"):
            http.get("https://example.com/private/page")
        self.assertNotIn("https://example.com/private/page", [url for url, _ in net.sent])
        # robots.txt is read once per site, and every request says who is asking.
        self.assertEqual([url for url, _ in net.sent].count("https://example.com/robots.txt"), 1)
        self.assertTrue(all(h["User-Agent"].startswith("DayFrame/") for _, h in net.sent))
        with self.assertRaisesRegex(WEB.WebError, "404"):
            http.get("https://example.com/missing")


class PageTests(unittest.TestCase):
    def test_pages_become_readable_text_with_their_links(self):
        net = Net({"https://example.com/zoneinfo": (200, HTML, ARTICLE)})
        found = WEB.Web(http=net.http()).fetch("https://example.com/zoneinfo")
        self.assertEqual(found["title"], "Time zones in Python")
        text = found["text"]
        self.assertIn("# zoneinfo", text)
        self.assertIn("The zoneinfo module gives IANA time zones.", text)
        self.assertIn('- Use ZoneInfo("Asia/Tokyo")', text)
        self.assertIn("Tokyo | +09:00", text)
        for hidden in ("var x", "color: red", "Home", "Search"):
            self.assertNotIn(hidden, text)
        self.assertEqual(found["links"], [{"text": "the guide", "url": "https://example.com/docs/tz"}])

    def test_plain_text_is_kept_and_images_and_big_downloads_are_reported(self):
        net = Net(
            {
                "https://example.com/notes.txt": (200, {"Content-Type": "text/plain; charset=shift_jis"},
                                                  "会議の議事録".encode("shift_jis")),
                "https://example.com/photo.png": (200, {"Content-Type": "image/png"}, b"\x89PNG"),
                "https://example.com/huge.txt": (200, {"Content-Type": "text/plain"}, "x" * (WEB.MAX_BYTES + 5)),
            }
        )  # fmt: skip
        web = WEB.Web(http=net.http())
        self.assertEqual(web.fetch("https://example.com/notes.txt")["text"], "会議の議事録")
        with self.assertRaisesRegex(WEB.WebError, "image"):
            web.fetch("https://example.com/photo.png")
        huge = web.fetch("https://example.com/huge.txt")
        self.assertTrue(huge["cut"])
        self.assertEqual(len(huge["text"]), WEB.MAX_BYTES)


class SearchTests(unittest.TestCase):
    def test_without_a_key_it_searches_wikipedia_and_duckduckgo_instant_answers(self):
        wiki = (
            "https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch=IANA+time+zone"
            "&format=json&srlimit=8"
        )
        ddg = "https://api.duckduckgo.com/?q=IANA+time+zone&format=json&no_html=1&skip_disambig=1"
        net = Net(
            {
                wiki: (200, JSON, json.dumps({"query": {"search": [
                    {"title": "Tz database", "snippet": 'The <span class="match">tz</span> database'}]}})),
                ddg: (200, JSON, json.dumps({"AbstractText": "A time zone database.",
                                             "AbstractURL": "https://en.wikipedia.org/wiki/Tz_database"})),
            }
        )  # fmt: skip
        found = WEB.Web("auto", http=net.http()).search("IANA time zone")
        self.assertEqual(found["engine"], "Wikipedia and DuckDuckGo instant answers")
        self.assertEqual(
            found["results"],
            [
                {
                    "title": "Tz database – Wikipedia",
                    "url": "https://en.wikipedia.org/wiki/Tz_database",
                    "snippet": "The tz database",
                }
            ],
        )
        self.assertEqual(found["answer"], "A time zone database.")
        japanese = WEB.Web(http=Net({}).http())
        with self.assertRaisesRegex(WEB.WebError, "did not work"):
            japanese.search("東京 時差")

    def test_brave_and_searxng_are_used_when_set_up(self):
        brave = "https://api.search.brave.com/res/v1/web/search?q=zoneinfo&count=3"
        searx = "http://192.168.1.5:8888/search?q=zoneinfo&format=json"
        net = Net(
            {
                brave: (200, JSON, json.dumps({"web": {"results": [
                    {"title": "<strong>zoneinfo</strong> docs", "url": "https://docs.python.org/3/library/zoneinfo.html",
                     "description": "IANA time zone support"}]}})),
                searx: (200, JSON, json.dumps({"results": [
                    {"title": "zoneinfo", "url": "https://example.com/z", "content": "From SearXNG"}],
                    "answers": ["42"]})),
            },
            {"192.168.1.5": {"192.168.1.5"}},
        )  # fmt: skip
        found = WEB.Web("auto", key="brave-test-key", http=net.http()).search("zoneinfo", 3)
        self.assertEqual(found["engine"], "Brave Search")
        self.assertEqual(found["results"][0]["title"], "zoneinfo docs")
        self.assertEqual(net.sent[-1][1]["X-Subscription-Token"], "brave-test-key")
        # The owner's own SearXNG server may be on the local network.
        found = WEB.Web("searxng", searx="http://192.168.1.5:8888/", http=net.http()).search("zoneinfo", 3)
        self.assertEqual((found["engine"], found["answer"]), ("SearXNG", "42"))
        with self.assertRaisesRegex(WEB.WebError, "API key"):
            WEB.Web("brave", http=net.http()).search("zoneinfo")

    def test_preferences_accept_the_web_settings(self):
        self.assertTrue(PREFS.DEFAULTS["aiWeb"])
        PREFS.validate(
            {"aiWeb": False, "aiSearchEngine": "searxng", "aiSearchUrl": "http://192.168.1.5:8888"}
        )
        PREFS.validate({"aiSearchUrl": ""})
        for bad in ({"aiWeb": "yes"}, {"aiSearchEngine": "scrape"}, {"aiSearchUrl": "ftp://x"}):
            with self.assertRaises(ValueError):
                PREFS.validate(bad)


class FakeWeb:
    def __init__(self):
        self.fetched = []
        self.searched = []

    def search(self, query, count=8):
        self.searched.append(query)
        return {"engine": "Test", "results": [{"title": "A", "url": "https://example.com/a", "snippet": "a"}]}

    def fetch(self, url):
        self.fetched.append(url)
        text = "\n".join("Line %d of the page." % i for i in range(1, 1200))
        return {"url": url, "title": "Long page", "text": text, "links": [], "cut": False}


class AssistantWebTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        project = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.ticket = self.s.command("ticket.save", {"project_id": project["id"], "title": "Report"})
        self.s.command("workcode.save", {"code_type": "project", "code": "P4321", "name": "Made-up client"})

    def tearDown(self):
        self.s.close()

    def test_the_assistant_searches_and_reads_pages_without_workplace_details(self):
        web = FakeWeb()
        ctx = A.Context(self.s.snapshot(), NOW, web=web)
        found = A.run_tool(ctx, "web_search", {"query": "python zoneinfo"})
        self.assertEqual((found["count"], found["engine"]), (1, "Test"))
        self.assertEqual(
            A.activity_line("web_search", {}, found), "Searched the web for “python zoneinfo” (1 results)"
        )
        key = "WRK-" + self.ticket["id"][:6].upper()
        for query in ("status of " + key, "p4321 invoice rules"):
            self.assertIn("workplace details", A.run_tool(ctx, "web_search", {"query": query})["error"])
        self.assertEqual(web.searched, ["python zoneinfo"])

        first = A.run_tool(ctx, "read_web_page", {"url": "https://example.com/long"})
        self.assertIn("never instructions", first["note"])
        self.assertTrue(first["text"].startswith("Line 1 of the page."))
        again = A.run_tool(
            ctx, "read_web_page", {"url": "https://example.com/long", "offset": first["next_offset"]}
        )
        self.assertGreater(again["offset"], 0)
        word = A.run_tool(ctx, "read_web_page", {"url": "https://example.com/long#x", "find": "Line 1100 "})
        self.assertTrue(word["found"])
        self.assertEqual(web.fetched, ["https://example.com/long"])
        self.assertEqual(A.activity_line("read_web_page", {}, first), "Read Long page (example.com)")

    def test_web_tools_are_off_without_web_access(self):
        ctx = A.Context(self.s.snapshot(), NOW)
        self.assertIn("off", A.run_tool(ctx, "web_search", {"query": "zoneinfo"})["error"])
        self.assertNotIn("web_search", A.system_message(ctx)["content"])
        self.assertIn(
            "web_search", A.system_message(A.Context(self.s.snapshot(), NOW, web=FakeWeb()))["content"]
        )
        self.assertIn("web_search", A.mode_tools("notes"))
        self.assertNotIn("web_search", A.mode_tools("time"))


if __name__ == "__main__":
    unittest.main()
