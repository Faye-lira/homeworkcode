#!/root/homeworkcode/venv/bin/python3
# -*- coding: utf-8 -*-
"""
Harness Bench 专用 Agent 入口（websearch-bench）。

协议要求：
bench_agent.py --baseurl <模型地址> --key <临时凭据> prompt "<完整题面>"
启动后自动完成一道题并退出，stdout 只输出一组 <hb_result>{...}</hb_result>。

设计要点：
- 所有日志、工具输出、langchain 噪音一律送 stderr，stdout 只留结果块。
- trace 记录严格按文档字段生成（seq 连续、turn、毫秒 time、无多余字段）。
- 自包含实现搜索/抓取/执行，不依赖 src（避免影响 TUI 版本）。
- 搜索后端用 cn.bing.com（该服务器可达），不做 DuckDuckGo。
"""

import sys
import os
import io
import re
import json
import time
import base64
import signal
import contextlib
import traceback
import tempfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, quote_plus, urlparse, parse_qs

# ---------- 关键：先接管 stdout，之后任何 print 都进 stderr ----------
_SYS_OUT = sys.stdout
sys.stdout = sys.stderr

import requests
from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")

MAX_TURNS = int(os.environ.get("BENCH_MAX_TURNS", "10"))
MAX_TOOL_CALLS = int(os.environ.get("BENCH_MAX_TOOL_CALLS", "15"))
MAX_SEARCH_CALLS = int(os.environ.get("BENCH_MAX_SEARCH", "4"))
MAX_FETCH_CALLS = int(os.environ.get("BENCH_MAX_FETCH", "4"))
TOTAL_BUDGET = float(os.environ.get("BENCH_TOTAL_BUDGET", "150"))
REQ_TIMEOUT = float(os.environ.get("BENCH_REQ_TIMEOUT", "50"))
VISION_TIMEOUT = float(os.environ.get("BENCH_VISION_TIMEOUT", "12"))
LOG = os.environ.get("BENCH_LOG", "0") == "1"
_T0 = time.time()

ANSWER_LIMIT = 400_000
TRACE_CELL_LIMIT = 2000
TRACE_RESULT_LIMIT = 6000


def log(*args):
    if LOG:
        print("[bench]", *args, file=sys.stderr, flush=True)


DEBUG_DIR = os.environ.get("BENCH_DEBUG_DIR")


def debug_dump(name, text):
    if not DEBUG_DIR:
        return
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        with open(os.path.join(DEBUG_DIR, name), "a", encoding="utf-8") as f:
            f.write(str(text) + "\n" + "-" * 50 + "\n")
    except Exception:
        pass


def stage(label):
    """阶段耗时（只写调试目录，不影响 stdout 协议）。"""
    if DEBUG_DIR:
        debug_dump("timing.log", "%6.2fs %s" % (time.time() - _T0, label))


# --------------------------------------------------------------------------
# 参数解析（手工解析，避免 prompt 里出现 '-' 开头被 argparse 吃掉）
# --------------------------------------------------------------------------
def parse_args(argv):
    base_url = key = prompt = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--baseurl" and i + 1 < len(argv):
            base_url = argv[i + 1]
            i += 2
            continue
        if a == "--key" and i + 1 < len(argv):
            key = argv[i + 1]
            i += 2
            continue
        if a == "prompt":
            prompt = " ".join(argv[i + 1:])
            break
        if a.startswith("--baseurl="):
            base_url = a.split("=", 1)[1]
        elif a.startswith("--key="):
            key = a.split("=", 1)[1]
        elif a.startswith("prompt="):
            prompt = a.split("=", 1)[1]
        i += 1
    return base_url, key, prompt


# --------------------------------------------------------------------------
# 轨迹写入
# --------------------------------------------------------------------------
class Trace(object):
    def __init__(self, path):
        self.path = path
        self.seq = 0
        self.records = []

    def _base(self, turn, role):
        rec = {
            "seq": self.seq,
            "turn": int(turn),
            "time": int(time.time() * 1000),
            "role": role,
        }
        self.seq += 1
        return rec

    def add(self, turn, role, content, source=None):
        rec = self._base(turn, role)
        rec["content"] = "" if content is None else str(content)
        if source:
            rec["source"] = str(source)
        self.records.append(rec)

    def add_tool(self, turn, name, arguments, result):
        rec = self._base(turn, "tool")
        rec["name"] = str(name)
        rec["arguments"] = arguments if isinstance(arguments, dict) else {"input": str(arguments)}
        rec["result"] = str(result)[:TRACE_RESULT_LIMIT]
        self.records.append(rec)

    def flush(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for rec in self.records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.replace(tmp, self.path)


# --------------------------------------------------------------------------
# 搜索 / 抓取 / 执行 工具
# --------------------------------------------------------------------------
def _clean_bing_url(href):
    if not href:
        return ""
    if href.startswith("http"):
        return href
    try:
        q = parse_qs(urlparse(href).query)
        u = q.get("u", [""])[0]
        if u.startswith("a1"):
            b = u[2:]
            b += "=" * (-len(b) % 4)
            return base64.urlsafe_b64decode(b).decode("utf-8", "ignore")
    except Exception:
        pass
    if href.startswith("/"):
        return "https://cn.bing.com" + href
    return href


def _norm_title(t):
    return re.sub(r"\s+", "", t or "")[:60]


SKIP_HOSTS = ("bing.com", "microsoft.com", "beian.miit.gov.cn", "e.qq.com",
              "e.360.cn", "bbs.360.cn", "wenda.so.com", "zhidao.baidu.com/liuyan")

AUTH_HOSTS = (
    "baike.baidu.com", "zhihu.com", "hkexnews.hk", "hkex.com.hk", "cninfo.com.cn",
    "eastmoney.com", "sina.com.cn", "sina.cn", "163.com", "qq.com", "thepaper.cn",
    "xinhuanet.com", "news.cn", "people.com.cn", "caixin.com", "yicai.com", "stcn.com",
    "arxiv.org", "nature.com", "science.org", "ieee.org", "acm.org", "nist.gov",
    "bipm.org", "who.int", "un.org", "unesco.org", "worldbank.org", "imf.org",
    "nasa.gov", "esa.int", "github.com", "openai.com", "deepmind.com",
    "cctv.com", "chinadaily.com.cn", "gov.cn",
)
AUTH_SUFFIX = (".gov", ".gov.cn", ".edu", ".edu.cn", ".mil", ".int")
LOW_HOSTS = ("csdn.net", "jianshu.com", "360doc.com", "docin.com", "doc88.com",
             "taobao.com", "zhangyue.com", "xueshu.baidu.com")


def _host(url):
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return ""


def _host_rank(url):
    h = _host(url)
    if not h:
        return 3
    if any(h == a or h.endswith("." + a) or h.endswith(a) for a in AUTH_HOSTS):
        return 0
    if any(h.endswith(s) for s in AUTH_SUFFIX):
        return 0
    if any(l in h for l in LOW_HOSTS):
        return 2
    return 1


_LINK_ANCHOR_RE = re.compile(r'<a[^>]+href="([^"]*link\?url=[^"]+)"[^>]*>(.*?)</a>', re.S)


def _parse_link_anchors(html, base_host):
    """移动版/新版搜索结果页兜底：从 /link?url= 跳转锚点里抽标题。"""
    out = []
    seen = set()
    for m in _LINK_ANCHOR_RE.finditer(html or ""):
        href = (m.group(1) or "").replace("&amp;", "&")
        title = re.sub(r"<[^>]+>", " ", m.group(2) or "")
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) < 6 or len(title) > 120:
            continue
        if href.startswith("/"):
            href = "https://" + base_host + href
        key = _norm_title(title)
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title, "url": href, "snippet": ""})
        if len(out) >= 12:
            break
    return out


def _parse_results(html, engine, base_host):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    seen = set()

    def push(title, href, snippet=""):
        title = (title or "").strip()
        href = (href or "").strip()
        if len(title) < 4 or not href or href.startswith("javascript"):
            return
        if href.startswith("/"):
            href = "https://" + base_host + href
        if not href.startswith("http"):
            return
        if any(h in href for h in SKIP_HOSTS):
            return
        key = _norm_title(title)
        if key in seen:
            return
        seen.add(key)
        snippet = re.sub(r"阅读更多|展开全部|\s+", " ", snippet or "").strip()[:220]
        out.append({"title": title, "url": href, "snippet": snippet})

    if engine == "bing":
        for li in soup.select("li.b_algo"):
            a = li.select_one("h2 a") or li.select_one("h3 a")
            if not a:
                continue
            cap = li.select_one(".b_caption p") or li.select_one("p")
            push(a.get_text(" ", strip=True), _clean_bing_url(a.get("href", "")),
                 cap.get_text(" ", strip=True) if cap else "")

    for tag in soup.find_all(["h3", "h2"]):
        a = tag.find("a", href=True)
        if not a:
            continue
        parent = tag.parent
        snippet = parent.get_text(" ", strip=True) if parent else ""
        if len(snippet) > 400:
            snippet = snippet[:400]
        push(a.get_text(" ", strip=True), a.get("href", ""), snippet)
        if len(out) >= 12:
            break

    if not out:
        out = _parse_link_anchors(html, base_host)
    return out


