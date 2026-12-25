# -*- coding: utf-8 -*-
from __future__ import annotations

"""国务院各部委官网政策新闻直采与解析引擎（纯 Python 3.9 标准库）。

参考 arvinlovegood/go-stock 的政策新闻模块思路：
1. 从中国政府网国务院部门网站列表页提取 ~82 个部委官网链接；
2. 对 JS 动态渲染的 4 个部委（金监总局 / 证监会 / 国家能源局 / 国家疾控局）直连其官方 JSON 或内嵌数据；
3. 对 22 个核验过的重点部委使用精确列表页 URL；其余使用官网首页通用「同域名链接 + 相邻/URL 日期」解析 + 栏目页二次发现；
4. 深度清洗 `showTitle('...')` 等 CMS JS 包裹与尾部冗余日期，过滤转载到 gov.cn 等外链；
5. 自动复用 `news_analyzer.INDUSTRY_KNOWLEDGE` 标注相关 A 股行业（最多 2 个）；
6. 持久化到 SQLite `policy_news` 表，支持秒开与历史政策关键词检索。
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import html as html_lib
from html.parser import HTMLParser
import json
import re
import ssl
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from .news_analyzer import INDUSTRY_KNOWLEDGE

GOV_DEPT_LIST_URL = "https://www.gov.cn/home/2023-03/29/content_5748953.htm"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

DEFAULT_KEY_DEPARTMENTS: list[str] = [
    "国家发展和改革委员会",
    "中国人民银行",
    "中国证券监督管理委员会",
    "财政部",
    "国家统计局",
    "国家外汇管理局",
    "商务部",
    "工业和信息化部",
    "住房和城乡建设部",
    "交通运输部",
    "国家数据局",
    "国家能源局",
]

POLICY_PAGE_OVERRIDES: dict[str, str] = {
    "国家发展和改革委员会": "https://www.ndrc.gov.cn/",
    "中国人民银行": "http://www.pbc.gov.cn/goutongjiaoliu/113456/113469/index.html",
    "中国证券监督管理委员会": "http://www.csrc.gov.cn/csrc/c100028/common_xq_list.shtml",
    "财政部": "https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/",
    "国家统计局": "https://www.stats.gov.cn/sj/zxfb/",
    "国家外汇管理局": "https://www.safe.gov.cn/safe/whxw/index.html",
    "海关总署": "http://www.customs.gov.cn/customs/xwfb34/index.html",
    "公安部": "https://www.mps.gov.cn/n2253534/n2253535/index.html",
    "人力资源和社会保障部": "https://www.mohrss.gov.cn/SYrlzyhshbzb/dongtaixinwen/buneiyaowen/",
    "国家卫生健康委员会": "https://www.nhc.gov.cn/wjw/wnsj/list.shtml",
    "国家航天局": "https://www.cnsa.gov.cn/n6758823/n6758838/index.html",
    "国家原子能机构": "https://www.caea.gov.cn/n6760338/n6760342/index.html",
    "国家国际发展合作署": "http://www.cidca.gov.cn/hzdt2.htm",
    "国家国防科技工业局": "http://www.sastind.gov.cn/n10086200/n10086319/index.html",
    "国家矿山安全监察局": "https://www.chinamine-safety.gov.cn/zfxxgk/fdzdgknr/tzgg/",
    "全国人大": "http://www.npc.gov.cn/c2/c10134/",
    "全国政协": "http://www.cppcc.gov.cn/zxxw/yw/",
    "中国气象局": "https://www.cma.gov.cn/2011xwzx/2011xqxxw/2011xqxyw/",
    "中国社会科学院": "http://www.cass.cn/yaowen/",
    "国家疾病预防控制局": "https://www.ndcpa.gov.cn/jbkzzx/c100014/common/list.html",
    "国家数据局": "https://www.nda.gov.cn/sjj/swdt/list/index_pc_1.html",
    "国家能源局": "https://www.nea.gov.cn/policy/zxwj.htm",
}

_SHORT_DEPT_REPLACEMENTS: list[tuple[str, str]] = [
    ("中华人民共和国", ""),
    ("国家发展和改革委员会", "发改委"),
    ("中国证券监督管理委员会", "证监会"),
    ("中国人民银行", "央行"),
    ("国家金融监督管理总局", "金监总局"),
    ("国家外汇管理局", "外汇局"),
    ("国家统计局", "统计局"),
    ("国家卫生健康委员会", "卫健委"),
    ("人力资源和社会保障部", "人社部"),
    ("住房和城乡建设部", "住建部"),
    ("国有资产监督管理委员会", "国资委"),
    ("市场监督管理总局", "市场监管总局"),
    ("国家数据局", "数据局"),
    ("国家能源局", "能源局"),
    ("国家国际发展合作署", "国合署"),
    ("国家国防科技工业局", "国防科工局"),
]

_FALLBACK_DEPTS: list[dict[str, str]] = [
    {"name": name, "url": POLICY_PAGE_OVERRIDES.get(name, "")}
    for name in DEFAULT_KEY_DEPARTMENTS
]

_NAV_WORDS = (
    "更多", "详情", "点击", "登录", "注册", "搜索", "首页", "上一页", "下一页",
    "关于我们", "联系方式", "网站地图", "无障碍", "收藏本站", "主办单位", "承办单位",
    "常见问题", "使用帮助", "相关链接", "友情链接", "网站标识", "政府网站", "智能问答",
)

_FOOTER_KW = ("ICP", "备案", "公网安备", "标识码", "无障碍", "手机版")
_DISCOVER_KW = ("新闻", "要闻", "政策", "公告", "发布", "文件", "动态")
_ATTACH_EXT_RE = re.compile(r"\.(xlsx?|docx?|pdf|zip|rar|wps)($|\?)", re.I)

_JS_WRAP_RE = re.compile(
    r"""^\s*(?:showTitle|document\.write)\s*\(\s*(['"])(.*?)\1\s*\)\s*;?\s*$""",
    re.S | re.I,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FULL_DATE_RE = re.compile(r"(?:^|[^\d])(\d{4})([-/.年])(\d{1,2})([-/.月])(\d{1,2})日?(?:$|[^\d])")
_SHORT_DATE_RE = re.compile(r"(?:^|[^\d])(\d{1,2})[-/](\d{1,2})(?:$|[^\d])")
_URL_DATE_RE = re.compile(r"(20\d{2})[-/]?(\d{2})[-/]?(\d{2})")
_TRAILING_FULL_DATE_RE = re.compile(r"[\s\u00a0\u3000]*20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?[\s\u00a0\u3000]*$")
_TRAILING_SHORT_DATE_RE = re.compile(r"(?<=[\u4e00-\u9fff》”）)】\]\d])[\s\u00a0\u3000]*(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])[\s\u00a0\u3000]*$")
_META_CHARSET_RE = re.compile(rb"""charset\s*=\s*['"]?\s*([a-zA-Z0-9_-]+)""", re.I)
_CONTENT_TYPE_CHARSET_RE = re.compile(r"charset\s*=\s*([a-zA-Z0-9_-]+)", re.I)

_NDCPA_TITLE_RE = re.compile(r'"aT":"((?:[^"\\]|\\.)*)"')
_NDCPA_DATE_RE = re.compile(r'"aPd":"(\d{4}-\d{2}-\d{2})[ ]?[\d:]*"')
_NDCPA_URL_RE = re.compile(r'"aU":"\{\\"common\\":\\"([^"\\]+)')

_TITLE_NORM_DROP = set(
    " \t\n\r《》〈〉“”‘’【】[]（）(),，。、：:！!？?—-－·"
)

_SECTOR_RULES: list[tuple[str, tuple[str, ...], dict[str, str]]] = [
    (
        str(item["sector"]),
        tuple(str(k) for k in item.get("keywords", ())),
        dict(item["etf"]) if isinstance(item.get("etf"), dict) else {},
    )
    for item in INDUSTRY_KNOWLEDGE
    if item.get("sector") and item.get("keywords")
]

_ACTIVE_ECON_DEPTS: tuple[str, ...] = (
    "科学技术部",
    "农业农村部",
    "自然资源部",
    "生态环境部",
    "市场监督管理总局",
    "国家税务总局",
    "应急管理部",
    "国家金融监督管理总局",
)

_FINANCE_KEYS = ("银行", "证券", "金融", "外汇")
_MACRO_KEYS = ("发改", "发展", "改革", "财政", "统计", "商务", "国资", "税务", "海关", "全国人大", "全国政协")
_INDUSTRY_KEYS = (
    "工业", "信息化", "能源", "数据", "科技", "科学", "住房", "建设", "交通",
    "农业", "自然资源", "生态", "环境", "卫生", "疾控", "疾病", "航天", "原子能",
    "国防", "矿山", "应急", "市场监督", "气象", "药品", "医疗", "医保",
)

_CACHE_LOCK = threading.RLock()
_DEPT_CACHE: list[dict[str, str]] = []
_DEPT_CACHE_AT = 0.0
_FETCH_AT: dict[str, float] = {}

GOV_DEPT_CACHE_TTL = 24 * 3600.0
POLICY_STALE_SECONDS = 30 * 60.0
DEPT_FETCH_TTL = 5 * 60.0


def short_dept_name(name: str) -> str:
    """将部委全称缩短为适合前端标签展示的简称。"""
    out = str(name or "").strip()
    for src, dst in _SHORT_DEPT_REPLACEMENTS:
        out = out.replace(src, dst)
    return out or str(name or "").strip()


def normalize_gov_host(host: str) -> str:
    h = str(host or "").strip().lower()
    if ":" in h:
        h = h.split(":", 1)[0]
    if h.startswith("www."):
        h = h[4:]
    return h


def normalize_policy_title(title: str) -> str:
    return "".join(ch for ch in str(title or "") if ch not in _TITLE_NORM_DROP)


def clean_policy_title(raw: str) -> str:
    """清洗部委 CMS 标题：剥离 showTitle('...') 包裹、HTML 标签与尾部混入日期。"""
    s = html_lib.unescape(str(raw or "")).strip()
    if not s:
        return ""
    for _ in range(2):
        m = _JS_WRAP_RE.match(s)
        if not m:
            break
        s = html_lib.unescape(m.group(2)).strip()
    # 兜底处理未闭合或带额外杂质的 showTitle('...')
    if s.lower().startswith("showtitle("):
        inner = re.search(r"""showTitle\(\s*(['"])(.*?)\1""", s, re.I | re.S)
        if inner:
            s = inner.group(2).strip()
    s = _HTML_TAG_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _TRAILING_FULL_DATE_RE.sub("", s).strip()
    # 仅剥离末尾形如「在京举办12-26」的短日期尾巴，保留正文中间年份/日期
    candidate = _TRAILING_SHORT_DATE_RE.sub("", s).strip()
    if len(candidate) >= 8:
        s = candidate
    return s


def is_policy_title(title: str) -> bool:
    t = str(title or "").strip()
    if len(t) < 8 or len(t) > 80:
        return False
    low = t.lower()
    if low.startswith("showtitle(") or low.startswith("function(") or low.startswith("javascript:"):
        return False
    han = sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")
    if han < 4:
        return False
    for kw in _NAV_WORDS:
        if kw in t:
            return False
    return True


def _pad2(num: str) -> str:
    return num if len(num) >= 2 else "0" + num


def find_date_in_text(text: str, now: datetime | None = None) -> str:
    """从文本中提取发布日期（yyyy-MM-dd），跳过超过明天的未来施行日期。"""
    now = now or datetime.now()
    tomorrow = (now + timedelta(days=1)).date()
    for m in _FULL_DATE_RE.finditer(text or ""):
        date_str = f"{m.group(1)}-{_pad2(m.group(3))}-{_pad2(m.group(5))}"
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if dt > tomorrow:
            continue
        return date_str
    for m in _SHORT_DATE_RE.finditer(text or ""):
        date_str = f"{now.year}-{_pad2(m.group(1))}-{_pad2(m.group(2))}"
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if dt > tomorrow:
            try:
                dt = datetime.strptime(f"{now.year - 1}-{_pad2(m.group(1))}-{_pad2(m.group(2))}", "%Y-%m-%d").date()
                date_str = dt.strftime("%Y-%m-%d")
            except ValueError:
                continue
        return date_str
    return ""


def find_date_in_url(path: str, now: datetime | None = None) -> str:
    """从 URL 路径提取发布日期，仅接受近两年内且不超过明天的日期。"""
    now = now or datetime.now()
    tomorrow = (now + timedelta(days=1)).date()
    oldest = (now - timedelta(days=730)).date()
    for m in _URL_DATE_RE.finditer(path or ""):
        date_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if oldest < dt <= tomorrow:
            return date_str
    return ""


def dept_category(dept_name: str) -> str:
    """将部委划分为 finance / macro / industry / other，用于前端柔和色系标签区分。"""
    name = str(dept_name or "")
    if any(k in name for k in _FINANCE_KEYS):
        return "finance"
    if any(k in name for k in _MACRO_KEYS):
        return "macro"
    if any(k in name for k in _INDUSTRY_KEYS):
        return "industry"
    return "other"


_NON_MARKET_NOISE_KW = ("行政处罚决定书", "送达公告", "处分决定", "遗失声明", "干部任免", "招考公告", "招聘公告", "笔试", "面试")


def tag_policy_impacts(title: str, max_tags: int = 2) -> tuple[list[str], list[dict[str, str]]]:
    """匹配政策标题涉及的 A 股板块及对应代表 ETF（最多 2 个）；跳过纯行政处罚/人事招考噪音。"""
    t = str(title or "")
    if not t or any(k in t for k in _NON_MARKET_NOISE_KW):
        return [], []
    low = t.lower()
    sectors: list[str] = []
    etfs: list[dict[str, str]] = []
    seen_etf: set[str] = set()
    for sector, kws, etf in _SECTOR_RULES:
        matched = False
        for kw in kws:
            if not kw:
                continue
            if kw.isascii():
                if len(kw) <= 2:
                    if re.search(rf"(?<![a-z0-9]){re.escape(kw.lower())}(?![a-z0-9])", low):
                        matched = True
                        break
                elif kw.lower() in low:
                    matched = True
                    break
            elif kw in t:
                matched = True
                break
        if matched:
            sectors.append(sector)
            code = str(etf.get("code") or "").strip()
            name = str(etf.get("name") or "").strip()
            if code and name and code not in seen_etf:
                seen_etf.add(code)
                etfs.append({"code": code, "name": name, "sector": sector})
        if len(sectors) >= max_tags:
            break
    return sectors, etfs


def tag_policy_sectors(title: str, max_tags: int = 2) -> list[str]:
    """根据政策标题匹配 A 股行业标签（最多返回 2 个，纯政务会议不强行打标）。"""
    sectors, _ = tag_policy_impacts(title, max_tags=max_tags)
    return sectors


def _decode_bytes(raw: bytes, content_type: str = "") -> str:
    candidates: list[str] = []
    m_ct = _CONTENT_TYPE_CHARSET_RE.search(content_type or "")
    if m_ct:
        candidates.append(m_ct.group(1).lower())
    m_meta = _META_CHARSET_RE.search(raw[:4096])
    if m_meta:
        candidates.append(m_meta.group(1).decode("ascii", "ignore").lower())
    candidates.extend(["utf-8", "gb18030", "gbk"])
    seen: set[str] = set()
    for enc in candidates:
        norm = "gb18030" if enc in ("gb2312", "gbk", "gb18030") else enc
        if not norm or norm in seen:
            continue
        seen.add(norm)
        try:
            return raw.decode(norm)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _tls12_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if hasattr(ssl, "TLSVersion"):
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _http_get_text(
    url: str,
    *,
    referer: str | None = None,
    timeout: float = 6.5,
    accept: str = "text/html,application/xhtml+xml,application/json,*/*;q=0.8",
) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ct = resp.headers.get("Content-Type", "")
            return _decode_bytes(raw, ct)
    except (urllib.error.URLError, ssl.SSLError) as exc:
        reason = getattr(exc, "reason", exc)
        is_ssl = isinstance(exc, ssl.SSLError) or isinstance(reason, ssl.SSLError) or "SSL" in str(reason).upper() or "TLS" in str(reason).upper()
        if not is_ssl:
            raise
        with urllib.request.urlopen(req, timeout=timeout, context=_tls12_context()) as resp:
            raw = resp.read()
            ct = resp.headers.get("Content-Type", "")
            return _decode_bytes(raw, ct)


def _http_get_json(url: str, *, referer: str | None = None, timeout: float = 6.5) -> Any:
    text = _http_get_text(url, referer=referer, timeout=timeout, accept="application/json,text/plain,*/*;q=0.8")
    return json.loads(text)


# ---- 轻量 DOM 树解析器（纯标准库 html.parser） ----

class _Node:
    __slots__ = ("tag", "attrs", "parent", "children", "text_parts")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Node | None"):
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[_Node] = []
        self.text_parts: list[str] = []

    def full_text(self, limit: int = 360) -> str:
        buf: list[str] = []
        length = 0
        stack: list[_Node] = [self]
        while stack and length <= limit:
            node = stack.pop()
            if node.text_parts:
                chunk = "".join(node.text_parts)
                buf.append(chunk)
                length += len(chunk)
            if node.children:
                stack.extend(reversed(node.children))
        return "".join(buf)


class _SimpleDOMBuilder(HTMLParser):
    _VOID_TAGS = frozenset(
        {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    )
    _SKIP_TEXT_TAGS = frozenset({"style", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {}, None)
        self._stack: list[_Node] = [self.root]
        self.anchors: list[_Node] = []
        self._skip_depth = 0
        self._script_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        node = _Node(t, attr_map, self._stack[-1])
        self._stack[-1].children.append(node)
        if t == "a":
            self.anchors.append(node)
        if t in self._SKIP_TEXT_TAGS:
            self._skip_depth += 1
        elif t == "script":
            self._script_depth += 1
        if t not in self._VOID_TAGS:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TEXT_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "script" and self._script_depth > 0:
            self._script_depth -= 1
        if t in self._VOID_TAGS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        # 跳过普通 <script> 内容；但如果处于 <a> 内且含 showTitle('...')，保留以便清洗提取标题
        if self._script_depth > 0:
            if "showtitle(" not in data.lower():
                return
            in_anchor = any(n.tag == "a" for n in self._stack)
            if not in_anchor:
                return
        self._stack[-1].text_parts.append(data)


def _parse_anchors(html_text: str) -> list[_Node]:
    parser = _SimpleDOMBuilder()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    return parser.anchors


def dedupe_and_sort_policy_news(items: list[dict[str, Any]], limit: int = 100) -> list[dict[str, Any]]:
    seen_url: set[str] = set()
    seen_title: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        url = str(item.get("url") or "").strip()
        title = clean_policy_title(str(item.get("title") or ""))
        if not url or not title:
            continue
        norm_title = normalize_policy_title(title)
        if url in seen_url or (norm_title and norm_title in seen_title):
            continue
        seen_url.add(url)
        if norm_title:
            seen_title.add(norm_title)
        source = str(item.get("source") or "").strip()
        sectors, etfs = tag_policy_impacts(title)
        out.append(
            {
                "title": title,
                "url": url,
                "date": str(item.get("date") or "").strip(),
                "source": source,
                "source_short": short_dept_name(source),
                "category": dept_category(source),
                "sectors": item.get("sectors") if isinstance(item.get("sectors"), list) else sectors,
                "etfs": item.get("etfs") if isinstance(item.get("etfs"), list) else etfs,
            }
        )
    out.sort(key=lambda x: x.get("date") or "", reverse=True)
    if limit > 0:
        return out[:limit]
    return out


def extract_policy_list_items(html_text: str, base_url: str, *, source: str = "", now: datetime | None = None) -> list[dict[str, Any]]:
    """从部委列表页/首页 HTML 中提取同域名「标题 + 链接 + 日期」条目。"""
    base = urllib.parse.urlparse(base_url)
    base_host = normalize_gov_host(base.netloc)
    if not base_host:
        return []
    anchors = _parse_anchors(html_text)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for a in anchors:
        href = a.attrs.get("href", "").strip()
        if not href or href.lower().startswith(("javascript:", "#", "mailto:")):
            continue
        raw_text = clean_policy_title(a.full_text(limit=240))
        attr_title = clean_policy_title(a.attrs.get("title", ""))
        title = raw_text
        if attr_title:
            if not raw_text or len(raw_text) > 80 or len(attr_title) > len(raw_text):
                title = attr_title
        if not is_policy_title(title):
            continue
        abs_url = urllib.parse.urljoin(base_url, href)
        parsed = urllib.parse.urlparse(abs_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue
        if normalize_gov_host(parsed.netloc) != base_host:
            continue
        if _ATTACH_EXT_RE.search(parsed.path):
            continue
        if abs_url in seen:
            continue

        date_str = ""
        parent = a.parent
        for _ in range(3):
            if parent is None or parent.tag in ("body", "html", "root"):
                break
            txt = parent.full_text(limit=340).strip()
            if len(txt) > 300:
                break
            found = find_date_in_text(txt, now=now)
            if found:
                date_str = found
                break
            parent = parent.parent
        if not date_str:
            date_str = find_date_in_url(parsed.path, now=now)
        if not date_str:
            continue

        seen.add(abs_url)
        items.append(
            {
                "title": title,
                "url": abs_url,
                "date": date_str,
                "source": source,
            }
        )
    return items


def discover_gov_list_pages(html_text: str, base_url: str, *, limit: int = 5) -> list[str]:
    base = urllib.parse.urlparse(base_url)
    base_host = normalize_gov_host(base.netloc)
    if not base_host:
        return []
    anchors = _parse_anchors(html_text)
    urls: list[str] = []
    seen: set[str] = set()
    for a in anchors:
        name = re.sub(r"\s+", "", a.full_text(limit=40))
        if not name or len(name) > 12:
            continue
        if not any(kw in name for kw in _DISCOVER_KW):
            continue
        href = a.attrs.get("href", "").strip()
        if not href or href.lower().startswith(("javascript:", "#", "mailto:")):
            continue
        abs_url = urllib.parse.urljoin(base_url, href)
        parsed = urllib.parse.urlparse(abs_url)
        if parsed.scheme not in ("http", "https") or normalize_gov_host(parsed.netloc) != base_host:
            continue
        if abs_url in seen or abs_url == base_url:
            continue
        seen.add(abs_url)
        urls.append(abs_url)
        if len(urls) >= limit:
            break
    return urls


def extract_gov_departments(html_text: str) -> list[dict[str, str]]:
    """解析中国政府网国务院部门列表页 HTML，返回去重后的部委清单。"""
    anchors = _parse_anchors(html_text)
    depts: list[dict[str, str]] = []
    seen_hosts: set[str] = set()
    for a in anchors:
        name = re.sub(r"\s+", "", a.full_text(limit=60))
        href = a.attrs.get("href", "").strip()
        if not name or not href or href.lower().startswith("javascript:"):
            continue
        if len(name) < 3 or len(name) > 20:
            continue
        if any(kw in name for kw in _FOOTER_KW):
            continue
        parsed = urllib.parse.urlparse(href)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue
        host_low = parsed.netloc.lower()
        if "www.gov.cn" in host_low or "beian." in host_low:
            continue
        if host_low in seen_hosts:
            continue
        seen_hosts.add(host_low)
        depts.append({"name": name, "url": href})
    return depts


# ---- 4 个专用官方接口抓取器（JS 动态渲染站） ----

def fetch_nfra_policy_news(limit: int = 20, *, timeout: float = 6.5) -> list[dict[str, Any]]:
    api_url = "https://www.nfra.gov.cn/cbircweb/DocInfo/SelectItemAndDocByItemPId?itemId=914&pageSize=20"
    try:
        data = _http_get_json(
            api_url,
            referer="https://www.nfra.gov.cn/cn/view/pages/xinwenzixun/xinwenzixun.html",
            timeout=timeout,
        )
    except Exception:
        return []
    if not isinstance(data, dict) or data.get("rptCode") != 200:
        return []
    items: list[dict[str, Any]] = []
    for sub in data.get("data") or []:
        item_id = sub.get("itemId")
        for doc in sub.get("docInfoVOList") or []:
            title = clean_policy_title(str(doc.get("docTitle") or ""))
            if not title:
                continue
            if str(doc.get("isTitleLink") or "") == "1" and str(doc.get("titleLink") or "").strip():
                continue
            doc_id = doc.get("docId")
            if not doc_id or not item_id:
                continue
            pub_raw = str(doc.get("publishDate") or "").strip()
            date_str = pub_raw[:10] if len(pub_raw) >= 10 and pub_raw[4:5] == "-" else ""
            items.append(
                {
                    "title": title,
                    "url": f"https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId={doc_id}&itemId={item_id}",
                    "date": date_str,
                    "source": "国家金融监督管理总局",
                }
            )
    return dedupe_and_sort_policy_news(items, limit)


def fetch_csrc_policy_news(limit: int = 20, *, timeout: float = 6.5) -> list[dict[str, Any]]:
    if limit <= 0:
        limit = 20
    channels = (
        ("a1a078ee0bc54721ab6b148884c784a8", "https://www.csrc.gov.cn/csrc/c100028/common_xq_list.shtml"),
        ("8d1c236a98924e38a854bbb9f215efb9", "https://www.csrc.gov.cn/csrc/c101955/zfxxgk_zdgk.shtml"),
    )
    items: list[dict[str, Any]] = []
    for ch_id, ref in channels:
        api_url = (
            f"https://www.csrc.gov.cn/searchList/{ch_id}"
            f"?_isAgg=true&_isJson=true&_pageSize={limit}&_template=index&_rangeTimeGte=&_channelName=&page=1"
        )
        try:
            data = _http_get_json(api_url, referer=ref, timeout=timeout)
        except Exception:
            continue
        results = (((data or {}).get("data") or {}).get("results") or []) if isinstance(data, dict) else []
        for row in results:
            title = clean_policy_title(str(row.get("title") or ""))
            link = str(row.get("url") or "").strip()
            if not title or not link:
                continue
            if link.startswith("//"):
                link = "https:" + link
            if _ATTACH_EXT_RE.search(link):
                continue
            pub_ms = row.get("publishedTime") or 0
            date_str = ""
            try:
                if float(pub_ms) > 0:
                    date_str = datetime.fromtimestamp(float(pub_ms) / 1000.0).strftime("%Y-%m-%d")
            except Exception:
                date_str = ""
            items.append(
                {
                    "title": title,
                    "url": link,
                    "date": date_str,
                    "source": "中国证券监督管理委员会",
                }
            )
    return dedupe_and_sort_policy_news(items, limit)


def fetch_ndcpa_policy_news(limit: int = 20, *, timeout: float = 6.5) -> list[dict[str, Any]]:
    try:
        html_text = _http_get_text("https://www.ndcpa.gov.cn/jbkzzx/c100014/common/list.html", timeout=timeout)
    except Exception:
        return []
    return parse_ndcpa_embedded(html_text, limit=limit)


def parse_ndcpa_embedded(html_text: str, *, limit: int = 20) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    matches = list(_NDCPA_TITLE_RE.finditer(html_text or ""))
    for idx, m in enumerate(matches):
        raw_title = m.group(1).replace(r"\"", '"')
        title = clean_policy_title(raw_title)
        if not is_policy_title(title):
            continue
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(html_text)
        block = html_text[m.start():end]
        m_date = _NDCPA_DATE_RE.search(block)
        m_url = _NDCPA_URL_RE.search(block)
        if not m_date or not m_url:
            continue
        items.append(
            {
                "title": title,
                "url": "https://www.ndcpa.gov.cn" + m_url.group(1),
                "date": m_date.group(1),
                "source": "国家疾病预防控制局",
            }
        )
    return dedupe_and_sort_policy_news(items, limit)


def fetch_nea_policy_news(limit: int = 20, *, timeout: float = 6.5) -> list[dict[str, Any]]:
    if limit <= 0:
        limit = 20
    channels = (
        ("https://www.nea.gov.cn/policy/ds_40d365c13659452aa06cdb7268d6192e.json", "https://www.nea.gov.cn/policy/zxwj.htm"),
        ("https://www.nea.gov.cn/xwzx/ds_8839d76f7cb542ca8cbaab7122cc9b83.json", "https://www.nea.gov.cn/xwzx/nyyw.htm"),
    )
    items: list[dict[str, Any]] = []
    for json_url, ref in channels:
        try:
            data = _http_get_json(json_url, referer=ref, timeout=timeout)
        except Exception:
            continue
        items.extend(parse_nea_datasource(data, json_url))
    return dedupe_and_sort_policy_news(items, limit)


def parse_nea_datasource(data: Any, base_json_url: str) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    out: list[dict[str, Any]] = []
    for doc in data.get("datasource") or []:
        title = clean_policy_title(str(doc.get("title") or ""))
        if not title:
            title = clean_policy_title(str(doc.get("showTitle") or ""))
        if not is_policy_title(title):
            continue
        link = str(doc.get("publishUrl") or "").strip()
        if not link:
            continue
        if not link.startswith("http"):
            link = urllib.parse.urljoin(base_json_url, link)
        if "nea.gov.cn" not in link.lower():
            continue
        pub_time = str(doc.get("publishTime") or "").strip()
        date_str = pub_time[:10] if len(pub_time) >= 10 else ""
        out.append(
            {
                "title": title,
                "url": link,
                "date": date_str,
                "source": "国家能源局",
            }
        )
    return out


API_FETCHERS: dict[str, Callable[[int], list[dict[str, Any]]]] = {
    "国家金融监督管理总局": fetch_nfra_policy_news,
    "中国证券监督管理委员会": fetch_csrc_policy_news,
    "国家疾病预防控制局": fetch_ndcpa_policy_news,
    "国家能源局": fetch_nea_policy_news,
}


# ---- 部门列表与抓取调度 ----

def fetch_gov_departments(db: Any = None, *, force: bool = False) -> list[dict[str, str]]:
    """获取国务院各部委官网列表（内存缓存 24h + SQLite 持久兜底）。"""
    global _DEPT_CACHE, _DEPT_CACHE_AT
    now_ts = time.time()
    with _CACHE_LOCK:
        if not force and _DEPT_CACHE and (now_ts - _DEPT_CACHE_AT) < GOV_DEPT_CACHE_TTL:
            return list(_DEPT_CACHE)
    if not force and db is not None:
        try:
            saved = db.read_state("policy_gov_depts_cache")
            if isinstance(saved, dict) and saved.get("items") and (now_ts - float(saved.get("at") or 0)) < GOV_DEPT_CACHE_TTL:
                with _CACHE_LOCK:
                    _DEPT_CACHE = list(saved["items"])
                    _DEPT_CACHE_AT = float(saved.get("at") or now_ts)
                return list(_DEPT_CACHE)
        except Exception:
            pass
    try:
        html_text = _http_get_text(GOV_DEPT_LIST_URL, timeout=8.0)
        depts = extract_gov_departments(html_text)
        if depts:
            with _CACHE_LOCK:
                _DEPT_CACHE = depts
                _DEPT_CACHE_AT = now_ts
            if db is not None:
                try:
                    db.save_state("policy_gov_depts_cache", {"at": now_ts, "items": depts})
                except Exception:
                    pass
            return list(depts)
    except Exception:
        pass

    with _CACHE_LOCK:
        if _DEPT_CACHE:
            return list(_DEPT_CACHE)
    if db is not None:
        try:
            saved = db.read_state("policy_gov_depts_cache")
            if isinstance(saved, dict) and saved.get("items"):
                return list(saved["items"])
        except Exception:
            pass
    return list(_FALLBACK_DEPTS)


def clear_policy_cache(scope: str = "") -> None:
    with _CACHE_LOCK:
        if scope:
            _FETCH_AT.pop(scope, None)
        else:
            _FETCH_AT.clear()


def crawl_department(
    department: str,
    *,
    depts: list[dict[str, str]] | None = None,
    limit: int = 30,
    max_discover: int = 2,
    timeout: float = 6.5,
) -> list[dict[str, Any]]:
    """抓取单个部委的最新政策新闻：专用 API -> 覆盖页/首页解析 -> 栏目页二次发现。"""
    dept = str(department or "").strip()
    if not dept:
        return []
    fetcher = API_FETCHERS.get(dept)
    if fetcher is not None:
        try:
            api_items = fetcher(limit)
            if api_items:
                return api_items
        except Exception:
            pass

    home_url = ""
    if depts:
        for d in depts:
            if d.get("name") == dept:
                home_url = str(d.get("url") or "")
                break
    target_url = POLICY_PAGE_OVERRIDES.get(dept) or home_url
    if not target_url:
        return []

    try:
        html_text = _http_get_text(target_url, timeout=timeout)
    except Exception:
        return []
    items = extract_policy_list_items(html_text, target_url, source=dept)

    if max_discover > 0 and len(items) < 5:
        sub_urls = discover_gov_list_pages(html_text, target_url, limit=max_discover)
        for sub_url in sub_urls:
            try:
                sub_html = _http_get_text(sub_url, referer=target_url, timeout=timeout)
            except Exception:
                continue
            items.extend(extract_policy_list_items(sub_html, sub_url, source=dept))
            if len(items) >= limit:
                break
    return dedupe_and_sort_policy_news(items, limit)


def crawl_key_and_active_departments(
    db: Any,
    *,
    limit: int = 100,
    depts: list[dict[str, str]] | None = None,
    budget_seconds: float = 12.0,
) -> list[dict[str, Any]]:
    """并发抓取用户重点部门 + 其余高价值部委，受全局时间预算保护防止个别站点拖慢响应。"""
    all_depts = depts if depts is not None else fetch_gov_departments(db)
    key_list = db.get_policy_key_depts(DEFAULT_KEY_DEPARTMENTS) if db is not None else list(DEFAULT_KEY_DEPARTMENTS)
    priority: list[str] = []
    seen: set[str] = set()
    for name in list(key_list) + list(API_FETCHERS.keys()) + list(_ACTIVE_ECON_DEPTS):
        if name and name not in seen:
            seen.add(name)
            priority.append(name)
    targets = priority
    if not targets:
        return []

    collected: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(4.0, budget_seconds)
    pool = ThreadPoolExecutor(max_workers=10)
    try:
        future_map = {
            pool.submit(
                crawl_department,
                name,
                depts=all_depts,
                limit=(12 if name in key_list else 6),
                max_discover=1,
                timeout=5.5,
            ): name
            for name in targets
        }
        remaining = max(0.5, deadline - time.monotonic())
        try:
            for fut in as_completed(future_map, timeout=remaining):
                try:
                    rows = fut.result(timeout=0.1)
                    if rows:
                        collected.extend(rows)
                except Exception:
                    continue
        except TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return dedupe_and_sort_policy_news(collected, max(limit, 120))


def _enrich_item(row: dict[str, Any]) -> dict[str, Any]:
    title = clean_policy_title(str(row.get("title") or ""))
    source = str(row.get("source") or "").strip()
    sectors, etfs = tag_policy_impacts(title)
    return {
        "title": title,
        "url": str(row.get("url") or "").strip(),
        "date": str(row.get("pub_date") or row.get("date") or "").strip(),
        "source": source,
        "source_short": short_dept_name(source),
        "category": dept_category(source),
        "sectors": sectors,
        "etfs": etfs,
    }


def _build_sector_summary(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, dict[str, Any]] = {}
    for it in items:
        etf_by_sec = {str(e.get("sector") or ""): e for e in (it.get("etfs") or []) if isinstance(e, dict)}
        for sec in it.get("sectors") or []:
            entry = counts.get(sec)
            if entry is None:
                entry = {"sector": sec, "count": 0, "etf": etf_by_sec.get(sec) or {}}
                counts[sec] = entry
            entry["count"] += 1
    out = list(counts.values())
    out.sort(key=lambda x: (-x["count"], x["sector"]))
    return out[:12]


def _find_dept_url(dept: str, depts: list[dict[str, str]]) -> str:
    if not dept:
        return ""
    for d in depts:
        if d.get("name") == dept:
            return POLICY_PAGE_OVERRIDES.get(dept) or str(d.get("url") or "")
    return POLICY_PAGE_OVERRIDES.get(dept, "")


def get_policy_news_view(
    db: Any,
    *,
    dept: str = "",
    keyword: str = "",
    scope: str = "all",
    sector: str = "",
    limit: int = 100,
    refresh: bool = False,
) -> dict[str, Any]:
    """政策新闻统一查询接口：支持全部/重点部委/仅看A股相关/板块筛选 + 历史关键词搜索。"""
    t0 = time.monotonic()
    clean_dept = str(dept or "").strip()
    if clean_dept == "全部部门":
        clean_dept = ""
    clean_kw = str(keyword or "").strip()
    clean_scope = str(scope or "all").strip().lower()
    if clean_scope not in ("all", "key", "market"):
        clean_scope = "all"
    clean_sector = str(sector or "").strip()
    safe_limit = max(1, min(int(limit or 100), 200))
    cache_key = clean_dept or "__all__"

    depts = fetch_gov_departments(db)
    key_depts = db.get_policy_key_depts(DEFAULT_KEY_DEPARTMENTS) if db is not None else list(DEFAULT_KEY_DEPARTMENTS)
    dept_url = _find_dept_url(clean_dept, depts)

    # 统计全部入库与重点部委基线，用于前端分段胶囊徽章
    _, total_stored = db.query_policy_news(limit=1)
    key_pool_rows, key_count = db.query_policy_news(departments=key_depts, limit=200)
    key_pool_enriched = [_enrich_item(r) for r in key_pool_rows]

    def _compute_response(rows: list[dict[str, Any]], total_raw: int, mode: str, fetched_new: int, stale: bool) -> dict[str, Any]:
        enriched_all = [_enrich_item(r) for r in rows]
        market_all = [it for it in enriched_all if it.get("sectors")]
        sector_counts = _build_sector_summary(enriched_all)

        filtered = enriched_all
        if clean_scope == "market":
            filtered = market_all
        if clean_sector:
            filtered = [it for it in filtered if clean_sector in (it.get("sectors") or [])]

        display_items = filtered[:safe_limit]
        display_total = len(filtered) if (clean_scope == "market" or clean_sector) else total_raw
        return {
            "ok": True,
            "items": display_items,
            "total": display_total,
            "mode": mode,
            "scope": clean_scope,
            "sector": clean_sector,
            "dept": clean_dept or "全部部门",
            "dept_short": short_dept_name(clean_dept) if clean_dept else "全部部门",
            "dept_url": dept_url,
            "q": clean_kw,
            "fetched_new": fetched_new,
            "stale": stale,
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "summary": {
                "total_stored": total_stored,
                "key_count": key_count,
                "market_count": global_market_count,
                "key_market_count": sum(1 for it in key_pool_enriched if it.get("sectors")),
                "sector_counts": sector_counts,
            },
        }

    scope_depts = key_depts if (not clean_dept and clean_scope == "key") else None
    query_cap = 200

    # 用完整 200 条基线池计算「仅看A股相关」总数，确保切换 tab 时徽章数字稳定不跳变
    all_pool_rows, _ = db.query_policy_news(limit=200)
    global_market_count = sum(1 for r in all_pool_rows if _enrich_item(r).get("sectors"))

    if clean_kw:
        rows, total = db.query_policy_news(
            department=clean_dept,
            departments=scope_depts,
            keyword=clean_kw,
            limit=200,
        )
        return _compute_response(rows, total, "search", 0, False)

    existing_rows, existing_total = db.query_policy_news(
        department=clean_dept,
        departments=scope_depts,
        keyword="",
        limit=query_cap,
    )
    fetched_new = 0
    mode = "cache"
    should_fetch = bool(refresh or existing_total == 0)

    if should_fetch:
        mode = "live"
        if clean_dept:
            live_items = crawl_department(clean_dept, depts=depts, limit=30, max_discover=2)
        else:
            live_items = crawl_key_and_active_departments(db, limit=safe_limit, depts=depts)
        if live_items:
            fetched_new = int(db.upsert_policy_news(live_items) or 0)
        with _CACHE_LOCK:
            _FETCH_AT[cache_key] = time.time()
        _, total_stored = db.query_policy_news(limit=1)
        all_pool_rows, _ = db.query_policy_news(limit=200)
        global_market_count = sum(1 for r in all_pool_rows if _enrich_item(r).get("sectors"))
        key_pool_rows, key_count = db.query_policy_news(departments=key_depts, limit=200)
        key_pool_enriched = [_enrich_item(r) for r in key_pool_rows]
        existing_rows, existing_total = db.query_policy_news(
            department=clean_dept,
            departments=scope_depts,
            keyword="",
            limit=query_cap,
        )

    with _CACHE_LOCK:
        last_at = _FETCH_AT.get(cache_key, 0.0)
    stale = (time.time() - last_at) > POLICY_STALE_SECONDS if last_at > 0 else (existing_total > 0)
    return _compute_response(existing_rows, existing_total, mode, fetched_new, stale)
