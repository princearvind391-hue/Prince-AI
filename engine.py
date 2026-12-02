"""PRINCE AI - research engine. No UI code here, so it can be tested on a PC.

Works WITHOUT any AI service (extractive mode). If an OpenAI-compatible
endpoint is configured, it is used for planning + the final written answer.
All page text is temporary: it lives only inside Researcher.run() and is
deleted before the result is returned.
"""
import gc
import itertools
import re
import threading
import time
from datetime import datetime
from urllib import robotparser
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup

BOT_NAME = "PrinceAI"
USER_AGENT = ("Mozilla/5.0 (Linux; Android 11; Mobile) PrinceAI/1.0 "
              "(personal research agent; respects robots.txt)")
TIMEOUT = 12
MAX_BYTES = 1_500_000          # never read more than 1.5 MB per page (RAM)
MAX_TEXT_CHARS = 8000          # text kept per page
MIN_HOST_DELAY = 1.5           # seconds between hits on the same website
BLOCKED_EXT = (".pdf", ".zip", ".apk", ".exe", ".rar", ".7z", ".dmg", ".msi",
               ".mp4", ".mp3", ".avi", ".mkv", ".jpg", ".jpeg", ".png",
               ".gif", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx")

STOPWORDS = set("""the and for with that this from are was were what how why when
where who which about into your you can will have has had not but all any more most
than then them they their there these those been being does did doing its our out
over also just like some such only very make made give tell explain please find
search research detail details information info report kya hai hain ka ki ke ko me
mein se aur par kaise kyun kyu hota hoti hote tha thi mujhe batao bataiye karo kare
liye wala wali""".split())

BOILER = ("cookie", "subscribe", "sign up", "privacy policy", "all rights reserved",
          "newsletter", "click here", "advertisement", "javascript", "log in to")


class Stopped(Exception):
    pass


class SkipPage(Exception):
    pass


# ----------------------------------------------------------------- text tools
def tokens(text):
    return [w for w in re.findall(r"[^\W_]{3,}", text.lower()) if w not in STOPWORDS]


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def extract_text(content, encoding=None):
    """HTML (bytes or str) -> (title, readable text). Lightweight, html.parser."""
    if isinstance(content, str):
        encoding = None
    soup = BeautifulSoup(content, "html.parser", from_encoding=encoding)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for t in soup(["script", "style", "noscript", "nav", "footer", "header",
                   "aside", "form", "svg", "iframe", "template"]):
        t.decompose()

    def collect(root):
        parts, seen, total = [], set(), 0
        for el in root.find_all(["h1", "h2", "h3", "p", "li"]):
            t = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if el.name in ("p", "li") and len(t) < 40:
                continue
            if len(t) < 3 or t in seen:
                continue
            seen.add(t)
            parts.append(t)
            total += len(t)
            if total >= MAX_TEXT_CHARS:
                break
        return "\n".join(parts)

    root = soup.find("article") or soup.find("main") or soup.body or soup
    text = collect(root)
    if len(text) < 400 and root is not soup:
        text = collect(soup)
    soup.decompose()
    return title[:200], text[:MAX_TEXT_CHARS + 500]


def split_sentences(text):
    out = []
    for line in text.split("\n"):
        for s in re.split(r"(?<=[.!?\u0964])\s+", line):
            s = s.strip()
            if 40 <= len(s) <= 400:
                out.append(s)
    return out


def score_sentence(s, kws):
    hit = len(set(tokens(s)) & kws)
    if hit == 0:
        return 0.0
    score = hit * 2.0 + (0.5 if re.search(r"\d", s) else 0.0)
    low = s.lower()
    if any(b in low for b in BOILER):
        score -= 3
    return score


def top_sentences(text, kws, n=4):
    scored = [(score_sentence(s, kws), i, s) for i, s in enumerate(split_sentences(text))]
    best = sorted([x for x in scored if x[0] > 0], key=lambda x: -x[0])[:n]
    return [(sc, s) for sc, _, s in sorted(best, key=lambda x: x[1])]


NUM_RE = re.compile(r"\d[\d,]*\.?\d*")


def numbers_in(s):
    return {m.rstrip(".,").replace(",", "") for m in NUM_RE.findall(s)} - {""}


def find_conflicts(cands, limit=5):
    """cands: [(score, source_no, sentence)]. Heuristic: same topic, different numbers."""
    out = []
    cands = cands[:40]
    for i, (_, na, ta) in enumerate(cands):
        wa = {w for w in tokens(ta) if not w.isdigit()}
        for _, nb, tb in cands[i + 1:]:
            if na == nb:
                continue
            wb = {w for w in tokens(tb) if not w.isdigit()}
            if jaccard(wa, wb) < 0.3:
                continue
            A, B = numbers_in(ta), numbers_in(tb)
            if A and B and not (A & B):
                out.append("Source [%d]: %s  <->  Source [%d]: %s"
                           % (na, ta[:200], nb, tb[:200]))
                if len(out) >= limit:
                    return out
    return out


def analyze_extractive(task, docs):
    kws = set(tokens(task))
    cands = []
    for d in docs:
        for sc, s in top_sentences(d["text"], kws, 5):
            cands.append((sc, d["n"], s))
    cands.sort(key=lambda x: -x[0])
    chosen = []
    for sc, n, s in cands:
        ts = set(tokens(s))
        dup = next((c for c in chosen if jaccard(ts, c["toks"]) >= 0.5), None)
        if dup:
            dup["sources"].add(n)
            continue
        chosen.append({"text": s, "toks": ts, "sources": {n}, "score": sc})
    chosen.sort(key=lambda c: (-len(c["sources"]), -c["score"]))
    chosen = chosen[:10]
    paras, notes = [], []
    if not chosen:
        notes.append("No sentences matching your question were found in the pages read.")
        return paras, find_conflicts(cands), notes
    paras.append("Key findings (sentences extracted from the pages that were read; "
                 "no AI rewriting):")
    for c in chosen:
        refs = ", ".join(str(n) for n in sorted(c["sources"]))
        tag = " (single source)" if len(c["sources"]) == 1 and len(docs) > 1 else ""
        paras.append("\u2022 %s [%s]%s" % (c["text"], refs, tag))
    return paras, find_conflicts(cands), notes


# ------------------------------------------------------------------ AI (optional)
def ai_enabled(cfg):
    return bool(cfg and cfg.get("base_url") and cfg.get("model"))


def ai_chat(cfg, messages, timeout=120):
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    r = requests.post(cfg["base_url"].rstrip("/") + "/chat/completions", headers=headers,
                      json={"model": cfg["model"], "messages": messages, "temperature": 0.2},
                      timeout=timeout)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


# ------------------------------------------------------------------- researcher
class Researcher:
    def __init__(self, status=None, progress=None, stop_event=None, ai=None, max_pages=6):
        self._status = status or (lambda m: None)
        self._progress = progress or (lambda p: None)
        self.stop = stop_event or threading.Event()
        self.ai = ai or {}
        self.max_pages = max_pages
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._robots = {}
        self._last_hit = {}

    # -- helpers
    def check_stop(self):
        if self.stop.is_set():
            raise Stopped()

    def _sleep(self, secs):
        end = time.time() + secs
        while time.time() < end:
            self.check_stop()
            time.sleep(0.1)

    def _wait_host(self, host):
        last = self._last_hit.get(host)
        if last:
            wait = MIN_HOST_DELAY - (time.time() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_hit[host] = time.time()

    def _allowed(self, url):
        p = urlparse(url)
        host = (p.scheme, p.netloc)      # cache per scheme+host (https vs http fallback)
        if host not in self._robots:
            rp = robotparser.RobotFileParser()
            try:
                r = self.session.get("%s://%s/robots.txt" % (p.scheme, p.netloc), timeout=6)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                elif r.status_code in (401, 403):
                    rp.disallow_all = True
                else:
                    rp.allow_all = True
            except requests.RequestException:
                rp.allow_all = True
            self._robots[host] = rp
        return self._robots[host].can_fetch(BOT_NAME, url)

    # -- planning
    def plan(self, task):
        if ai_enabled(self.ai):
            try:
                txt = ai_chat(self.ai, [
                    {"role": "system", "content": "You write web search queries."},
                    {"role": "user", "content": "Task: %s\nReturn at most 3 short web search "
                     "queries, one per line, no numbering, no other text." % task}], timeout=60)
                qs = [re.sub(r"^[\-\*\d\.\)\s\"']+|[\"']+$", "", l).strip() for l in txt.splitlines()]
                qs = [q for q in qs if 3 <= len(q) <= 120][:3]
                if qs:
                    return qs
            except Exception:
                pass
        parts = [p.strip() for p in re.split(r"\?|;|\bthen\b|\band also\b|\baur phir\b", task, flags=re.I)]
        parts = [p for p in parts if len(p) >= 4][:3] or [task]
        queries = [p[:150] for p in parts]
        kw = tokens(task)
        if len(queries) == 1 and len(kw) >= 2:
            queries.append(" ".join(kw[:6]) + " overview")
        return queries

    # -- searching
    @staticmethod
    def _clean_ddg(href):
        if href.startswith("//"):
            href = "https:" + href
        if "duckduckgo.com/y.js" in href:
            return None
        if "duckduckgo.com/l/" in href:
            qs = parse_qs(urlparse(href).query)
            if "uddg" not in qs:
                return None
            href = unquote(qs["uddg"][0])
        return href if href.startswith(("http://", "https://")) else None

    def search(self, query):
        out = []
        for attempt in range(2):
            self.check_stop()
            try:
                r = self.session.post("https://html.duckduckgo.com/html/", data={"q": query},
                                      timeout=TIMEOUT)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    for a in soup.select("a.result__a"):
                        url = self._clean_ddg(a.get("href", ""))
                        if not url:
                            continue
                        box = a.find_parent(class_="result")
                        sn = box.select_one(".result__snippet") if box else None
                        out.append({"title": a.get_text(" ", strip=True), "url": url,
                                    "snippet": sn.get_text(" ", strip=True) if sn else ""})
                    if out:
                        return out
                r = self.session.get("https://lite.duckduckgo.com/lite/", params={"q": query},
                                     timeout=TIMEOUT)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    for a in soup.select("a.result-link"):
                        url = self._clean_ddg(a.get("href", ""))
                        if url:
                            out.append({"title": a.get_text(" ", strip=True), "url": url,
                                        "snippet": ""})
                    if out:
                        return out
            except requests.RequestException:
                pass
            self._sleep(2)
        return out

    # -- reading
    def fetch_page(self, url):
        path = urlparse(url).path.lower()
        if path.endswith(BLOCKED_EXT):
            raise SkipPage("file download (not opened for safety)")
        urls = ["https://" + url[7:], url] if url.startswith("http://") else [url]
        resp, last_err = None, "network error"
        for u in urls:
            self.check_stop()
            try:
                if not self._allowed(u):
                    raise SkipPage("blocked by robots.txt")
                self._wait_host(urlparse(u).netloc)
                resp = self.session.get(u, stream=True, timeout=TIMEOUT, allow_redirects=True)
                break
            except SkipPage:
                raise
            except requests.RequestException as e:
                last_err = "network error (%s)" % type(e).__name__
        if resp is None:
            raise SkipPage(last_err)
        try:
            if resp.status_code in (401, 402, 403):
                raise SkipPage("login/paywall/blocked (HTTP %d) - not bypassed" % resp.status_code)
            if resp.status_code == 429:
                raise SkipPage("rate limited by site (HTTP 429)")
            if resp.status_code >= 400:
                raise SkipPage("HTTP %d" % resp.status_code)
            ctype = resp.headers.get("Content-Type", "").lower()
            if "html" not in ctype and "text/plain" not in ctype:
                raise SkipPage("not a web page (%s)" % (ctype.split(";")[0] or "unknown"))
            m = re.search(r"charset=([\w\-]+)", ctype)
            buf = bytearray()
            for chunk in resp.iter_content(16384):
                buf.extend(chunk)
                if len(buf) > MAX_BYTES:
                    break
        except requests.RequestException as e:
            raise SkipPage("network error (%s)" % type(e).__name__)
        finally:
            resp.close()
        title, text = extract_text(bytes(buf), m.group(1) if m else None)
        del buf
        if len(text) < 300:
            raise SkipPage("very little readable text (possible login/paywall) - skipped")
        return title or urlparse(url).netloc, text

    # -- AI answer
    def _ai_answer(self, task, docs):
        kws = set(tokens(task))
        blocks = []
        for d in docs:
            ex = " ".join(s for _, s in top_sentences(d["text"], kws, 8)) or d["text"][:1800]
            blocks.append("[%d] %s (%s)\n%s" % (d["n"], d["title"], d["url"], ex[:1800]))
        sys_msg = ("You are a careful research assistant. Use ONLY the numbered sources given. "
                   "Cite them like [1]. If sources disagree, say so explicitly. If information "
                   "is missing or uncertain, say so. Never invent facts, numbers or links. "
                   "Answer in the same language as the question, in short organized paragraphs.")
        txt = ai_chat(self.ai, [{"role": "system", "content": sys_msg},
                                {"role": "user", "content": "Question: %s\n\nSOURCES:\n%s"
                                 % (task, "\n\n".join(blocks))}])
        return [p.strip() for p in re.split(r"\n\s*\n", txt) if p.strip()]

    # -- main
    def run(self, task):
        task = task.strip()
        res = {"task": task, "mode": "", "plan": [], "summary": [], "conflicts": [],
               "notes": [], "sources": [], "skipped": [], "stopped": False,
               "finished": ""}
        docs = []
        try:
            self._status("Understanding the task...")
            self._progress(3)
            queries = self.plan(task)
            res["plan"] = queries
            self._status("Plan: %d search(es): %s" % (len(queries), " | ".join(queries)))

            per_query = []
            for i, q in enumerate(queries):
                self.check_stop()
                self._status("Searching: %s" % q)
                per_query.append(self.search(q))
                self._progress(5 + 20 * (i + 1) / len(queries))
            hits, seen_urls, per_domain = [], set(), {}
            for hit in itertools.chain.from_iterable(itertools.zip_longest(*per_query)):
                if not hit:
                    continue
                dom = urlparse(hit["url"]).netloc
                if hit["url"] in seen_urls or per_domain.get(dom, 0) >= 2:
                    continue
                seen_urls.add(hit["url"])
                per_domain[dom] = per_domain.get(dom, 0) + 1
                hits.append(hit)
            if not hits:
                res["notes"].append("The search returned no results (no internet, or the search "
                                    "engine blocked the request). Nothing was invented.")
                res["mode"] = "No data"
                return self._finish(res, docs)

            attempts = 0
            for hit in hits:
                if len(docs) >= self.max_pages or attempts >= self.max_pages * 2 + 2:
                    break
                self.check_stop()
                attempts += 1
                host = urlparse(hit["url"]).netloc
                self._status("Reading %s (%d/%d)" % (host, len(docs) + 1, self.max_pages))
                try:
                    title, text = self.fetch_page(hit["url"])
                except SkipPage as e:
                    res["skipped"].append({"url": hit["url"], "reason": str(e)})
                    continue
                docs.append({"n": len(docs) + 1, "title": title, "url": hit["url"], "text": text})
                self._progress(25 + 55 * len(docs) / self.max_pages)

            self.check_stop()
            self._status("Analyzing %d page(s)..." % len(docs))
            self._progress(85)
            if not docs:
                res["notes"].append("No page could be read (see skipped list). Nothing was invented.")
                res["mode"] = "No data"
                return self._finish(res, docs)

            paras, conflicts, notes = analyze_extractive(task, docs)
            res["mode"] = "Extractive (no AI service used)"
            if ai_enabled(self.ai):
                try:
                    self._status("AI model is writing the answer...")
                    paras = self._ai_answer(task, docs)
                    res["mode"] = "AI-assisted (model: %s)" % self.ai["model"]
                except Exception as e:
                    notes.append("AI service failed (%s); extracted findings shown instead."
                                 % type(e).__name__)
            res["summary"], res["conflicts"] = paras, conflicts
            res["notes"] += notes
            if len(docs) < 2:
                res["notes"].append("Only one source could be read, so nothing could be cross-checked.")
            res["sources"] = [{"n": d["n"], "title": d["title"], "url": d["url"]} for d in docs]
            return self._finish(res, docs)
        except Stopped:
            res["stopped"] = True
            return self._finish(res, docs)

    def _finish(self, res, docs):
        for d in docs:           # delete temporary research data
            d["text"] = ""
        docs.clear()
        self._robots.clear()
        self._last_hit.clear()
        self.session.close()
        gc.collect()
        res["finished"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        self._progress(100)
        return res


def to_markdown(r):
    L = ["# PRINCE AI - Research Report", "", "**Task:** " + r["task"],
         "**Date:** " + r["finished"], "**Method:** " + r["mode"], "", "## Answer", ""]
    L += [p + "\n" for p in r["summary"]] or ["(no answer)", ""]
    if r["conflicts"]:
        L += ["## Possible conflicting information (automatic check)", ""]
        L += ["- " + c for c in r["conflicts"]] + [""]
    if r["notes"]:
        L += ["## Notes / uncertainty", ""] + ["- " + n for n in r["notes"]] + [""]
    L += ["## Sources", ""]
    L += ["%d. %s - %s" % (s["n"], s["title"], s["url"]) for s in r["sources"]] or ["(none)"]
    if r["skipped"]:
        L += ["", "## Pages skipped", ""] + ["- %s : %s" % (s["url"], s["reason"]) for s in r["skipped"]]
    return "\n".join(L) + "\n"