def _rss_results(xml_text):
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return []
    out = []
    for it in root.findall(".//item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = re.sub(r"\s+", " ", it.findtext("description") or "").strip()
        if title and link:
            out.append({"title": title, "url": link, "snippet": desc[:220]})
    return out


_TT_SCRIPT_RE = re.compile(r'<script[^>]*>\s*(\{"data"\s*:.*?)\s*</script>', re.S)


def _toutiao_results(html, limit=12):
    """头条搜索页内嵌 JSON：每块一个结果，含 title / abstract / source_url / datetime。"""
    out = []
    seen = set()
    for m in _TT_SCRIPT_RE.finditer(html or ""):
        try:
            obj = json.loads(m.group(1))
        except Exception:
            continue
        d = obj.get("data") if isinstance(obj, dict) else None
        if not isinstance(d, dict):
            continue
        title = re.sub(r"<[^>]+>", "", d.get("title") or "").strip()
        abstract = re.sub(r"<[^>]+>", "", d.get("abstract") or "").strip()
        url = (d.get("source_url") or d.get("open_url") or d.get("article_url")
               or d.get("url") or "")
        url = (url or "").strip()
        if url.startswith("//"):
            url = "https:" + url
        if len(title) < 4 or not url.startswith("http"):
            continue
        key = _norm_title(title)
        if key in seen:
            continue
        seen.add(key)
        date = str(d.get("datetime") or d.get("publish_time") or "")[:19]
        snippet = (abstract[:200] + (" " + date if date else "")).strip()
        out.append({"title": title, "url": url, "snippet": snippet})
        if len(out) >= limit:
            break
    return out


_Q_PLATFORM = ("知乎", "小红书", "抖音", "微博", "b站", "百度", "官网", "主页",
               "账号", "用户", "大v", "视频")


def _core_query(q):
    """去掉平台名/泛化限定词，得到更短的核心 query（中文引擎多词时会退化时兜底）。"""
    parts = [p for p in q.split() if p]
    if len(parts) <= 1:
        return ""
    keep = [p for p in parts if p.strip(":：").lower() not in _Q_PLATFORM]
    if keep and len(keep) < len(parts):
        return " ".join(keep)
    return ""


def web_search(query, count=8, timeout=14):
    """多引擎合并搜索：权威域名优先、同域最多 2 条、按相关度截断。"""
    query = (query or "").strip()
    if not query:
        return "搜索词为空。"

    # 搜索引擎对引号/全角标点处理不一致，统一去掉引号再查
    engine_q = re.sub(r'[\'"“”‘’]', " ", query)
    engine_q = re.sub(r"\s+", " ", engine_q).strip() or query
    core_q = _core_query(engine_q)

    engines = [
        ("toutiao", "https://so.toutiao.com/search", "keyword", "so.toutiao.com"),
        ("bing", "https://cn.bing.com/search", "q", "cn.bing.com"),
        ("bing-rss", "https://cn.bing.com/search", "q", "cn.bing.com"),
        ("so360", "https://m.so.com/s", "q", "m.so.com"),
        ("sogou", "https://www.sogou.com/web", "query", "www.sogou.com"),
    ]

    def run(job):
        eng, q = job[0], job[1]
        name, url, param, host = eng
        try:
            if name == "bing-rss":
                r = requests.get(url, params={param: q, "format": "rss"},
                                 headers={"User-Agent": UA,
                                          "Accept-Language": "zh-CN,zh;q=0.9"},
                                 timeout=timeout)
                if r.status_code != 200 or "<rss" not in r.text[:600].lower():
                    return [], "%s:status%s" % (name, r.status_code)
                res = _rss_results(r.text)
                return res, "%s:%d" % (name, len(res))
            if name == "toutiao":
                r = requests.get(url, params={param: q, "dvpf": "pc"},
                                 headers={"User-Agent": UA,
                                          "Accept-Language": "zh-CN,zh;q=0.9"},
                                 timeout=timeout)
                if r.status_code != 200 or len(r.text) < 2000:
                    return [], "%s:status%s/len%d" % (name, r.status_code, len(r.text))
                res = _toutiao_results(r.text)
                return res, "%s:%d" % (name, len(res))
            r = requests.get(
                url, params={param: q},
                headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                timeout=timeout,
            )
            if r.status_code != 200 or len(r.text) < 2000:
                return [], "%s:status%s" % (name, r.status_code)
            res = _parse_results(r.text, name, host)
            return res, "%s:%d" % (name, len(res))
        except Exception as e:
            return [], "%s:ERR %s" % (name, str(e)[:60])

    collected = []
    seen = set()
    infos = []
    jobs = [((e, engine_q)) for e in engines]
    if core_q:
        jobs += [((e, core_q)) for e in engines]
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for part, info in ex.map(run, jobs):
                infos.append(info)
                for item in part:
                    key = _norm_title(item["title"])
                    if key in seen:
                        continue
                    seen.add(key)
                    collected.append(item)
    except Exception as e:
        return "搜索失败（网络）：%s" % e
    debug_dump("search_debug.log", "%s => %s" % (query, " | ".join(infos)))

    if not collected:
        return "搜索无结果：可换更具体的关键词（加'公告''财报''数据''官网'或英文）再试。"

    terms = _terms(query)

    def rel(item):
        text = (item["title"] + " " + item["snippet"]).lower()
        s = 0
        for t in terms:
            if t in text:
                s += 2 if len(t) >= 3 else 1
        return s

    scored = [(it, rel(it)) for it in collected]
    max_s = max([s for _, s in scored] or [0])
    if max_s >= 2:
        scored = [x for x in scored if x[1] >= 2]
    elif max_s == 1:
        scored = [x for x in scored if x[1] >= 1]
    if max_s > 0:
        scored.sort(key=lambda x: (-x[1], _host_rank(x[0]["url"])))

    picked = []
    per_host = {}
    for it, _score in scored:
        h = _host(it["url"])
        if per_host.get(h, 0) >= 3:
            continue
        per_host[h] = per_host.get(h, 0) + 1
        picked.append(it)
        if len(picked) >= count:
            break

    body = "\n".join("- %s\n  %s\n  %s" % (i["title"], i["url"], i["snippet"]) for i in picked)
    if len(body) > 3600:
        body = body[:3600]
    head = "搜索词：%s（多引擎合并，权威来源已优先）\n\n" % query
    if max_s == 0:
        head = ("搜索词：%s\n（提示：没有找到与关键词高度匹配的结果，下面只是弱相关线索，"
                "建议换 2-4 个更短更准的关键词重试）\n\n") % query
    return head + body


def _pdf_text(data, limit):
    reader_cls = None
    try:
        from pypdf import PdfReader as reader_cls  # noqa
    except Exception:
        try:
            from PyPDF2 import PdfReader as reader_cls  # noqa
        except Exception:
            return "（PDF 附件，服务器缺少解析库）"
    try:
        reader = reader_cls(io.BytesIO(data))
        parts = []
        for page in reader.pages[:20]:
            parts.append(page.extract_text() or "")
        text = "\n".join(parts)
        return text[:limit] if text.strip() else "（PDF 无可提取文本）"
    except Exception as e:
        return "（PDF 解析失败：%s）" % e


STOPWORDS = {"什么", "哪些", "多少", "怎么", "如何", "请问", "以及", "是否", "哪个",
             "一下", "关于", "根据", "按照", "进行", "这个", "那个"}


def _terms(query):
    q = (query or "").lower()
    toks = re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fa5]{2,}", q)
    out = []

    def add(t):
        if t and t not in STOPWORDS and t not in out:
            out.append(t)

    for t in toks:
        add(t)
        # 中文长词补 2 字片段，兼容搜索引擎的分词差异（长词 → 相邻两字片段）
        if re.match(r"^[\u4e00-\u9fa5]+$", t) and len(t) >= 3:
            for i in range(min(len(t) - 1, 4)):
                add(t[i:i + 2])
    return out[:16]


