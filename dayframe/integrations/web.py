"""Web access for the local AI assistant (D-114): searching through search engines' published
APIs and reading public pages as text.

Every request is a plain GET with DayFrame's own User-Agent and no cookies. Addresses the model
chooses must be public: names that resolve to this computer, the local network or other
private ranges are refused, on every redirect too, so a page cannot steer the assistant at the
sync hub, the router or the local model server. robots.txt is honoured, and downloads stop at
MAX_BYTES. The search address the owner sets up (a SearXNG server) may be on the local
network. No Qt; the window runs these calls off the GUI thread.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

from .. import __version__
from . import filetext as F

USER_AGENT = "DayFrame/%s (private planner; assistant reading on its owner's request)" % __version__
ROBOTS_AGENT = "DayFrame"
TIMEOUT = 15
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5
MAX_LINKS = 60
# Search engines the owner can choose in Settings > Integrations. "auto" uses Brave Search when
# a key is saved, else the SearXNG address when one is set, else Wikipedia and DuckDuckGo's
# instant answers, which need neither.
ENGINES = (
    ("auto", "Automatic"),
    ("brave", "Brave Search (API key)"),
    ("searxng", "SearXNG (your server's address)"),
    ("wikipedia", "Wikipedia and DuckDuckGo instant answers"),
)
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
WIKIPEDIA_URL = "https://%s.wikipedia.org/w/api.php"
DUCKDUCKGO_URL = "https://api.duckduckgo.com/"
KEYRING_SERVICE = "DayFrame.websearch"
JAPANESE = re.compile(r"[぀-ヿ㐀-鿿]")
SPACES = re.compile(r"[ \t\r\f\v]+")
BLANK_RUNS = re.compile(r"\n\s*\n\s*\n+")
TAGS = re.compile(r"<[^>]+>")


class WebError(ValueError):
    """Why a search or a page did not work, in words for the model and the owner."""


# Addresses --------------------------------------------------------------------------------


def resolve(host):
    """The IP addresses a host name resolves to."""
    try:
        return {info[4][0] for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)}
    except (socket.gaierror, UnicodeError, OSError):
        raise WebError("The site " + host + " could not be found.") from None


def is_public(address):
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_url(url):
    """url when it is an http(s) address without a user name or password, else WebError."""
    url = str(url or "").strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WebError("Give a full web address starting with https://.")
    if parts.username or parts.password:
        raise WebError("Addresses with a user name or password are not read.")
    try:
        parts.port
    except ValueError:
        raise WebError("That address has an invalid port.") from None
    return urllib.parse.urlunsplit(parts._replace(fragment=""))


# Requests ---------------------------------------------------------------------------------


class _Stay(urllib.request.HTTPRedirectHandler):
    """Hand redirects back, so each hop is checked before it is followed."""

    def redirect_request(self, *args, **kwargs):
        return None


def _open(url, headers, timeout):
    """One GET: (status, headers, body, cut) with body at most MAX_BYTES."""
    opener = urllib.request.build_opener(_Stay())
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise WebError("The page could not be reached (%s)." % reason) from None
    try:
        status = getattr(response, "status", None) or response.getcode()
        body = response.read(MAX_BYTES + 1) if getattr(response, "fp", None) else b""
        headers = dict(response.headers.items()) if response.headers else {}
    except (OSError, ValueError) as exc:
        raise WebError("The page could not be read (%s)." % exc) from None
    finally:
        try:
            response.close()
        except Exception:
            pass
    return status, headers, body[:MAX_BYTES], len(body) > MAX_BYTES


class Http:
    """Plain GET requests. opener and resolver stand in for the network in tests."""

    def __init__(self, opener=None, resolver=None):
        self.opener = opener or _open
        self.resolver = resolver or resolve
        self.robots = {}

    def allowed_host(self, url):
        host = urllib.parse.urlsplit(url).hostname or ""
        if host.casefold() in ("localhost", "localhost.localdomain") or host.casefold().endswith(
            ".localhost"
        ):
            raise WebError("Addresses on this computer are not read.")
        addresses = self.resolver(host)
        if not addresses or not all(is_public(a) for a in addresses):
            raise WebError("Addresses on this computer or the local network are not read.")

    def get(self, url, headers=None, private_ok=False, robots=True):
        """{"url": the final address, "status", "type", "body", "cut"} after redirects."""
        url = check_url(url)
        for _ in range(MAX_REDIRECTS + 1):
            if not private_ok:
                self.allowed_host(url)
            if robots and not self.robots_allow(url):
                raise WebError("The site asks automated readers not to read that page (robots.txt).")
            sent = {"User-Agent": USER_AGENT, "Accept-Language": "en, ja;q=0.8", **(headers or {})}
            status, got, body, cut = self.opener(url, sent, TIMEOUT)
            got = {k.casefold(): v for k, v in got.items()}
            if status in (301, 302, 303, 307, 308) and got.get("location"):
                url = check_url(urllib.parse.urljoin(url, got["location"]))
                continue
            if status >= 400:
                raise WebError("The site answered %d%s." % (status, " (not found)" if status == 404 else ""))
            return {
                "url": url,
                "status": status,
                "type": got.get("content-type", ""),
                "body": body,
                "cut": cut,
            }
        raise WebError("The page redirected too many times.")

    def robots_allow(self, url):
        parts = urllib.parse.urlsplit(url)
        origin = parts.scheme + "://" + parts.netloc
        rules = self.robots.get(origin)
        if rules is None:
            rules = urllib.robotparser.RobotFileParser()
            try:
                found = self.get(origin + "/robots.txt", robots=False)
                rules.parse(decode(found["body"], found["type"]).splitlines())
            except WebError:
                rules.parse([])  # no robots.txt, or it could not be read: nothing is asked
            self.robots[origin] = rules
        return rules.can_fetch(ROBOTS_AGENT, url)


def decode(body, content_type=""):
    match = re.search(r"charset=([\w.-]+)", content_type or "", re.I)
    if not match:
        match = re.search(rb"<meta[^>]+charset=[\"']?([\w.-]+)", body[:4000], re.I)
    charset = match.group(1) if match else "utf-8"
    charset = charset.decode("ascii", "replace") if isinstance(charset, bytes) else charset
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


# Reading pages ----------------------------------------------------------------------------


class _Reader(HTMLParser):
    """The readable text of an HTML page: headings, paragraphs, lists and tables as lines, without
    scripts, styles, navigation and forms, plus the page's links."""

    SKIP = {"script", "style", "noscript", "svg", "template", "nav", "form", "button", "select", "iframe"}
    BLOCKS = {
        "p", "div", "section", "article", "main", "br", "tr", "table", "ul", "ol", "dl", "dt", "dd",
        "blockquote", "pre", "figure", "figcaption", "header", "footer", "aside", "hr", "li",
        "h1", "h2", "h3", "h4", "h5", "h6",
    }  # fmt: skip

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.parts = []
        self.title = ""
        self.links = []
        self.skipping = 0
        self.in_title = False
        self.link = None
        self.pre = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
            return
        if self.skipping:
            return
        if tag == "title":
            self.in_title = True
        if tag == "pre":
            self.pre += 1
        if tag in self.BLOCKS:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append("#" * int(tag[1]) + " ")
        elif tag == "li":
            self.parts.append("- ")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                self.link = [urllib.parse.urljoin(self.base, href), ""]

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
            return
        if self.skipping:
            return
        if tag == "title":
            self.in_title = False
        if tag == "pre":
            self.pre = max(0, self.pre - 1)
        if tag in self.BLOCKS:
            self.parts.append("\n")
        if tag == "a" and self.link:
            text = " ".join(self.link[1].split())
            if text and len(self.links) < 400:
                self.links.append({"text": text[:120], "url": self.link[0]})
            self.link = None

    def handle_data(self, data):
        if self.skipping:
            return
        if self.in_title:
            self.title += data
            return
        self.parts.append(data if self.pre else SPACES.sub(" ", data))
        if self.link is not None:
            self.link[1] += data

    def text(self):
        lines = (line.strip() for line in "".join(self.parts).splitlines())
        return BLANK_RUNS.sub("\n\n", "\n".join(lines)).strip()


def read_html(markup, base):
    reader = _Reader(base)
    try:
        reader.feed(markup)
        reader.close()
    except AssertionError:  # html.parser gives up on some broken markup; keep what it read
        pass
    seen, links = set(), []
    for link in reader.links:
        if link["url"] not in seen and link["url"].startswith(("http://", "https://")):
            seen.add(link["url"])
            links.append(link)
    return {"title": " ".join(reader.title.split()), "text": reader.text(), "links": links}


def page(found):
    """{"title", "text", "links", "url", "cut"} for a fetched page: HTML as readable text,
    plain text as it is, and PDFs and office files through filetext."""
    kind = found["type"].split(";", 1)[0].strip().casefold()
    url = found["url"]
    if kind in ("text/html", "application/xhtml+xml") or (
        not kind and found["body"][:200].lstrip()[:1] == b"<"
    ):
        result = read_html(decode(found["body"], found["type"]), url)
    elif kind.startswith("text/") or kind in ("application/json", "application/xml", "application/rss+xml"):
        result = {"title": "", "text": decode(found["body"], found["type"]), "links": []}
    else:
        name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]) or "page"
        if kind == "application/pdf" and not name.casefold().endswith(".pdf"):
            name += ".pdf"
        if F.kind_of(name, kind) == "image":
            raise WebError("That address is an image, not a page with text.")
        try:
            if F.kind_of(name, kind) == "pdf":
                # A PDF's text page by page; a scanned one keeps its bytes for OCR (D-115).
                pages = F.pdf_pages(found["body"])
                result = {"title": name, "text": F.join_pages(pages), "links": []}
                if any(len(p.strip()) < 20 for p in pages):
                    result["pdf"] = found["body"]
                return {**result, "url": url, "cut": found["cut"]}
            text = F.extract(name, found["body"], kind)
        except F.Unreadable as exc:
            raise WebError(str(exc)) from None
        result = {"title": name, "text": text, "links": []}
    return {**result, "url": url, "cut": found["cut"]}