def _select_relevant(text, query, limit):
    """按关键词挑出页面中最相关的段落，避免把整页噪音塞给模型。"""
    terms = _terms(query)
    if not terms or not text:
        return text[:limit]
    paras = [p.strip() for p in text.split("\n") if p.strip()]
    scored = []
    for i, p in enumerate(paras):
        low = p.lower()
        score = sum(1 for t in terms if t in low)
        if score:
            scored.append((score, i, p))
    if not scored:
        return text[:limit]
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = []
    total = 0
    for score, i, p in scored:
        if total + len(p) > limit and chosen:
            break
        chosen.append((i, p))
        total += len(p)
    chosen.sort()
    head = "（以下为页面中与问题最相关的段落）\n"
    return head + "\n".join(p for _, p in chosen)[:limit]


UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")


def _fetch_header_sets(url):
    """多套请求头轮换：带 Referer 常能绕过 403 反爬（实测 qbitai 等站有效）。"""
    return [
        {"User-Agent": UA, "Referer": "https://www.baidu.com/",
         "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
         "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
        {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        {"User-Agent": UA_MOBILE, "Referer": "https://www.baidu.com/",
         "Accept-Language": "zh-CN,zh;q=0.9"},
    ]


def _fetch(url, timeout=25):
    """依次尝试多套请求头，返回 (resp, err)。总耗时不超过 timeout（避免单 URL 卡 75s）。"""
    last = "未知错误"
    deadline = time.time() + max(3.0, timeout)
    for i, heads in enumerate(_fetch_header_sets(url)):
        left = deadline - time.time()
        if left < 1.5:
            break
        per = left if i == len(_fetch_header_sets(url)) - 1 else min(left, max(4.0, timeout * 0.5))
        try:
            resp = requests.get(url, headers=heads, timeout=(min(5.0, per), per),
                                allow_redirects=True)
        except Exception as e:
            last = str(e)[:120]
            continue
        if resp.status_code < 400:
            if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "ascii"):
                resp.encoding = resp.apparent_encoding or "utf-8"
            return resp, None
        last = "HTTP %s" % resp.status_code
        if resp.status_code not in (401, 403, 429, 503):
            break
    return None, last


def _wp_search(base, query, limit=6, timeout=20):
    """WordPress REST API 搜索（量子位实测可绕 403，且直接给出文章发布时间）。"""
    q = quote_plus(query or "")
    for path in ("/wp-json/wp/v2/posts?search=%s&per_page=%d&_fields=title,date,link",
                 "/wp-json/wp/v2/search?search=%s&per_page=%d"):
        resp, _err = _fetch(base + (path % (q, limit)), timeout=timeout)
        if resp is None:
            continue
        try:
            data = json.loads(resp.text)
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        out = []
        for it in data:
            if not isinstance(it, dict):
                continue
            title = it.get("title")
            if isinstance(title, dict):
                title = title.get("rendered") or ""
            link = it.get("link") or it.get("url") or ""
            date = it.get("date") or ""
            title = re.sub(r"<[^>]+>", "", (title or "")).strip()
            if title and link:
                out.append({"title": title, "url": link, "date": date[:19]})
        if out:
            return out
    return []


def _ithome_tag_search(query, limit=8, timeout=15):
    """IT之家标签页（/tag/<英文词>/）能稳定返回近期新闻列表。"""
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-.]{1,}", query or "")
    if not words:
        return []
    resp, _err = _fetch("https://www.ithome.com/tag/%s/" % quote_plus(words[0].lower()),
                        timeout=timeout)
    if resp is None:
        return []
    try:
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception:
        return []
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        t = a.get_text(" ", strip=True)
        href = a["href"]
        if len(t) < 10 or "ithome.com/" not in href or href in seen:
            continue
        if "/tag" in href or "tags/" in href:
            continue
        seen.add(href)
        out.append({"title": t, "url": href, "date": ""})
        if len(out) >= limit:
            break
    return out


def news_search(query, limit=8):
    """中文科技媒体检索（量子位 WordPress 接口 + IT之家标签页），带发布时间。"""
    items = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(_wp_search, "https://www.qbitai.com", query, limit)
        f2 = ex.submit(_ithome_tag_search, query, limit)
        for f in (f1, f2):
            try:
                items += f.result()
            except Exception:
                pass
    if not items:
        return "科技媒体未检索到相关报道，改用 web_search 换其他关键词。"
    seen, lines = set(), []
    for it in items:
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        lines.append("- %s\n  时间：%s\n  %s" % (it["title"], it["date"] or "未标注", it["url"]))
        if len(lines) >= limit:
            break
    return "科技媒体报道（含发布时间，可直接引用时间）：\n" + "\n".join(lines)


def _zhihu_profile(token):
    """知乎用户公开 API（HTML 主页常 403，此接口可直接拿到回答数等统计）。
    注意：不能带 Referer，否则会触发 need_login 403。"""
    try:
        r = requests.get(
            "https://www.zhihu.com/api/v4/members/%s" % quote(token, safe=""),
            params={"include": "name,headline,description,answer_count,articles_count,"
                               "question_count,follower_count,voteup_count,url_token"},
            headers={"User-Agent": UA_MOBILE}, timeout=15)
        if r.status_code != 200:
            return None
        d = r.json()
        if not isinstance(d, dict) or d.get("error"):
            return None
        return d
    except Exception:
        return None


def _zhihu_profile_text(d):
    fields = [("name", "昵称"), ("url_token", "知乎 ID"), ("headline", "一句话简介"),
              ("description", "个人描述"), ("answer_count", "回答数"),
              ("articles_count", "文章数"), ("question_count", "提问数"),
              ("follower_count", "关注者数"), ("voteup_count", "获赞数")]
    lines = []
    for k, label in fields:
        v = d.get(k)
        if v not in (None, ""):
            lines.append("%s：%s" % (label, v))
    lines.append("主页：https://www.zhihu.com/people/%s" % (d.get("url_token") or ""))
    return "知乎用户主页数据（来自知乎公开 API，实时数值）：\n" + "\n".join(lines)


_HK_FIN_GLOSSARY = {
    "上市开支": "listing expenses", "上市费用": "listing expenses", "上市開支": "listing expenses",
    "招股": "listing offering", "收入": "revenue", "营业收入": "revenue", "收益": "revenue",
    "毛利": "gross profit", "毛利率": "gross margin", "净亏损": "net loss", "净利": "net profit",
    "期内亏损": "loss for the period", "年度亏损": "loss for the year",
    "研发": "research and development", "研发开支": "research and development expenses",
    "研发费用": "research and development expenses", "销售及营销": "selling and marketing",
    "行政开支": "administrative expenses", "一般及行政": "general and administrative",
    "现金及现金等价物": "cash and cash equivalents", "经营活动现金流": "operating activities",
    "总资产": "total assets", "总负债": "total liabilities", "净资产": "net assets",
    "员工": "employees", "雇员": "employees", "董事": "directors", "薪酬": "remuneration",
    "配售": "placing", "可转换债券": "convertible bonds", "商誉": "goodwill",
    "中期业绩": "interim results", "年度业绩": "annual results", "年报": "annual report",
    "中期报告": "interim report", "收入增长": "revenue increased", "亏损": "loss",
}