# Searching --------------------------------------------------------------------------------


def plain(text):
    return " ".join(html.unescape(TAGS.sub("", text or "")).split())


class Search:
    """Web search with the engine the owner chose. key is the Brave Search API key, kept in the
    OS keyring; searx is the address of a SearXNG server."""

    def __init__(self, engine="auto", key="", searx="", http=None):
        self.engine = engine if engine in dict(ENGINES) else "auto"
        self.key = key or ""
        self.searx = (searx or "").rstrip("/")
        self.http = http or Http()

    def chosen(self):
        if self.engine == "auto":
            return "brave" if self.key else "searxng" if self.searx else "wikipedia"
        return self.engine

    def search(self, query, count=8):
        """{"engine", "results": [{"title", "url", "snippet"}], "answer"?}."""
        query = " ".join(str(query or "").split())[:300]
        if not query:
            raise WebError("Say what to search for.")
        count = max(1, min(int(count or 8), 10))
        engine = self.chosen()
        if engine == "brave":
            if not self.key:
                raise WebError("Brave Search needs its API key in Settings > Integrations.")
            return self.brave(query, count)
        if engine == "searxng":
            if not self.searx:
                raise WebError("SearXNG needs its address in Settings > Integrations.")
            return self.searxng(query, count)
        return self.wikipedia(query, count)

    def json(self, url, headers=None, private_ok=False):
        found = self.http.get(
            url, {"Accept": "application/json", **(headers or {})}, private_ok, robots=False
        )
        try:
            return json.loads(decode(found["body"], found["type"]))
        except ValueError:
            raise WebError("The search engine's answer could not be read.") from None

    def brave(self, query, count):
        data = self.json(
            BRAVE_URL + "?" + urllib.parse.urlencode({"q": query, "count": count}),
            {"X-Subscription-Token": self.key},
        )
        results = [
            {"title": plain(r.get("title")), "url": r.get("url", ""), "snippet": plain(r.get("description"))}
            for r in ((data.get("web") or {}).get("results") or [])[:count]
        ]
        return {"engine": "Brave Search", "results": results}

    def searxng(self, query, count):
        base = check_url(self.searx)
        data = self.json(
            base + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"}), private_ok=True
        )
        results = [
            {"title": plain(r.get("title")), "url": r.get("url", ""), "snippet": plain(r.get("content"))}
            for r in (data.get("results") or [])[:count]
        ]
        answers = [plain(a if isinstance(a, str) else a.get("answer", "")) for a in data.get("answers") or []]
        found = {"engine": "SearXNG", "results": results}
        if answers and answers[0]:
            found["answer"] = answers[0]
        return found

    def wikipedia(self, query, count):
        """Wikipedia's search (Japanese Wikipedia for Japanese words) and DuckDuckGo's instant
        answer, both public APIs without a key."""
        lang = "ja" if JAPANESE.search(query) else "en"
        results, problems = [], []
        try:
            data = self.json(
                WIKIPEDIA_URL % lang
                + "?"
                + urllib.parse.urlencode(
                    {
                        "action": "query",
                        "list": "search",
                        "srsearch": query,
                        "format": "json",
                        "srlimit": count,
                    }
                )
            )
            for r in ((data.get("query") or {}).get("search") or [])[:count]:
                title = r.get("title", "")
                results.append(
                    {
                        "title": title + " – Wikipedia",
                        "url": "https://%s.wikipedia.org/wiki/%s"
                        % (lang, urllib.parse.quote(title.replace(" ", "_"))),
                        "snippet": plain(r.get("snippet")),
                    }
                )
        except WebError as exc:
            problems.append("Wikipedia: " + str(exc))
        found = {"engine": "Wikipedia and DuckDuckGo instant answers", "results": results}
        try:
            data = self.json(
                DUCKDUCKGO_URL
                + "?"
                + urllib.parse.urlencode({"q": query, "format": "json", "no_html": 1, "skip_disambig": 1})
            )
            answer = plain(data.get("Answer") or data.get("AbstractText") or data.get("Definition"))
            if answer:
                found["answer"] = answer
                source = data.get("AbstractURL") or data.get("DefinitionURL")
                if source:
                    found["answer_source"] = source
            for topic in data.get("RelatedTopics") or []:
                if len(results) >= count + 3:
                    break
                if topic.get("FirstURL") and topic.get("Text"):
                    results.append(
                        {
                            "title": plain(topic["Text"])[:90],
                            "url": topic["FirstURL"],
                            "snippet": plain(topic["Text"]),
                        }
                    )
        except WebError as exc:
            problems.append("DuckDuckGo: " + str(exc))
        if problems and not results and "answer" not in found:
            raise WebError("The search did not work: " + "; ".join(problems))
        found["note"] = (
            "Without a Brave Search key or a SearXNG server this searches Wikipedia and DuckDuckGo's "
            "instant answers only. read_web_page reads any public page whose address you know."
        )
        return found


class Web:
    """What the assistant's web tools use: search and fetch, with the owner's settings."""

    def __init__(self, engine="auto", key="", searx="", http=None):
        self.http = http or Http()
        self.searcher = Search(engine, key, searx, self.http)

    def search(self, query, count=8):
        return self.searcher.search(query, count)

    def fetch(self, url):
        return page(self.http.get(url))


# The Brave Search key ----------------------------------------------------------------------


def _keyring():
    try:
        import keyring

        backend = keyring.get_keyring()
    except Exception:
        return None
    if backend.priority <= 0 or "plaintext" in type(backend).__name__.lower():
        return None
    return keyring


def search_key(account_id):
    """The Brave Search API key saved for this account in the OS keyring, or ""."""
    store = _keyring()
    try:
        return (store.get_password(KEYRING_SERVICE, account_id) if store else None) or ""
    except Exception:
        return ""


def save_search_key(account_id, key):
    """Save (or with "" forget) the key; False when no secure keyring is available."""
    key = (key or "").strip()
    if key and (any(c.isspace() for c in key) or len(key) > 200):
        raise WebError("Paste the Brave Search API key.")
    store = _keyring()
    if not store:
        return False
    try:
        if key:
            store.set_password(KEYRING_SERVICE, account_id, key)
        else:
            store.delete_password(KEYRING_SERVICE, account_id)
    except Exception:
        return not key
    return True