def _hkex_prefix(name):
    url = ("https://www1.hkexnews.hk/search/prefix.do?callback=callback&lang=ZH"
           "&type=A&name=%s&market=SEHK" % quote(name))
    resp, _err = _fetch(url, timeout=15)
    if resp is None:
        return []
    m = re.search(r"(\{.*\})", resp.text, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return []
    out = []
    for it in (data.get("stockInfo") or [])[:12]:
        code = str(it.get("code") or "").strip()
        sid = it.get("stockId")
        if code and sid:
            out.append((str(sid), code.zfill(5), it.get("name") or ""))
    return out


def _looks_like_bond(name):
    n = name or ""
    return bool(re.search(r"\b[NB]\d{3,}", n)) or (n.endswith("-R") and len(n) > 12)


def _sina_hk_suggest(text):
    """新浪港股联想搜索：公司名/中文名 → [(code5, name)]。"""
    try:
        r = requests.get(
            "https://suggest3.sinajs.cn/suggest/type=31&key=%s" % quote(text or ""),
            headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"},
            timeout=15)
        r.encoding = "gbk"
        body = r.text.split('"')[1] if '"' in r.text else ""
    except Exception:
        return []
    out = []
    for part in body.split(";"):
        f = part.split(",")
        if len(f) >= 3 and re.fullmatch(r"\d{5}", f[2] or ""):
            out.append((f[2], f[0]))
    return out


def _hkex_resolve(text):
    """公司名/代码 → [(stockId, code5, name)]。优先匹配正股（过滤债券/票据）。"""
    t = (text or "").strip()
    if not t:
        return []
    if re.fullmatch(r"\d{1,5}", t):
        code = t.zfill(5)
        for sid, c, n in _hkex_prefix(code):
            if c == code:
                return [(sid, c, n)]
        return []
    cands = [(sid, c, n) for sid, c, n in _hkex_prefix(t) if not _looks_like_bond(n)]
    if not cands:
        for code, name in _sina_hk_suggest(t):
            if _looks_like_bond(name):
                continue
            for sid, c, n in _hkex_prefix(code):
                if c == code:
                    return [(sid, c, n)]
    return cands[:3]


def _hkex_ann_list(stock_id, lang="ZH", months=18):
    """港交所披露易公告列表（titleSearchServlet）。"""
    import datetime
    today = datetime.date.today()
    start = today - datetime.timedelta(days=months * 30)
    out = []
    seen = set()
    windows = [(start, today)]
    for win_from, win_to in windows + [(start - datetime.timedelta(days=365), start)]:
        params = {"sortDir": "0", "sortByOptions": "DateTime", "category": "0",
                  "market": "SEHK", "stockId": stock_id, "documentType": "-1",
                  "fromDate": win_from.strftime("%Y%m%d"),
                  "toDate": win_to.strftime("%Y%m%d"),
                  "title": "", "searchType": "0", "t1code": "-2", "t2Gcode": "-2",
                  "t2code": "-2", "rowRange": "100", "lang": lang}
        try:
            r = requests.get(
                "https://www1.hkexnews.hk/search/titleSearchServlet.do",
                params=params,
                headers={
                    "User-Agent": UA,
                    "Referer": ("https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=%s"
                                % lang.lower()),
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/javascript, */*; q=0.01"},
                timeout=25)
            items = json.loads((r.json().get("result") or "[]"))
        except Exception:
            break
        for it in items:
            link = it.get("FILE_LINK") or ""
            if link in seen:
                continue
            seen.add(link)
            out.append(it)
        if len(items) < 90:
            break
    return out


def _hk_text_from_pdf(link, limit=60000):
    """下载港交所英文 PDF 并抽文本（英文版 PDF 文本可正常提取，中文版为 CID 乱码故只用英文版）。"""
    if not link or not link.lower().endswith(".pdf"):
        return ""
    url = ("https://www1.hkexnews.hk" + link) if link.startswith("/") else link
    try:
        r = requests.get(url, headers={"User-Agent": UA,
                                       "Referer": "https://www1.hkexnews.hk/"},
                         timeout=60)
        if r.status_code != 200 or r.content[:4] != b"%PDF":
            return ""
        reader_cls = None
        try:
            from pypdf import PdfReader as reader_cls  # noqa
        except Exception:
            try:
                from PyPDF2 import PdfReader as reader_cls  # noqa
            except Exception:
                return ""
        rd = reader_cls(io.BytesIO(r.content))
        parts = []
        for page in rd.pages[:80]:
            parts.append(page.extract_text() or "")
        return ("\n".join(parts))[:limit]
    except Exception:
        return ""


def _text_snippets(text, terms, win=150, limit=2200, max_segs=6):
    """在一大段文本里找关键词，返回上下文片段（按命中词条相关性挑选，按出现顺序输出）。"""
    flat = re.sub(r"[ \t\u3000]+", " ", text or "")
    flat = flat.replace("\x00", "")
    low = flat.lower()
    hits = []
    for t in terms:
        tl = (t or "").lower().strip()
        if len(tl) < 3:
            continue
        start = 0
        while True:
            i = low.find(tl, start)
            if i < 0:
                break
            hits.append((i, i + len(tl), len(tl)))
            start = i + len(tl)
            if len(hits) > 400:
                break
    if not hits:
        return ""
    # 以“命中词更长更具体”的片段优先，合并重叠窗口
    hits.sort(key=lambda h: (-h[2], h[0]))
    chosen = []
    for a, b, _l in hits:
        a2, b2 = max(0, a - win), min(len(flat), b + win)
        merged = False
        for seg in chosen:
            if a2 <= seg[1] and b2 >= seg[0]:
                seg[0], seg[1] = min(seg[0], a2), max(seg[1], b2)
                merged = True
                break
        if not merged:
            chosen.append([a2, b2])
        if len(chosen) >= max_segs * 2:
            break
    chosen.sort()
    out, total = [], 0
    for a, b in chosen[:max_segs]:
        piece = re.sub(r"\s{2,}", " ", flat[a:b].replace("\n", " ")).strip()
        out.append("…" + piece + "…")
        total += len(piece)
        if total >= limit:
            break
    return "\n".join(out)[:limit]


def _hk_query_terms(query):
    q = (query or "").strip()
    if not q:
        return []
    terms = list(_terms(q))
    toks = re.findall(r"[a-z0-9]{2,}", q.lower())
    for i in range(len(toks) - 1):
        ph = toks[i] + " " + toks[i + 1]
        if ph not in terms:
            terms.append(ph)
    for zh, en in _HK_FIN_GLOSSARY.items():
        if zh in q and en not in terms:
            terms.append(en)
    return terms


def _hk_date_key(d):
    """港交所 DATE_TIME 是 dd/mm/yyyy，转成 yyyymmdd 便于排序。"""
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", d or "")
    if m:
        return m.group(3) + m.group(2) + m.group(1)
    return d or ""


def hk_filings(stock, query=""):
    """港股上市公司公告检索：公司名/代码 → 港交所公告列表 → 匹配公告 PDF 原文摘录。"""
    stock = (stock or "").strip()
    query = (query or "").strip()
    if not stock:
        return "缺少参数 stock（公司名或港股代码）。"
    cands = _hkex_resolve(stock)
    if not cands:
        return ("未能解析港股代码：%s（可换更短的英文简称重试，如 Tencent / Xiaomi；"
                "或直接传 5 位代码如 00700）。" % stock)

    sid, code, name = cands[0]
    if re.fullmatch(r"\d{1,5}", stock):
        want = stock.zfill(5)
        for c in cands:
            if c[1] == want:
                sid, code, name = c
                break
    zh_list = _hkex_ann_list(sid, lang="ZH")
    if not zh_list:
        return "未获取到 %s（%s）在港交所的公告列表。" % (code, name)
    en_list = _hkex_ann_list(sid, lang="EN")

    # 用英文版列表按时间对齐，拿到同一公告的英文 PDF 链接（英文 PDF 可正常抽文本）
    en_by_time = {}
    for it in en_list:
        en_by_time.setdefault(it.get("DATE_TIME") or "", []).append(it)

    qterms = _hk_query_terms(query)

    def tscore(title):
        t = (title or "").lower()
        s = 0
        for w in qterms:
            if w and w.lower() in t:
                s += 3 + len(w)
        return s

    anns = []
    for it in zh_list:
        title = (it.get("TITLE") or "")
        col = (it.get("LONG_TEXT") or "")
        en_link = ""
        en_title = ""
        for e in en_by_time.get(it.get("DATE_TIME") or "", []):
            if e.get("FILE_LINK", "").lower().endswith(".pdf"):
                en_link = e.get("FILE_LINK") or ""
                en_title = (e.get("TITLE") or "") + " " + (e.get("LONG_TEXT") or "")
                break
        full_text = title + " " + col + " " + en_title
        sc = tscore(full_text)
        anns.append({"date": (it.get("DATE_TIME") or "")[:10],
                     "title": title.replace("\n", " "),
                     "col": col.replace("&#x2f;", "/").replace("\n", " "),
                     "link": it.get("FILE_LINK") or "",
                     "en_link": en_link,
                     "score": sc})

    by_date = sorted(anns, key=lambda a: _hk_date_key(a["date"]), reverse=True)
    ranked = sorted(by_date, key=lambda a: -a["score"])

    lines = ["港股公告检索：%s %s（港交所披露易，最近 %d 条公告）" % (code, name, len(anns))]
    lines.append("—— 公告列表（标题与关键词更匹配的排前面）——")
    for a in ranked[:12]:
        lines.append("%s | %s | %s" % (a["date"], a["col"], a["title"]))

    matched = [a for a in ranked if a["score"] > 0][:2]
    if not matched:
        matched = by_date[:2]

    lines.append("")
    lines.append("—— 匹配公告的全文摘录（英文版公告原文）——")
    found = False
    for a in matched[:3]:
        text = _hk_text_from_pdf(a.get("en_link") or "")
        if not text:
            continue
        snip = _text_snippets(text, qterms)
        if not snip:
            snip = ("（未直接找到关键词，以下为公告开头部分）\n"
                    + re.sub(r"\s{2,}", " ", text[:1200]).strip())
        found = True
        lines.append("【%s | %s】" % (a["date"], a["title"]))
        lines.append(snip)
        lines.append("")
    if not found:
        lines.append("（未能读取到公告正文）")
    return "\n".join(lines)[:5000]


def web_fetch(url, query="", limit=5000, timeout=25):
    url = (url or "").strip()
    if not url:
        return "url 为空。"
    # 知乎用户主页：HTML 常 403，优先走公开 API 拿统计数字（回答数/文章数等）
    try:
        _pu = urlparse(url)
        _zh_host = (_pu.netloc or "").lower().endswith("zhihu.com")
    except Exception:
        _pu, _zh_host = None, False
    if _zh_host:
        mz = re.search(r"/(?:people|org)/([^/?#]+)", _pu.path or "")
        if mz:
            prof = _zhihu_profile(mz.group(1))
            if prof:
                return _zhihu_profile_text(prof)
    resp, err = _fetch(url, timeout=timeout)
    if resp is None:
        return "抓取失败（该站点无法访问或反爬，请换其他来源）：%s" % err
    if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "ascii"):
        resp.encoding = resp.apparent_encoding or "utf-8"

    ctype = (resp.headers.get("content-type") or "").lower()
    if "pdf" in ctype or url.lower().split("?")[0].endswith(".pdf"):
        return _pdf_text(resp.content, limit)

    if any(k in ctype for k in ("csv", "json", "plain", "markdown", "xml")):
        body = resp.text
        return _select_relevant(body, query, limit) if query else body[:limit]

    try:
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception:
        return resp.text[:limit]

    for tag in soup(["script", "style", "noscript", "svg", "header", "footer", "nav", "form"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = [ln.strip() for ln in text.splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    if not text.strip():
        return "（页面无正文文本）"
    return _select_relevant(text, query, limit) if query else text[:limit]


class _ExecTimeout(Exception):
    pass


def _alarm_handler(signum, frame):
    raise _ExecTimeout("执行超时")


def run_python(code, timeout=int(os.environ.get("BENCH_EXEC_TIMEOUT", "30"))):
    code = code or ""
    buf = io.StringIO()
    old = None
    try:
        old = signal.signal(signal.SIGALRM, _alarm_handler)
        signal.alarm(max(1, int(timeout)))
    except Exception:
        old = None
    try:
        with contextlib.redirect_stdout(buf):
            exec(compile(code, "<agent>", "exec"), {"__builtins__": __builtins__})
        out = buf.getvalue().strip()
        return out if out else "执行成功（无输出）"
    except _ExecTimeout:
        return "执行超时（>%ss）" % timeout
    except Exception as e:
        return "执行报错：%s: %s" % (type(e).__name__, e)
    finally:
        try:
            signal.alarm(0)
            if old is not None:
                signal.signal(signal.SIGALRM, old)
        except Exception:
            pass


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "联网搜索，返回若干条标题/链接/摘要。查最新新闻、事实、人物、数据时使用；可换不同关键词多次搜索。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "抓取网页、CSV/JSON/TXT/PDF 等附件正文。传 query 可只返回与问题相关的段落，避免噪音。核实细节时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "完整 URL"},
                    "query": {"type": "string", "description": "要在这个页面里找的关键词（建议传题目核心词）"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "news_search",
            "description": "在中文科技媒体（量子位、IT之家）里检索近期报道，直接返回标题+发布时间+链接。查 AI 公司、大模型、产品或科技事件的最新进展、发布/公布时间时优先用它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": '关键词，2-4 个词，如 "主体 + 事件"'}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hk_filings",
            "description": "检索港股上市公司的公告（业绩公告、中期/年度报告、招股书、月报表等），返回港交所公告列表与含关键词的公告原文摘录。查港股公司财报数据、业绩数字、上市开支等披露信息时优先用它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "stock": {"type": "string",
                              "description": "港股公司英文简称（如 MiniMax、Tencent）或 5 位股票代码（如 00100）"},
                    "query": {"type": "string",
                              "description": '要查的公告类型或指标关键词，如 "中期业绩 上市开支" 或 "中期业绩 listing expenses"（2-4 个词）'},
                },
                "required": ["stock"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_python",
            "description": "在本机执行 Python 代码并返回标准输出。用于计算、日期换算、数据处理，也可用它把结果文件写到当前工作目录。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "要执行的 Python 代码"}
                },
                "required": ["code"],
            },
        },
    },
]


def call_tool(name, args):
    try:
        if name == "web_search":
            return web_search(args.get("query", ""))
        if name == "news_search":
            return news_search(args.get("query", ""))
        if name == "hk_filings":
            return hk_filings(args.get("stock", ""), args.get("query", ""))
        if name == "web_fetch":
            return web_fetch(args.get("url", ""), args.get("query", ""))
        if name == "run_python":
            return run_python(args.get("code", ""))
        return "未知工具：%s" % name
    except Exception as e:
        return "工具执行异常：%s: %s" % (type(e).__name__, e)


# --------------------------------------------------------------------------
# 模型调用
# --------------------------------------------------------------------------
SYSTEM_PROMPT = """你是参加 websearch-bench 评测的「联网事实检索与核验」智能体。你有工具：web_search（多引擎搜索）、news_search（中文科技媒体检索，带发布时间）、hk_filings（港股上市公司公告检索与全文摘录）、web_fetch（读网页/PDF/表格，知乎用户主页会自动返回其回答数等数据）、run_python（计算与写文件）。

铁律：
- 答案必须来自你本次实际检索到的原文证据，优先使用证据中的确切数字、日期、人名；不得编造来源。
- 证据冲突时，采信官方/权威来源（政府与统计部门官网、企业公告与交易所披露、学术机构、官方新闻稿、百科、权威媒体）；自媒体、论坛、聚合站只作线索。
- 检索受阻时先换 1-2 种思路（换更短的关键词、换英文关键词、直接抓机构官网、抓 PDF、换新闻源，或改用专门的检索工具），尽力拿到原文；确实只拿到相近证据时，给出最可能的具体值并简短注明依据，不要轻易只回复"无法确认"。
- 【华人作者姓名强制规则】：若仅从 Crossref / 外文期刊元数据拿到汉语拼音形式的华人作者，**禁止直接靠拼音脑补、音译生成中文汉字姓名**。必须额外发起中文检索，使用查询模板：`论文标题 机构 第一作者` / `拼音姓名 所属单位 中文姓名`，从高校官网、学院新闻、中文成果公告等中文页面提取网页原文中出现的汉字名字；多次检索完全找不到汉字姓名，则只能输出原始拼音，并注明“未检索到权威来源的中文汉字姓名”，严禁自行编造汉字。
- 【历史快照/截至某日统计强制规则】：题干明确要求「截至XX日期」的统计、计数类问题，**不能直接使用当前实时网页数据充当历史快照结果**；优先尝试历史归档站点；若归档访问失败，拿到实时值必须显式备注“该数值为实时值，非题干要求的该日期快照数据”，不可以把实时值直接当作答案数字。

检索方法：
1. 先判断题目要什么（一个数字 / 日期 / 名称 / 清单 / 一份文件），提取 2-4 个核心实体词。
2. 科技/AI/公司/产品类事件，优先用 news_search（它返回报道标题与发布时间），query 用"主体 + 关键事件"两三个词。
3. 其他事实、政策、人物、数据用 web_search 宽搜，query 控制在 2-4 个词，不要堆一长串关键词，也不要加引号。若返回结果明显不相关（例如出现大量单字词典释义、同名无关大公司），说明关键词组合没搜到，立刻改换更短、更独特的关键词（例如只保留人名/作品名/专有名词）重试。
3b. 人名/作品名类问题：第一搜就用"人名"两三个字本身（或 site:zhihu.com 人名），不要把"知乎 大v 回答数"这类限定词堆进 query——中文引擎会对多词 query 退化成单字释义；拿到主页链接后直接 web_fetch 该主页。
3c. 网络热词/口诀/梗类问题（问提出者、出处、最早来源）：除了原短语，还必须换一次"事件专名"再搜：媒体常给此类梗起 2-5 字简称（如"XX理论""XX文学""XX定律""XX效应"），用"<该简称> 提出者""<该简称> 是谁提出的""<该简称> 回应""<该简称> 是什么梗"去搜；摘要里出现人名/年龄/身份（如"某大学学生"）时，用该人名或"该简称 + 人名"再搜一次并 web_fetch 原文核实。若只搜到年龄/身份（如"18岁学生"）而没有人名，再试"<该简称> 提出者 大学生""<该简称> 提出者 本人""<该简称> 第一人"，或把该身份词加进 query。问"最早提出者/出处"的题一定要落到具名的人（姓名+身份/学历），不要停在"网友""博主"这种泛称上；若连着 2-3 次搜索都只返回同一批泛泛科普文、没有任何具名来源，就是关键词不对，别再重复加限定词。
4. 涉及港股/上市公司财报、业绩公告、招股书披露（如"某公司 2026 中期业绩里某项开支是多少"）：直接用 hk_filings(stock=公司英文简称或 5 位代码, query=公告类型/指标关键词)。它会列出港交所公告并摘录公告原文中含关键词的段落（摘录来自英文版公告，query 里可同时写中文和英文关键词，例如 "中期业绩 listing expenses"）。
5. 线索指向具体页面（财报、公告、官方通报、百科词条、新闻正文、知乎用户主页）时，用 web_fetch 打开它，并把题目核心词填入 query 只取相关段落。知乎用户主页直接传其主页链接即可拿到回答数等统计。
6. 没找到就换更精准的词：加"公告""财报""数据""官网"等限定词，或换英文再搜。换词只能细化，不能把题目问的对象换成别的国家/机构/事件/年份。
7. 搜索与抓取有次数上限，够用就停，不要反复抓同一站点。
8. 需要计算、单位换算、日期推算时用 run_python；题目要求产出文件时用 run_python 写到当前工作目录。

附件规则：
- 上下文里标注"图片文字内容"的是附件图片经 OCR 转出的文字，是题目的关键线索：把里面的机构名、任务名、编号、年份、人名、表格字段全部读出来再检索，表格内容按行理解。
- OCR 可能有错字（0/O、1/l、形近汉字）。图中的数字、编号、英文拼写要再用检索或抓原文核对。
- 根据图片线索确定了实体（地点、机构、遗产项目、会议等）后，用该实体名去搜索并打开官方页面核对，不要停在图片文字本身。
- 只有图片链接、读不到内容时，按题目其余文字线索定位，不要臆测。

环境提示（通用）：
- 中文搜索引擎对多词 query 分词较差，结果跑偏（退化成单字、泛泛词条）时立刻改用英文 query，或直接去对应机构官网/站内路径抓取。
- 部分站点有反爬（403/验证码），web_fetch 已内置多套请求头重试；仍失败就换其他来源，不要反复重试同一 URL。搜索结果里 www.toutiao.com/article/... 或 /a<数字> 这类头条文章页是 JS 渲染，web_fetch 读不到正文，不要浪费时间抓它；直接用它的标题和摘要作线索，或去抓其他来源。
- 常见可用的权威来源类型：国际组织官网（域名通常是缩写 .org / .int）、政府与统计部门（.gov / .gov.cn）、交易所披露、大学与学术机构、官方新闻稿、主流媒体与百科。

输出规范：
- 只输出答案本身，不写"我搜索了…""根据搜索结果…"这类过程描述。
- 先给核心结论（数字/日期/名称），多问逐项列出，总长不超过 200 字。
- 精确到题目要求的粒度（要求精确到分钟就写 22:01）。
- 不用"约/大约/左右/若干"这类模糊词；有确切值就写确切值。
- 用和题目相同的语言作答。
- 只有确实没有任何线索时才写"无法确认"；只要有相关证据就要落到具体数字/日期/名称上。
- 学历/学位类问题：必须同时写出学位名称和学历层次的标准说法（本科→"学士，本科"；硕士研究生→"硕士，研究生"；博士→"博士，研究生"）。例如"某人：学士，本科（在读，某大学大一学生）"。不要只写"本科在读"或"大一学生"而漏掉"学士"二字。
- 题目带"截至某日"的计数类问题：只能采用该日期之前或当日发布的数据/快照；若只拿到晚于截止日的实时值，要注明是实时值。"""


def _headers(key):
    return {"Authorization": "Bearer %s" % key, "Content-Type": "application/json"}


def resolve_model(session, base_url, key):
    env_model = os.environ.get("BENCH_MODEL")
    if env_model:
        return env_model
    for suffix in ("/models", "/v1/models"):
        try:
            r = session.get(base_url + suffix, headers=_headers(key), timeout=20)
            if r.ok:
                data = r.json()
                items = data.get("data") or data.get("models") or []
                for it in items:
                    mid = it.get("id") if isinstance(it, dict) else str(it)
                    if mid:
                        log("model =", mid)
                        return mid
        except Exception:
            continue
    return "gpt-4o-mini"


def chat_once(session, base_url, key, payload, retries=2):
    url = base_url + "/chat/completions"
    last = None
    for attempt in range(retries + 1):
        try:
            r = session.post(url, headers=_headers(key), json=payload, timeout=REQ_TIMEOUT)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise RuntimeError("HTTP %s: %s" % (r.status_code, r.text[:500]))
            return r.json()
        except Exception as e:
            last = e
            if isinstance(e, requests.exceptions.Timeout):
                retries = min(retries, attempt + 1)
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
            raise
    raise last


def _message_text(data):
    try:
        msg = data["choices"][0]["message"]
    except Exception:
        return ""
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(p.get("text", ""))
            elif isinstance(p, str):
                parts.append(p)
        content = "".join(parts)
    return (content or "").strip()


# --------------------------------------------------------------------------
# 附件解析（题目里形如 ![附件 1](url) 或 [附件 2](url)）
# --------------------------------------------------------------------------
ATT_RE = re.compile(r"(!?)\[([^\]]{0,40})\]\((https?://[^\s)]+)\)")


def extract_attachments(prompt):
    items = []
    seen = set()
    for bang, label, url in ATT_RE.findall(prompt or ""):
        if url in seen:
            continue
        seen.add(url)
        items.append({"is_image": bang == "!", "label": label.strip(), "url": url})
    return items


_OCR_ENGINE = None


def _get_ocr():
    """懒加载本地 OCR 引擎（rapidocr，纯 CPU，无需联网）。"""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _OCR_ENGINE = RapidOCR()
            log("OCR 引擎就绪")
        except Exception as e:
            log("OCR 不可用：", str(e)[:120])
            _OCR_ENGINE = False
    return _OCR_ENGINE or None


def _ocr_rows_to_text(res):
    """把 OCR 结果按版面还原成多行文本（同一行内按横向位置拼接）。"""
    items = []
    for box, txt, _score in res:
        t = (txt or "").strip()
        if not t:
            continue
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append((min(ys), min(xs), t))
    if not items:
        return ""
    items.sort(key=lambda x: (x[0], x[1]))
    heights = [items[i + 1][0] - items[i][0] for i in range(len(items) - 1)]
    heights = [h for h in heights if h > 0]
    gap = max(10, (sorted(heights)[len(heights) // 2] * 0.6) if heights else 12)
    rows, cur, row_y = [], [], None
    for y, x, t in items:
        if row_y is None or abs(y - row_y) <= gap:
            cur.append((x, t))
            if row_y is None:
                row_y = y
        else:
            rows.append(cur)
            cur = [(x, t)]
            row_y = y
    if cur:
        rows.append(cur)
    lines = []
    for row in rows:
        row.sort(key=lambda p: p[0])
        lines.append("   ".join(t for _x, t in row))
    return "\n".join(lines)


def ocr_image_url(url, timeout=20):
    """下载题面图片并在本地 OCR，返回识别文本；失败返回 None。"""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout, allow_redirects=True)
        if r.status_code >= 400:
            log("图片下载失败：HTTP", r.status_code)
            return None
        data = r.content or b""
        if len(data) < 512:
            log("图片过小：", len(data))
            return None
        ext = ".jpg" if data[:3] == b"\xff\xd8\xff" else ".png"
        fd, path = tempfile.mkstemp(suffix=ext)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            engine = _get_ocr()
            if not engine:
                return None
            res, _ = engine(path)
            if not res:
                log("OCR 无文本")
                return None
            return _ocr_rows_to_text(res) or None
        finally:
            try:
                os.unlink(path)
            except Exception:
                pass
    except Exception as e:
        log("OCR 失败：", str(e)[:150])
        return None


def describe_image(session, base_url, key, model, url, timeout=None):
    """尝试用平台模型的视觉能力读图；模型不支持则返回 None。"""
    timeout = timeout or VISION_TIMEOUT
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text",
                 "text": "请读图回答：1) 逐字读出图中所有可见文字（标题、机构名、编号、日期、"
                         "表格/列表内容）；2) 如果图中是可数物体（如骰子、点阵、图形、图标），"
                         "准确数出总数并说明怎么数的；3) 简述图表结构。不要推测图中没有的信息。"},
                {"type": "image_url", "image_url": {"url": url}},
            ],
        }],
        "temperature": 0,
        "stream": False,
    }
    t0 = time.time()
    try:
        r = session.post(base_url + "/chat/completions", headers=_headers(key),
                         json=payload, timeout=timeout)
        stage("vision HTTP %s %.1fs" % (r.status_code, time.time() - t0))
        if r.status_code >= 400:
            log("vision 不可用：HTTP %s" % r.status_code)
            return None
        txt = _message_text(r.json())
        return txt or None
    except Exception as e:
        stage("vision ERR %.1fs %s" % (time.time() - t0, str(e)[:80]))
        log("vision 失败：", str(e)[:150])
        return None


def attachment_context(prompt, trace, turn, session=None, base_url=None, key=None, model=None):
    """把文本类附件抓下来塞进上下文；图片尝试视觉识别。"""
    blocks = []
    for idx, att in enumerate(extract_attachments(prompt), 1):
        label = att["label"] or ("附件 %d" % idx)
        if att["is_image"]:
            t_att = time.time()
            desc = ocr_image_url(att["url"])
            stage("ocr done %.1fs len=%d" % (time.time() - t_att, len(desc or "")))
            src = "本地 OCR 识别"
            if (not desc or len(desc) < 12) and session is not None:
                vis = describe_image(session, base_url, key, model, att["url"])
                if vis:
                    if desc:
                        desc = desc + "\n" + vis
                        src = "本地 OCR + 模型视觉"
                    else:
                        desc = vis
                        src = "模型视觉识别"
            if desc:
                trace.add(turn, "context", desc, source=att["url"])
                blocks.append(
                    "【%s · 图片文字内容（%s，可能有错字，关键数字和拼写请用搜索核实）】\n%s"
                    % (label, src, desc))
            else:
                text = "（图片附件，OCR 与视觉均失败，只能拿到链接）"
                trace.add(turn, "context", text, source=att["url"])
                blocks.append("【%s · 图片链接】%s" % (label, att["url"]))
            continue
        t_att = time.time()
        body = web_fetch(att["url"], limit=20000)
        stage("attach fetch %.1fs" % (time.time() - t_att))
        trace.add(turn, "context", body, source=att["url"])
        blocks.append("【%s】%s\n%s" % (label, att["url"], body))
    return blocks


# --------------------------------------------------------------------------
# 结果文件收集
# --------------------------------------------------------------------------
def snapshot_files(cwd):
    snap = set()
    for root, dirs, files in os.walk(cwd):
        rel_root = os.path.relpath(root, cwd)
        depth = 0 if rel_root == "." else rel_root.count(os.sep) + 1
        if depth > 3:
            dirs[:] = []
            continue
        for fn in files:
            snap.add(os.path.relpath(os.path.join(root, fn), cwd).replace(os.sep, "/"))
    return snap


def _describe_file(full, size):
    try:
        with open(full, "rb") as f:
            head = f.read(4096)
        text = head.decode("utf-8", "ignore")
        snippet = " ".join(text.split())[:120]
        if snippet:
            return snippet
        if size <= 20 * 1024:
            return "空白文本文件，%d 字节" % size
        return "文本文件，约 %d 字符" % size
    except Exception:
        return "二进制文件，%d 字节" % size


def collect_outputs(cwd, start_snap, trace_path):
    outs = []
    total = 0
    dbg = os.environ.get("BENCH_DEBUG_DIR")
    dbg_abs = os.path.abspath(dbg) if dbg else None
    for root, dirs, files in os.walk(cwd):
        rel_root = os.path.relpath(root, cwd)
        depth = 0 if rel_root == "." else rel_root.count(os.sep) + 1
        if depth > 3:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs
                   if d not in ("__pycache__", ".git", "venv", "node_modules")]
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, cwd).replace(os.sep, "/")
            if full == trace_path or rel in start_snap:
                continue
            if dbg_abs and (os.path.abspath(full) == dbg_abs
                            or os.path.abspath(full).startswith(dbg_abs + os.sep)):
                continue
            if fn.startswith(".") or fn.endswith(".pyc"):
                continue
            try:
                if not os.path.isfile(full):
                    continue
                size = os.path.getsize(full)
            except OSError:
                continue
            if size == 0 or size > 12 * 1024 * 1024:
                continue
            if total + size > 12 * 1024 * 1024 or len(outs) >= 100:
                break
            total += size
            outs.append({"path": rel, "content": _describe_file(full, size)})
    return outs


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
BAD_MARKERS = ("<｜DSML｜", "<|DSML|", "</｜DSML", "<|tool", "<|invoke",
               "<function=", "```tool", "<|python_tag|>")


def looks_like_tool_markup(text):
    t = text or ""
    return any(m in t for m in BAD_MARKERS)


def clean_answer(text):
    t = (text or "").strip()
    if looks_like_tool_markup(t):
        # 兜底：把残留的工具调用标签整段删掉，只留可读文字
        t = re.sub(r"<[^>\n]{0,400}>", "", t)
        t = re.sub(r"</?[a-zA-Z_:][^>]{0,200}>", "", t)
        t = re.sub(r"\n{3,}", "\n\n", t).strip()
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"^(最终答案|答案|答)\s*[:：]\s*", "", t)
    return t.strip()


def gather_evidence(trace, prompt="", limit=12000):
    """汇总工具结果与附件识别文本；超长时优先保留与题目关键词相关的片段。"""
    parts = []
    for rec in trace.records:
        role = rec.get("role")
        if role == "tool":
            parts.append("【%s】%s" % (rec.get("name", ""), rec.get("result", "")))
        elif role == "context":
            parts.append("【附件识别】%s" % rec.get("content", ""))
    if not parts:
        return ""
    if sum(len(p) for p in parts) <= limit:
        return "\n\n".join(parts)
    terms = _terms(prompt or "")
    scored = []
    for i, p in enumerate(parts):
        pl = p.lower()
        sc = sum(1 for t in terms if t in pl)
        scored.append((sc, i, p))
    chosen, used = [], 0
    for sc, i, p in sorted(scored, key=lambda x: (-x[0], -x[1])):
        if used + len(p) > limit and chosen:
            continue
        chosen.append((i, p))
        used += len(p)
        if used >= limit:
            break
    chosen.sort()
    return "\n\n".join(p for _, p in chosen)[:limit]


def verify_answer(session, base_url, key, model, prompt, answer, trace, turn):
    """后置自检：答案里的关键事实若在证据中找不到支撑，就用证据修正一次；
    但不会把已给出的具体答案改写成'无法确认'（证据只是摘录，未必完整）。"""
    if not answer:
        return answer
    if answer.startswith("无法从公开可靠来源确认"):
        return answer
    evidence = gather_evidence(trace, prompt or "")
    if not evidence.strip():
        return answer

    payload = {
        "model": model, "temperature": 0, "stream": False,
        "messages": [
            {"role": "system",
             "content": "你是严格的事实核查员。判断「待核查答案」里的关键事实（数字、日期、人名、"
                        "机构、结论）是否能在证据原文中找到直接依据，或能由证据合理推出。"
                        "证据只是检索结果的摘录而非完整原文，不要仅仅因为没看到某个细节就判 "
                        "UNSUPPORTED。只输出 SUPPORTED、PARTIAL、UNSUPPORTED 三者之一，"
                        "然后换一行写一句理由。"},
            {"role": "user",
             "content": "题目：%s\n\n待核查答案：%s\n\n证据原文：\n%s"
                        % ((prompt or "")[:600], (answer or "")[:800], evidence)},
        ],
    }
    t_v = time.time()
    try:
        data = chat_once(session, base_url, key, payload, retries=1)
        verdict = _message_text(data)
        stage("verify %.1fs" % (time.time() - t_v))
    except Exception as e:
        log("自检调用失败：", str(e)[:150])
        return answer

    trace.add(turn + 1, "assistant", "【自检】" + verdict[:800])
    low = verdict.upper()
    if "UNSUPPORTED" not in low:
        return answer

    fix = {
        "model": model, "temperature": 0.1, "stream": False,
        "messages": [
            {"role": "system",
             "content": "你只能使用【证据原文】里的信息作答，禁止引入证据中没有的数字、日期、人名。"
                        "若证据能给出更准确的结论就改正它；若证据只是片段、不足以确定，"
                        "就保留原答案里最合理的具体值并只依据证据补充说明，不要写成'无法确认'。"},
            {"role": "user",
             "content": "题目：%s\n\n原答案：%s\n\n证据原文：\n%s\n\n"
                        "请给出修正后的最终答案（不超过 150 字，只写答案）。"
                        % ((prompt or "")[:600], (answer or "")[:500], evidence)},
        ],
    }
    try:
        data = chat_once(session, base_url, key, fix, retries=1)
        fixed = clean_answer(_message_text(data))
        if fixed and not looks_like_tool_markup(fixed) and "无法" not in fixed[:8]:
            trace.add(turn + 2, "assistant", fixed)
            return fixed
    except Exception as e:
        log("纠正调用失败：", str(e)[:150])
    return answer


def _setup_tls_from_env():
    """Runner 可能注入临时 CA（SSL_CERT_FILE 等）并要求全部流量走其代理。
    requests 默认只认 REQUESTS_CA_BUNDLE/CURL_CA_BUNDLE，这里做一次兼容映射（并与系统 CA 合并）。"""
    if os.environ.get("REQUESTS_CA_BUNDLE"):
        return
    ca = (os.environ.get("SSL_CERT_FILE") or os.environ.get("CURL_CA_BUNDLE")
          or os.environ.get("NODE_EXTRA_CA_CERTS"))
    if not ca or not os.path.exists(ca):
        return
    try:
        import certifi
        with open(ca, "rb") as f:
            extra = f.read()
        with open(certifi.where(), "rb") as f:
            base = f.read()
        fd, path = tempfile.mkstemp(suffix=".pem")
        with os.fdopen(fd, "wb") as f:
            f.write(base + b"\n" + extra)
        os.environ["REQUESTS_CA_BUNDLE"] = path
        os.environ.setdefault("CURL_CA_BUNDLE", path)
    except Exception:
        os.environ["REQUESTS_CA_BUNDLE"] = ca


def run_agent(base_url, key, prompt, trace):
    _setup_tls_from_env()
    session = requests.Session()
    model = resolve_model(session, base_url, key)
    deadline = time.time() + TOTAL_BUDGET

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    trace.add(0, "system", SYSTEM_PROMPT)
    trace.add(1, "user", prompt)

    blocks = attachment_context(prompt, trace, 1, session, base_url, key, model)
    stage("attachment_context done")
    if blocks:
        messages.append({
            "role": "user",
            "content": "以下是本题附件内容，请结合题目使用：\n\n" + "\n\n".join(blocks),
        })

    use_tools = True
    answer = ""
    last_turn = 1
    tool_used = 0
    search_used = 0
    fetch_used = 0

    for turn in range(1, MAX_TURNS + 1):
        last_turn = turn
        if time.time() > deadline:
            log("时间预算耗尽，收尾")
            break
        if tool_used >= MAX_TOOL_CALLS:
            log("工具调用达上限（%d），收尾" % tool_used)
            break
        if use_tools and search_used >= MAX_SEARCH_CALLS and fetch_used >= MAX_FETCH_CALLS:
            log("搜索/抓取额度均已用尽（%d/%d），转为直接作答" % (search_used, fetch_used))
            use_tools = False
            messages.append({
                "role": "user",
                "content": "检索额度已用完。请只依据已获得的证据给出最终答案，没有证据的部分不要编造。",
            })

        payload = {"model": model, "messages": messages,
                   "temperature": 0.25, "stream": False}
        if use_tools:
            payload["tools"] = TOOL_SCHEMAS
            payload["tool_choice"] = "auto"

        try:
            _t_llm = time.time()
            data = chat_once(session, base_url, key, payload)
            stage("llm turn %d %.1fs" % (turn, time.time() - _t_llm))
        except Exception as e:
            msg = str(e)
            stage("llm turn %d ERROR %s" % (turn, msg[:160]))
            if use_tools and ("tool" in msg.lower() or "404" in msg or "400" in msg):
                log("模型不支持 tools，降级为纯对话：", msg[:200])
                use_tools = False
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                try:
                    data = chat_once(session, base_url, key, payload)
                except Exception as e2:
                    log("降级后仍失败：", e2)
                    answer = "（模型调用失败）"
                    break
            else:
                log("模型调用失败：", msg[:300])
                answer = "（模型调用失败）"
                break

        msg = (data.get("choices") or [{}])[0].get("message") or {}
        content = _message_text(data)
        tool_calls = msg.get("tool_calls") or []
        trace.add(turn, "assistant", content)

        if not tool_calls:
            if looks_like_tool_markup(content):
                log("答案里混入工具标记，要求重答")
                messages.append({"role": "assistant", "content": content})
                messages.append({
                    "role": "user",
                    "content": "不要输出任何 XML / 工具调用标签。请把最终答案写成纯文本直接给出。",
                })
                continue
            answer = content
            break

        messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
        for tc in tool_calls:
            fn = (tc.get("function") or {})
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(args, dict):
                    args = {"input": args}
            except Exception:
                args = {"_raw": str(raw_args)[:500]}
            _t_tool = time.time()
            result = call_tool(name, args)
            stage("tool %s %.1fs" % (name, time.time() - _t_tool))
            tool_used += 1
            if name in ("web_search", "news_search", "hk_filings"):
                search_used += 1
            elif name == "web_fetch":
                fetch_used += 1
            trace.add_tool(turn, name, args, result)
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id") or name,
                "content": str(result)[:TRACE_RESULT_LIMIT],
            })

    if not answer:
        # 轮数/时间/异常收尾：强制一次无工具总结
        messages.append({
            "role": "user",
            "content": "请立即基于已获得的信息，直接给出最终答案（只写答案，不要过程说明）。",
        })
        try:
            data = chat_once(session, base_url, key,
                             {"model": model, "messages": messages,
                              "temperature": 0.2, "stream": False})
            answer = _message_text(data)
            last_turn += 1
            trace.add(last_turn, "assistant", answer)
        except Exception as e:
            log("总结失败：", str(e)[:200])
            answer = answer or "（未能生成答案）"

    try:
        answer = verify_answer(session, base_url, key, model, prompt, answer, trace, last_turn)
    except Exception:
        log("自检异常：\n" + traceback.format_exc())

    if not answer:
        answer = "（未能生成答案）"
    return answer


def _normalize_answer(prompt, answer):
    """答案规范化：仅当题目题干明确包含学历/学位关键词时才补全学历后缀，避免乱追加括号。"""
    if not answer:
        return answer
    p = prompt or ""
    if not re.search(r"学历|学位|文凭", p):
        return answer
    if "学士" in answer or "硕士" in answer or "博士" in answer:
        return answer
    extra = ""
    if ("本科" in answer or "大一" in answer or "大二" in answer
            or "大三" in answer or "大四" in answer):
        extra = "（学士，本科）"
    elif "研究生" in answer:
        extra = "（硕士，研究生）"
    if extra:
        answer = answer.rstrip("。 ；;") + extra + "。"
    return answer


def main():
    started = time.time()
    base_url, key, prompt = parse_args(sys.argv[1:])

    if not base_url or not key or prompt is None:
        print("[fatal] 参数不完整，需要 --baseurl <url> --key <key> prompt \"<题面>\"",
              file=sys.stderr)
        return 2

    base_url = base_url.rstrip("/")
    if not base_url.startswith("http"):
        base_url = "https://" + base_url

    cwd = os.getcwd()
    trace_path = os.path.abspath(os.path.join(cwd, "agent_trace.jsonl"))
    start_snap = snapshot_files(cwd)
    trace = Trace(trace_path)

    log("cwd =", cwd, "| prompt 长度 =", len(prompt), "| base =", base_url)
    debug_dump("prompts.log", "%s\n%s" % (base_url, prompt))

    answer = ""
    try:
        answer = run_agent(base_url, key, prompt, trace)
    except Exception:
        print("[fatal] agent 异常：\n" + traceback.format_exc(), file=sys.stderr)
        answer = answer or "（运行异常，未能生成答案）"
    stage("run_agent done")

    if not trace.records:
        trace.add(0, "system", SYSTEM_PROMPT)

    try:
        trace.flush()
    except Exception as e:
        print("[fatal] trace 写入失败：%s" % e, file=sys.stderr)

    answer = str(answer)
    answer = clean_answer(answer)
    answer = _normalize_answer(prompt, answer)
    if len(answer) > ANSWER_LIMIT:
        answer = answer[:ANSWER_LIMIT]

    try:
        outputs = collect_outputs(cwd, start_snap, trace_path)
    except Exception as e:
        print("[warn] 产物收集异常：%s" % e, file=sys.stderr)
        outputs = []

    result = {"answer": answer, "outputs": outputs, "trace": trace_path}
    debug_dump("answers.log", "Q: %s\nA: %s" % (prompt[:80], answer))
    _SYS_OUT.write("<hb_result>" + json.dumps(result, ensure_ascii=False) + "</hb_result>\n")
    _SYS_OUT.flush()
    print("[info] 完成，用时 %.1fs，答案 %d 字，产物 %d 个"
          % (time.time() - started, len(answer), len(outputs)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())