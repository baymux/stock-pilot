# -*- coding: utf-8 -*-
from __future__ import annotations

"""X (Twitter) / 大V实盘鉴谎与跟单体检引擎（Stock Pilot v0.8）。

功能：
  1. 多模式安全读取 X 推文（仅本机使用，不存密码，绝不绕过验证码/反爬）：
     - 优先级 1：X 官方 API v2 Bearer Token
     - 优先级 2：用户本人浏览器登录态（auth_token + ct0）
     - 优先级 3：自定义 RSSHub / Nitter 镜像（XML RSS）
     - 万能免登录：随时粘贴任意平台（X / 雪球 / 淘股吧 / 微信群）推文立即鉴谎
  2. 第一关：6 维大V真伪鉴谎（引流红线 / K线时间戳马后炮 / 自称买价区间核验 / 止损纪律透明度 / 标的流动性 / 历史台账胜率）
  3. 第二关：提取 A股/ETF 代码并批量执行本机三关红绿灯体检 + 硬排雷 + 真实剩余现金 & 大盘仓位上限校验
  4. 大V历史喊单打假台账 & 实时胜率排行榜
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.utils import parsedate_to_datetime
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from .config import (
    CORE_ETF_POOL,
    DEFAULT_WATCHLIST,
    LOW_PRICE_BLUECHIP_POOL,
    calc_fee,
    calc_min_lot_cost,
    is_etf_code,
    normalize_code,
)
from .datasources import HARD_RISK_TERMS, fetch_enriched_stock_intel
from .db import Database, today_str
from .market import fetch_batch_quotes, fetch_klines
from .recommender import _detect_market_regime

# X Web 公开静态 Bearer（仅用于配合用户本人已登录 Cookie 访问）
_X_WEB_PUBLIC_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
    "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)

_VALID_CODE_PREFIXES = (
    "000", "001", "002", "003", "300", "301",
    "600", "601", "603", "605", "688",
    "510", "511", "512", "513", "515", "516", "518",
    "560", "561", "562", "563", "588",
    "159", "160", "161", "162", "164",
)

SCAM_REDLINE_TERMS = (
    "进群", "加v", "加微", "加微信", "vx:", "wechat", "telegram", "电报群", "tg群",
    "带单", "分成", "收费群", "会员群", "私信领", "内部消息", "明天必涨停", "必板",
    "翻倍牛股", "保本", "稳赚不赔", "知识星球限时", "跟单分成", "付费进",
)

HINDSIGHT_TERMS = (
    "早说过", "早就说过", "昨天已买", "前天潜伏", "早已潜伏", "又涨停", "吃大肉",
    "完美起飞", "早就提醒", "如期大涨", "翻倍了", "躺赢", "精准逃顶", "完美抄底",
)

DISCIPLINE_TERMS = (
    "止损", "仓位", "轻仓", "风控", "亏了", "认错", "回撤", "纪律", "逻辑",
    "分批", "止盈", "保本", "控制风险", "试错", "观察",
)

HYPE_TERMS = (
    "满仓干", "梭哈", "闭眼买", "起飞", "暴涨", "无脑冲", "all in", "allin", "稳赚", "直接冲",
)

BEAR_STANCE_TERMS = ("卖出", "清仓", "止损", "减仓", "跑路", "看空", "落袋", "离场", "逃顶", "兑现")
BULL_STANCE_TERMS = ("买入", "建仓", "加仓", "抄底", "干了", "上车", "看多", "持有", "重仓", "布局", "低吸", "关注", "潜伏")

_LIQUID_BLUECHIP_CODES = {x["code"] for x in CORE_ETF_POOL} | {x["code"] for x in LOW_PRICE_BLUECHIP_POOL} | {x["code"] for x in DEFAULT_WATCHLIST}


def _clean_handle(handle: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.\u4e00-\u9fa5-]", "", str(handle or "").strip().lstrip("@"))[:40]


def _parse_any_date(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return today_str()
    m = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    try:
        dt = parsedate_to_datetime(s)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    try:
        dt = datetime.strptime(s[:20], "%a %b %d %H:%M:%S")
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return today_str()


def _http_get_text(url: str, headers: dict[str, str] | None = None, timeout: int = 12) -> tuple[int, str]:
    h = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
    }
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return int(exc.code), body


def _strip_html(raw: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", str(raw or ""), flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'")
    return re.sub(r"\s+", " ", s).strip()


def parse_rss_posts_xml(xml_text: str, handle: str, limit: int = 12) -> list[dict[str, Any]]:
    """使用标准库解析 RSSHub / Nitter 返回的 XML RSS 推文列表。"""
    posts: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    for idx, item in enumerate(root.findall(".//item")):
        if len(posts) >= limit:
            break
        title = _strip_html(item.findtext("title") or "")
        desc = _strip_html(item.findtext("description") or "")
        if title and desc and title not in desc:
            text = f"{title}：{desc}"
        else:
            text = desc if len(desc) >= len(title) else title
        if not text:
            continue
        link = str(item.findtext("link") or "").strip()
        guid = str(item.findtext("guid") or link or f"rss_{handle}_{idx}").strip()
        pub = _parse_any_date(item.findtext("pubDate") or "")
        posts.append(
            {
                "post_id": re.sub(r"[^a-zA-Z0-9_-]", "", guid)[-32:],
                "post_time": pub,
                "post_url": link,
                "text": text[:600],
            }
        )
    return posts


def _x_web_headers(auth_token: str, ct0: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_X_WEB_PUBLIC_BEARER}",
        "Cookie": f"auth_token={auth_token}; ct0={ct0}",
        "x-csrf-token": ct0,
        "x-twitter-auth-type": "OAuth2Session",
        "x-twitter-active-user": "yes",
        "Referer": "https://x.com/",
        "Origin": "https://x.com",
    }


def test_x_connection(db: Database) -> dict[str, Any]:
    """验证当前配置的 X 访问方式是否可用。"""
    cfg = db.get_datasource_config()
    bearer = str(cfg.get("x_bearer_token") or "").strip()
    auth_token = str(cfg.get("x_auth_token") or "").strip()
    ct0 = str(cfg.get("x_ct0") or "").strip()
    rss_tpl = str(cfg.get("x_rss_base_url") or "").strip()

    if bearer:
        st, body = _http_get_text(
            "https://api.x.com/2/users/by/username/X",
            headers={"Authorization": f"Bearer {bearer}"},
            timeout=10,
        )
        if st == 200:
            return {"ok": True, "message": "✅ X 官方 API v2 连通成功！可直接拉取任意公开大V时间线。"}
        return {"ok": False, "error": f"X 官方 API v2 返回 HTTP {st}，请核对 Bearer Token 与套餐权限。"}

    if auth_token and ct0:
        st, body = _http_get_text(
            "https://api.x.com/1.1/account/verify_credentials.json",
            headers=_x_web_headers(auth_token, ct0),
            timeout=10,
        )
        if st == 200:
            try:
                j = json.loads(body)
                sname = j.get("screen_name") or "已登录"
                return {"ok": True, "message": f"✅ X 浏览器登录态有效（当前账号 @{sname}）！"}
            except Exception:
                return {"ok": True, "message": "✅ X 浏览器登录态连通成功！"}
        if st in (401, 403, 404):
            return {
                "ok": False,
                "error": (
                    f"X 已限制非浏览器 Cookie 直连接口（HTTP {st}）。"
                    "如需自动拉取 X 请改填「官方 API v2 Bearer Token」或「RSSHub 镜像」；"
                    "或者直接在「🕵️ 大V鉴谎」粘贴推文使用（100% 可用）！"
                ),
            }
        if st == 429:
            return {"ok": False, "error": "X 触发频率限制（HTTP 429），请稍后再试。"}
        return {"ok": False, "error": f"X 登录态探测返回 HTTP {st}。"}

    if rss_tpl:
        res = fetch_x_user_posts(db, "elonmusk", limit=3, force_refresh=True)
        if res.get("ok"):
            return {"ok": True, "message": f"✅ RSSHub / Nitter 镜像连通成功（获取 {len(res.get('posts') or [])} 条测试推文）。"}
        return {"ok": False, "error": res.get("message") or "RSSHub 镜像连接失败"}

    return {
        "ok": False,
        "error": "尚未配置 X 连接方式。请填官方 Bearer Token、RSSHub 镜像或 auth_token + ct0（也可以直接粘贴推文免配置鉴谎）。",
    }


def extract_weibo_uid(raw: str) -> str:
    """从微博 UID 或主页链接（weibo.com/u/1234567890 / m.weibo.cn/u/...）中提取纯数字 UID。"""
    s = str(raw or "").strip()
    m = re.search(r"(?:/u/|/profile/|uid=)(\d{6,14})", s)
    if m:
        return m.group(1)
    if s.isdigit() and 6 <= len(s) <= 14:
        return s
    return ""


def test_weibo_connection(db: Database) -> dict[str, Any]:
    """验证新浪微博 Cookie 或公开热搜连通性。"""
    ck = str(db.get_datasource_config().get("weibo_cookie") or "").strip()
    if not ck:
        return {"ok": False, "error": "请先粘贴并保存新浪微博 Cookie（注：微博热搜雷达免 Cookie 也可直接使用！）。"}
    res = fetch_weibo_user_posts(db, "1638782947", limit=3, force_refresh=True)  # 新浪财经官方 UID 探测
    if res.get("ok"):
        return {"ok": True, "message": f"✅ 新浪微博 Cookie 连通成功（测试拉取新浪财经 {len(res.get('posts') or [])} 条微博）！"}
    return {"ok": False, "error": res.get("message") or "微博 Cookie 无效或已过期"}


def fetch_weibo_user_posts(db: Database, uid_or_url: str, limit: int = 12, force_refresh: bool = False) -> dict[str, Any]:
    """拉取新浪微博博主近期原创微博（支持填 UID 或 weibo.com/u/xxx 主页链接）。"""
    uid = extract_weibo_uid(uid_or_url)
    if not uid:
        return {"ok": False, "message": "请输入有效的微博数字 UID 或主页链接（如 https://weibo.com/u/1638782947）", "posts": []}
    lim = max(3, min(20, int(limit or 12)))
    cache_key = f"wb_posts:{uid}:{lim}"
    if not force_refresh:
        hit = db.get_kline_cache(cache_key)
        if hit and (time.time() - hit[1] < 180):
            return hit[0]
    ck = str(db.get_datasource_config().get("weibo_cookie") or "").strip()
    headers = {
        "Referer": f"https://weibo.com/u/{uid}",
        "Accept": "application/json, text/plain, */*",
    }
    if ck:
        headers["Cookie"] = ck
    url = f"https://weibo.com/ajax/statuses/mymblog?uid={uid}&page=1&feature=1"
    st, body = _http_get_text(url, headers=headers, timeout=12)
    if st == 200:
        try:
            j = json.loads(body)
            rows = ((j.get("data") or {}).get("list") or [])
            posts: list[dict[str, Any]] = []
            disp = f"微博_{uid}"
            for r in rows:
                if not isinstance(r, dict):
                    continue
                if r.get("retweeted_status"):
                    continue  # 跳过转发，聚焦博主原创观点
                u = r.get("user") or {}
                if u.get("screen_name"):
                    disp = str(u["screen_name"])
                txt = _strip_html(r.get("text_raw") or r.get("text") or "")
                mid = str(r.get("mid") or r.get("idstr") or "")
                c_at = _parse_any_date(r.get("created_at") or "")
                if txt:
                    posts.append(
                        {
                            "post_id": mid,
                            "post_time": c_at,
                            "post_url": f"https://weibo.com/{uid}/{r.get('mblogid') or mid}",
                            "text": txt[:600],
                        }
                    )
                if len(posts) >= lim:
                    break
            if posts:
                out = {"ok": True, "source": "weibo_ajax", "handle": uid, "display_name": disp, "posts": posts}
                db.set_kline_cache(cache_key, out)
                return out
            return {"ok": False, "message": "未拉取到原创微博（可能需要填写微博 Cookie 或该博主近期无原创）。", "posts": []}
        except Exception as exc:
            return {"ok": False, "message": f"解析微博返回失败：{exc}（若跳转登录页请在下方填入微博 Cookie）。", "posts": []}
    if st in (401, 403, 414, 432):
        return {"ok": False, "need_weibo_cookie": True, "message": f"微博接口需要登录态（HTTP {st}）。请在上方快捷配置填入微博 Cookie，或直接复制帖子粘贴鉴谎。", "posts": []}
    return {"ok": False, "message": f"拉取微博失败（HTTP {st}），请检查 UID 或直接粘贴帖子鉴谎。", "posts": []}


def _discover_x_graphql_query_id(db: Database, op_name: str, headers: dict[str, str]) -> str:
    """尝试从 X 公开 Web JS bundle 动态获取 GraphQL queryId（缓存 6 小时）。"""
    ck = f"x_gql_qid:{op_name}"
    hit = db.get_kline_cache(ck)
    if hit and (time.time() - hit[1] < 6 * 3600) and hit[0]:
        return str(hit[0])
    st, html = _http_get_text("https://x.com/home", headers=headers, timeout=10)
    if st != 200:
        return ""
    js_urls = list(dict.fromkeys(re.findall(r"https://abs\.twimg\.com/responsive-web/client-web/main\.[a-zA-Z0-9]+\.js", html)))
    for js_url in js_urls[:2]:
        jst, js_body = _http_get_text(js_url, timeout=12)
        if jst != 200:
            continue
        m = re.search(rf'queryId:"([A-Za-z0-9_-]{{16,32}})",operationName:"{re.escape(op_name)}"', js_body)
        if m:
            qid = m.group(1)
            db.set_kline_cache(ck, qid)
            return qid
    return ""


def _parse_graphql_tweets(resp_json: dict[str, Any], handle: str, limit: int) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    instructions = (
        ((((resp_json.get("data") or {}).get("user") or {}).get("result") or {}).get("timeline_v2") or {})
        .get("timeline", {})
        .get("instructions", [])
    )
    if not instructions:
        instructions = (
            ((((resp_json.get("data") or {}).get("user") or {}).get("result") or {}).get("timeline") or {})
            .get("timeline", {})
            .get("instructions", [])
        )
    for ins in instructions:
        for ent in ins.get("entries") or []:
            if len(posts) >= limit:
                break
            content = ent.get("content") or {}
            item_content = content.get("itemContent") or {}
            tr = (item_content.get("tweet_results") or {}).get("result") or {}
            if tr.get("__typename") == "TweetWithVisibilityResults":
                tr = tr.get("tweet") or {}
            legacy = tr.get("legacy") or {}
            full_text = str(legacy.get("full_text") or "").strip()
            if not full_text or full_text.startswith("RT @"):
                continue
            tid = str(legacy.get("id_str") or tr.get("rest_id") or "")
            c_at = _parse_any_date(legacy.get("created_at") or "")
            posts.append(
                {
                    "post_id": tid,
                    "post_time": c_at,
                    "post_url": f"https://x.com/{handle}/status/{tid}" if tid else f"https://x.com/{handle}",
                    "text": full_text[:600],
                }
            )
    return posts


def fetch_x_user_posts(db: Database, handle: str, limit: int = 12, force_refresh: bool = False) -> dict[str, Any]:
    """按优先级拉取 X 用户近期原创推文（绝不绕过验证码/风控，遇到 401/403/429 如实报错）。"""
    h = _clean_handle(handle)
    if not h:
        return {"ok": False, "message": "请输入有效的 X 账号（如 @handle 或 handle）", "posts": []}
    lim = max(3, min(20, int(limit or 12)))
    cache_key = f"x_posts:{h.lower()}:{lim}"
    if not force_refresh:
        hit = db.get_kline_cache(cache_key)
        if hit and (time.time() - hit[1] < 180):
            return hit[0]

    cfg = db.get_datasource_config()
    bearer = str(cfg.get("x_bearer_token") or "").strip()
    auth_token = str(cfg.get("x_auth_token") or "").strip()
    ct0 = str(cfg.get("x_ct0") or "").strip()
    rss_tpl = str(cfg.get("x_rss_base_url") or "").strip()

    # 1. 官方 API v2
    if bearer:
        hdr = {"Authorization": f"Bearer {bearer}"}
        st, body = _http_get_text(f"https://api.x.com/2/users/by/username/{urllib.parse.quote(h)}", headers=hdr, timeout=10)
        if st == 200:
            try:
                uid = (json.loads(body).get("data") or {}).get("id")
                disp = (json.loads(body).get("data") or {}).get("name") or h
                if uid:
                    tw_url = (
                        f"https://api.x.com/2/users/{uid}/tweets"
                        f"?max_results={max(5, min(20, lim))}&exclude=retweets&tweet.fields=created_at"
                    )
                    st2, b2 = _http_get_text(tw_url, headers=hdr, timeout=12)
                    if st2 == 200:
                        items = json.loads(b2).get("data") or []
                        posts = [
                            {
                                "post_id": str(it.get("id") or ""),
                                "post_time": _parse_any_date(it.get("created_at") or ""),
                                "post_url": f"https://x.com/{h}/status/{it.get('id')}",
                                "text": str(it.get("text") or "")[:600],
                            }
                            for it in items
                            if str(it.get("text") or "").strip()
                        ]
                        out = {"ok": True, "source": "x_api_v2", "handle": h, "display_name": disp, "posts": posts}
                        db.set_kline_cache(cache_key, out)
                        return out
            except Exception as exc:
                return {"ok": False, "message": f"解析 X 官方 API v2 失败：{exc}", "posts": []}
        elif st in (401, 403, 429):
            return {"ok": False, "message": f"X 官方 API v2 返回 HTTP {st}（Token 无效、权限不足或被限流），请检查配置或直接粘贴推文。", "posts": []}

    # 2. 用户本人浏览器登录态（auth_token + ct0）
    if auth_token and ct0:
        hdr = _x_web_headers(auth_token, ct0)
        # 2a. 先尝试简洁的 v1.1 timeline（兼容度高）
        v1_url = (
            f"https://api.x.com/1.1/statuses/user_timeline.json"
            f"?screen_name={urllib.parse.quote(h)}&count={lim}&tweet_mode=extended&include_rts=false"
        )
        st, body = _http_get_text(v1_url, headers=hdr, timeout=12)
        if st == 200:
            try:
                rows = json.loads(body)
                if isinstance(rows, list):
                    posts = []
                    disp = h
                    for r in rows:
                        if not isinstance(r, dict):
                            continue
                        u = r.get("user") or {}
                        if u.get("name"):
                            disp = str(u["name"])
                        txt = str(r.get("full_text") or r.get("text") or "").strip()
                        tid = str(r.get("id_str") or r.get("id") or "")
                        if txt and not txt.startswith("RT @"):
                            posts.append(
                                {
                                    "post_id": tid,
                                    "post_time": _parse_any_date(r.get("created_at") or ""),
                                    "post_url": f"https://x.com/{h}/status/{tid}" if tid else f"https://x.com/{h}",
                                    "text": txt[:600],
                                }
                            )
                    out = {"ok": True, "source": "x_cookie_v1", "handle": h, "display_name": disp, "posts": posts}
                    db.set_kline_cache(cache_key, out)
                    return out
            except Exception:
                pass
        elif st == 429:
            return {"ok": False, "message": "X 触发频率限制（HTTP 429），请稍后再试或直接粘贴推文。", "posts": []}

        # 2b. 回退到 X Web GraphQL（动态发现 queryId）
        try:
            q_user = _discover_x_graphql_query_id(db, "UserByScreenName", hdr)
            q_tweets = _discover_x_graphql_query_id(db, "UserTweets", hdr)
            if q_user and q_tweets:
                u_vars = json.dumps({"screen_name": h, "withSafetyModeUserFields": True})
                u_feats = json.dumps({"hidden_profile_subscriptions_enabled": True, "rweb_tipjar_consumption_enabled": True, "responsive_web_graphql_exclude_directive_enabled": True, "verified_phone_label_enabled": False, "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False, "responsive_web_graphql_timeline_navigation_enabled": True})
                u_url = f"https://x.com/i/api/graphql/{q_user}/UserByScreenName?variables={urllib.parse.quote(u_vars)}&features={urllib.parse.quote(u_feats)}"
                ust, ubody = _http_get_text(u_url, headers=hdr, timeout=12)
                if ust == 200:
                    uj = json.loads(ubody)
                    ures = ((uj.get("data") or {}).get("user") or {}).get("result") or {}
                    rest_id = str(ures.get("rest_id") or "")
                    disp = str(((ures.get("legacy") or {}).get("name")) or h)
                    if rest_id:
                        t_vars = json.dumps({"userId": rest_id, "count": lim, "includePromotedContent": False, "withQuickPromoteEligibilityTweetFields": False, "withVoice": False, "withV2Timeline": True})
                        t_url = f"https://x.com/i/api/graphql/{q_tweets}/UserTweets?variables={urllib.parse.quote(t_vars)}&features={urllib.parse.quote(u_feats)}"
                        tst, tbody = _http_get_text(t_url, headers=hdr, timeout=12)
                        if tst == 200:
                            posts = _parse_graphql_tweets(json.loads(tbody), h, lim)
                            out = {"ok": True, "source": "x_cookie_gql", "handle": h, "display_name": disp, "posts": posts}
                            db.set_kline_cache(cache_key, out)
                            return out
                if ust in (401, 403):
                    return {"ok": False, "message": f"X 登录态已失效或被限制（HTTP {ust}），请重新从浏览器复制 auth_token / ct0，或直接粘贴推文。", "posts": []}
        except Exception:
            pass
        if st in (401, 403):
            return {"ok": False, "message": f"X 登录态失效或风控拒绝（HTTP {st}），请重新复制 Cookie 或直接粘贴推文鉴谎。", "posts": []}

    # 3. RSSHub / Nitter 镜像
    if rss_tpl:
        feed_url = rss_tpl.replace("{handle}", urllib.parse.quote(h)) if "{handle}" in rss_tpl else f"{rss_tpl.rstrip('/')}/{urllib.parse.quote(h)}"
        st, body = _http_get_text(feed_url, timeout=12)
        if st == 200 and "<item" in body:
            posts = parse_rss_posts_xml(body, h, limit=lim)
            if posts:
                out = {"ok": True, "source": "x_rss", "handle": h, "display_name": h, "posts": posts}
                db.set_kline_cache(cache_key, out)
                return out
        return {"ok": False, "message": f"RSSHub 镜像未返回有效推文（HTTP {st}），请检查镜像地址或直接粘贴推文。", "posts": []}

    return {
        "ok": False,
        "need_x_config": True,
        "message": "尚未连接 X 账号。点击「⚙ 配置中心 → ③ 增强数据源」填入浏览器 auth_token + ct0（或官方 Bearer Token / RSSHub 镜像）；也可以直接在下方粘贴推文立即鉴谎！",
        "posts": [],
    }


def _build_name_lookup(db: Database | None = None) -> list[tuple[str, str, bool]]:
    mapping: dict[str, tuple[str, bool]] = {}
    for pool in (CORE_ETF_POOL, LOW_PRICE_BLUECHIP_POOL, DEFAULT_WATCHLIST):
        for it in pool:
            nm = str(it.get("name") or "").strip()
            cd = normalize_code(it.get("code") or "")
            if nm and len(cd) == 6:
                mapping[nm] = (cd, bool(it.get("is_etf", is_etf_code(cd))))
    if db is not None:
        try:
            for it in db.list_watchlist():
                nm = str(it.get("name") or "").strip()
                cd = normalize_code(it.get("code") or "")
                if nm and len(cd) == 6 and not nm.isdigit():
                    mapping[nm] = (cd, bool(it.get("is_etf", is_etf_code(cd))))
        except Exception:
            pass
    # 按名称长度降序，避免「红利ETF」抢先匹配「红利低波ETF」
    rows = [(nm, cd, etf) for nm, (cd, etf) in mapping.items()]
    rows.sort(key=lambda x: len(x[0]), reverse=True)
    return rows


def _detect_stance(snippet: str) -> str:
    bear_hit = any(k in snippet for k in BEAR_STANCE_TERMS)
    bull_hit = any(k in snippet for k in BULL_STANCE_TERMS)
    if bear_hit and not bull_hit:
        return "BEAR"
    if bull_hit:
        return "BULL"
    return "WATCH"


def _extract_claimed_price(snippet: str, is_etf: bool) -> float:
    patterns = (
        r"(?:成本|买价|买入价|建仓价|现价|均价|开仓|@|¥|￥)\s*([0-9]+(?:\.[0-9]{1,3})?)",
        r"([0-9]+(?:\.[0-9]{1,3})?)\s*(?:元|块)?\s*(?:买入|建仓|加仓|上车|低吸|买进)",
    )
    candidates: list[float] = []
    for pat in patterns:
        for m in re.finditer(pat, snippet):
            try:
                val = float(m.group(1))
                if is_etf and 0.1 <= val <= 300.0:
                    candidates.append(round(val, 3))
                elif not is_etf and 0.5 <= val <= 3000.0:
                    candidates.append(round(val, 2))
            except Exception:
                continue
    return candidates[0] if candidates else 0.0


def _local_clause(src: str, start: int, end: int) -> str:
    """截取包含该标的的最近子句（按中文/英文标点切分，避免串到上一只股票的价格）。"""
    seps = "，。；！\n,;"
    ls = start
    while ls > 0 and src[ls - 1] not in seps:
        ls -= 1
    re_ = end
    while re_ < len(src) and src[re_] not in seps:
        re_ += 1
    return src[max(0, ls):min(len(src), re_)]


def extract_a_share_mentions(text: str, db: Database | None = None) -> list[dict[str, Any]]:
    """从单条或多条推文中提取 A 股/ETF 代码、名称、大V立场与自称买入价。"""
    src = str(text or "")
    if not src.strip():
        return []
    found: dict[str, dict[str, Any]] = {}
    name_lookup = _build_name_lookup(db)
    code_to_name = {cd: nm for nm, cd, _ in name_lookup}

    # 1. 提取显式 6 位代码（兼容 $600519 / #159928 / sh510300 / 510300.SH）
    for m in re.finditer(r"(?:^|[^0-9])(?:sh|sz|SH|SZ)?(?:\$|#)?(\d{6})(?:\.(?:SH|SZ|sh|sz))?(?=$|[^0-9])", src):
        code = m.group(1)
        if not code.startswith(_VALID_CODE_PREFIXES):
            continue
        clause = _local_clause(src, m.start(), m.end())
        etf = is_etf_code(code)
        if code not in found:
            found[code] = {
                "code": code,
                "name": code_to_name.get(code, code),
                "is_etf": etf,
                "claimed_stance": _detect_stance(clause if any(k in clause for k in (BEAR_STANCE_TERMS + BULL_STANCE_TERMS)) else src),
                "claimed_price": _extract_claimed_price(clause, etf),
            }

    # 2. 按中文名称匹配常见 ETF 与核心蓝筹
    masked_src = src
    for nm, cd, etf in name_lookup:
        if len(nm) < 2:
            continue
        idx = masked_src.find(nm)
        if idx >= 0:
            clause = _local_clause(src, idx, idx + len(nm))
            if cd not in found:
                found[cd] = {
                    "code": cd,
                    "name": nm,
                    "is_etf": etf,
                    "claimed_stance": _detect_stance(clause if any(k in clause for k in (BEAR_STANCE_TERMS + BULL_STANCE_TERMS)) else src),
                    "claimed_price": _extract_claimed_price(clause, etf),
                }
            elif found[cd]["name"] == cd:
                found[cd]["name"] = nm
            masked_src = masked_src.replace(nm, "□" * len(nm))

    return list(found.values())


def split_pasted_posts(raw_text: str, default_date: str = "") -> list[dict[str, Any]]:
    """将用户粘贴的多条推文（用 --- 或空行分隔）拆分为结构化列表。"""
    s = str(raw_text or "").strip()
    if not s:
        return []
    blocks = re.split(r"\n\s*---+\s*\n|\n{2,}", s)
    pdate = _parse_any_date(default_date) if default_date else today_str()
    posts: list[dict[str, Any]] = []
    for idx, blk in enumerate(blocks):
        txt = blk.strip()
        if len(txt) < 3:
            continue
        m_dt = re.search(r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2})", txt)
        posts.append(
            {
                "post_id": "",
                "post_time": _parse_any_date(m_dt.group(1)) if m_dt else pdate,
                "post_url": "",
                "text": txt[:600],
            }
        )
    return posts[:20]


def audit_kol_authenticity(
    ctx: Any,
    handle: str,
    posts: list[dict[str, Any]],
    platform: str = "x",
) -> dict[str, Any]:
    """第一关：6 维大V真伪鉴谎评分（满分 98，最低 5）。"""
    h = _clean_handle(handle) or "匿名大V"
    all_text = "\n".join(str(p.get("text") or "") for p in posts)
    low_text = all_text.lower()

    # 提取全部提及标的并附带对应帖子信息
    mentions: list[dict[str, Any]] = []
    for p in posts:
        ms = extract_a_share_mentions(p.get("text") or "", db=ctx.db)
        for m in ms:
            mentions.append(
                {
                    **m,
                    "post_id": str(p.get("post_id") or ""),
                    "post_time": str(p.get("post_time") or today_str()),
                    "post_url": str(p.get("post_url") or ""),
                    "post_text": str(p.get("text") or ""),
                }
            )

    score = 75
    checks: list[dict[str, Any]] = []

    # 1. 引流与杀猪盘红线
    scam_hits = [kw for kw in SCAM_REDLINE_TERMS if kw.lower() in low_text]
    if scam_hits:
        score -= 35
        checks.append(
            {
                "key": "scam_redline",
                "title": "引流与杀猪盘红线",
                "status": "fail",
                "badge": "🔴 命中高危词",
                "delta": -35,
                "detail": f"检测到疑似引流/夸大承诺词：{'、'.join(scam_hits[:5])}。凡拉群带单、喊必涨停的，99% 是割韭菜！",
            }
        )
    else:
        checks.append(
            {
                "key": "scam_redline",
                "title": "引流与杀猪盘红线",
                "status": "pass",
                "badge": "🟢 未见引流",
                "delta": 0,
                "detail": "未发现加微信/电报群/收费带单/保本必涨停等典型杀猪盘话术。",
            }
        )

    # 2. 真实 K 线时间戳马后炮核验
    hindsight_words = [kw for kw in HINDSIGHT_TERMS if kw in all_text]
    hindsight_codes: set[str] = set()
    surge_warns: list[str] = []
    kline_map: dict[str, list[dict[str, Any]]] = {}
    unique_codes = list(dict.fromkeys(m["code"] for m in mentions))[:6]
    for c in unique_codes:
        try:
            kd = fetch_klines(ctx.db, c, period="1d", limit=30, force_refresh=False)
            kline_map[c] = kd.get("bars") or []
        except Exception:
            kline_map[c] = []

    for m in mentions:
        bars = kline_map.get(m["code"]) or []
        if len(bars) < 6:
            continue
        pdate = str(m.get("post_time") or "")[:10]
        target_idx = len(bars) - 1
        for i in range(len(bars) - 1, -1, -1):
            if str(bars[i].get("time") or "")[:10] <= pdate:
                target_idx = i
                break
        base_idx = max(0, target_idx - 4)
        c_now = float(bars[target_idx]["close"])
        c_prev = float(bars[base_idx]["close"])
        ret_5d = ((c_now - c_prev) / c_prev * 100.0) if c_prev > 0 else 0.0
        post_txt = str(m.get("post_text") or "")
        if any(kw in post_txt for kw in HINDSIGHT_TERMS) and ret_5d >= 6.0:
            hindsight_codes.add(m["code"])
        elif m.get("claimed_stance") == "BULL" and ret_5d >= 12.0:
            surge_warns.append(f"{m['name']}(近5日已涨{ret_5d:+.1f}%)")

    if hindsight_codes:
        score -= 22
        checks.append(
            {
                "key": "hindsight_verify",
                "title": "K线时间戳马后炮核验",
                "status": "fail",
                "badge": "🔴 疑似马后炮",
                "delta": -22,
                "detail": f"检测到「{'、'.join(hindsight_words[:3])}」等事后炫耀词，且标的 {'、'.join(sorted(hindsight_codes))} 发帖前已大涨，小心涨完才吹！",
            }
        )
    elif surge_warns or hindsight_words:
        score -= 10
        detail_parts = []
        if hindsight_words:
            detail_parts.append(f"含事后炫耀措辞（{'、'.join(hindsight_words[:3])}）")
        if surge_warns:
            detail_parts.append(f"喊多标的已连涨（{'、'.join(surge_warns[:2])}）")
        checks.append(
            {
                "key": "hindsight_verify",
                "title": "K线时间戳马后炮核验",
                "status": "warn",
                "badge": "🟡 偏晚/高潮喊单",
                "delta": -10,
                "detail": "；".join(detail_parts) + "，跟单极易站岗接盘。",
            }
        )
    else:
        checks.append(
            {
                "key": "hindsight_verify",
                "title": "K线时间戳马后炮核验",
                "status": "pass",
                "badge": "🟢 暂未见马后炮",
                "delta": 0,
                "detail": "对照真实日 K 线，未发现显著“大涨后吹昨天已买”的马后炮特征。",
            }
        )

    # 3. 自称买入价真实区间核验
    price_checked = 0
    price_mismatch: list[str] = []
    for m in mentions:
        cp = float(m.get("claimed_price") or 0.0)
        if cp <= 0:
            continue
        bars = kline_map.get(m["code"]) or []
        if not bars:
            continue
        price_checked += 1
        recent = bars[-6:]
        low_min = min(float(b["low"]) for b in recent) * 0.985
        high_max = max(float(b["high"]) for b in recent) * 1.015
        if not (low_min <= cp <= high_max):
            price_mismatch.append(f"{m['name']}(自称¥{cp} vs 近期真实区间¥{low_min:.2f}~¥{high_max:.2f})")

    if price_mismatch:
        score -= 25
        checks.append(
            {
                "key": "price_integrity",
                "title": "自称买价真实性核验",
                "status": "fail",
                "badge": "🔴 价格失真/疑P图",
                "delta": -25,
                "detail": f"异常价位：{'；'.join(price_mismatch[:2])}，不在近期真实成交区间内！",
            }
        )
    elif price_checked > 0:
        score += 5
        checks.append(
            {
                "key": "price_integrity",
                "title": "自称买价真实性核验",
                "status": "pass",
                "badge": "🟢 价格在真实区间",
                "delta": 5,
                "detail": f"已核验 {price_checked} 处自称价位，均落在真实日 K 成交区间内。",
            }
        )
    else:
        checks.append(
            {
                "key": "price_integrity",
                "title": "自称买价真实性核验",
                "status": "warn",
                "badge": "⚪ 未提供具体买价",
                "delta": 0,
                "detail": "推文未写具体成交价/成本价，建议多观察几条带明确价位与时间戳的帖子。",
            }
        )

    # 4. 止损与仓位透明度
    disc_hits = [kw for kw in DISCIPLINE_TERMS if kw in all_text]
    hype_hits = [kw for kw in HYPE_TERMS if kw.lower() in low_text]
    if disc_hits and not hype_hits:
        score += 10
        checks.append(
            {
                "key": "discipline_transparency",
                "title": "止损与仓位透明度",
                "status": "pass",
                "badge": "🟢 纪律较清晰",
                "delta": 10,
                "detail": f"提及了风险与仓位约束（{'、'.join(disc_hits[:4])}），相对理性。",
            }
        )
    elif hype_hits and not disc_hits:
        score -= 15
        checks.append(
            {
                "key": "discipline_transparency",
                "title": "止损与仓位透明度",
                "status": "fail",
                "badge": "🔴 煽动情绪无止损",
                "delta": -15,
                "detail": f"出现情绪煽动词（{'、'.join(hype_hits[:4])}）且只字不提止损/仓位，风险极高。",
            }
        )
    else:
        checks.append(
            {
                "key": "discipline_transparency",
                "title": "止损与仓位透明度",
                "status": "warn",
                "badge": "🟡 纪律说明偏弱",
                "delta": -3 if hype_hits else 0,
                "detail": "缺少明确的止损价或仓位比例说明，自己跟单务必补设硬止损。",
            }
        )
        if hype_hits:
            score -= 3

    # 5. 标的流动性与垃圾股排雷
    bad_names = [m["name"] for m in mentions if "ST" in str(m.get("name") or "").upper() or "退" in str(m.get("name") or "")]
    liquid_cnt = sum(1 for m in mentions if m["code"] in _LIQUID_BLUECHIP_CODES or m["is_etf"])
    if bad_names:
        score -= 15
        checks.append(
            {
                "key": "symbol_quality",
                "title": "标的流动性与排雷",
                "status": "fail",
                "badge": "🔴 含ST/退市风险",
                "delta": -15,
                "detail": f"涉及高风险 ST/退市股（{'、'.join(bad_names[:3])}），小白坚决远离。",
            }
        )
    elif liquid_cnt > 0:
        score += 5
        checks.append(
            {
                "key": "symbol_quality",
                "title": "标的流动性与排雷",
                "status": "pass",
                "badge": "🟢 主流ETF/大票",
                "delta": 5,
                "detail": "提及标的多为高流动性 ETF 或核心蓝筹，不容易被小资金控盘收割。",
            }
        )
    else:
        checks.append(
            {
                "key": "symbol_quality",
                "title": "标的流动性与排雷",
                "status": "warn",
                "badge": "🟡 个股需严查",
                "delta": 0,
                "detail": "提及非核心池个股，下方已逐只跑三关排雷体检，切忌盲目抬轿。",
            }
        )

    # 6. 本机历史打假台账战绩
    hist_calls = ctx.db.list_kol_calls(handle=h, limit=30)
    if len(hist_calls) >= 3:
        ledger_info = evaluate_kol_ledger(ctx, handle_filter=h)
        lb = (ledger_info.get("leaderboard") or [{}])[0]
        wr = float(lb.get("win_rate") or 0.0)
        avg_r = float(lb.get("avg_return_pct") or 0.0)
        if wr >= 60.0 and avg_r > 0:
            score += 10
            st_l, bg_l, dl_l = "pass", f"🟢 历史胜率 {wr:.0f}%", 10
        elif wr < 40.0:
            score -= 15
            st_l, bg_l, dl_l = "fail", f"🔴 历史胜率 {wr:.0f}%", -15
        else:
            st_l, bg_l, dl_l = "warn", f"🟡 历史胜率 {wr:.0f}%", 0
        checks.append(
            {
                "key": "ledger_track_record",
                "title": "本机打假台账战绩",
                "status": st_l,
                "badge": bg_l,
                "delta": dl_l,
                "detail": f"本机累计追踪 {len(hist_calls)} 次喊单，扣除手续费后平均收益 {avg_r:+.2f}%。",
            }
        )
    else:
        checks.append(
            {
                "key": "ledger_track_record",
                "title": "本机打假台账战绩",
                "status": "warn",
                "badge": "⚪ 样本不足",
                "delta": 0,
                "detail": f"当前本机仅有 {len(hist_calls)} 条历史记录（需满 3 条开始计入战绩），系统已为你自动存档追踪！",
            }
        )

    trust_score = max(5, min(98, int(round(score))))
    if scam_hits or trust_score < 45:
        trust_level = "danger"
        trust_verdict = "🔴 高危疑假 / 警惕杀猪盘（强烈建议勿跟单！）"
    elif trust_score >= 72:
        trust_level = "good"
        trust_verdict = "🟢 相对靠谱（仍须过下方标的体检，绝不无脑跟）"
    else:
        trust_level = "caution"
        trust_verdict = "🟡 真伪待考（有疑点，建议先收藏进打假台账观察）"

    return {
        "handle": h,
        "platform": platform,
        "trust_score": trust_score,
        "trust_level": trust_level,
        "trust_verdict": trust_verdict,
        "checks": checks,
        "hindsight_codes": sorted(hindsight_codes),
        "mentions": mentions,
        "post_count": len(posts),
    }


def diagnose_kol_symbols(
    ctx: Any,
    mentions: list[dict[str, Any]],
    trust_level: str,
    trust_score: int,
) -> list[dict[str, Any]]:
    """第二关：对大V提及的 A股/ETF 逐只执行三关红绿灯体检 + 硬排雷 + 真实余额/仓位校验。"""
    dedup: dict[str, dict[str, Any]] = {}
    for m in mentions:
        c = m["code"]
        if c not in dedup:
            dedup[c] = dict(m)
    targets = list(dedup.values())[:8]
    if not targets:
        return []

    real_acc = ctx.db.get_real_account()
    real_cash = float(real_acc.get("cash") or ctx.db.get_risk_config().get("usable_budget") or 0.0)
    open_real = [h for h in ctx.db.list_holdings(status="open") if h.get("account_type", "real") == "real"]
    holdings_mv = sum(float(h["qty"]) * float(h["avg_cost"]) for h in open_real)
    total_assets = max(real_cash + holdings_mv, float(real_acc.get("deposited_capital") or 0.0))
    try:
        regime = _detect_market_regime(ctx.db)
    except Exception:
        regime = {"mode": "caution", "label": "震荡轻仓", "max_pos_pct": 40}
    max_pos_pct = float(regime.get("max_pos_pct", 40) or 40)
    deployable_cash = round(min(real_cash, max(0.0, total_assets * max_pos_pct / 100.0 - holdings_mv)), 2)

    def _check_one(m: dict[str, Any]) -> dict[str, Any]:
        c = m["code"]
        etf = bool(m.get("is_etf"))
        try:
            ana = ctx.analyze_symbol(c, period="1d", force_refresh=False)
            dec = ana["decision"]
            plan = dec.get("plan") or {}
            ana_name = str(ana.get("name") or "").strip()
            fallback_name = str(m.get("name") or c).strip()
            name = ana_name if (ana_name and ana_name != c) else fallback_name
            etf = bool(ana.get("is_etf", etf))
            price = float(dec.get("last_price") or 0.0)
            pct = float(dec.get("last_pct") or 0.0)
            bias20 = float(dec.get("bias20") or 0.0)
            bars = ana.get("bars") or []
            ret_5d = 0.0
            if len(bars) >= 6 and float(bars[-6]["close"]) > 0:
                ret_5d = (float(bars[-1]["close"]) - float(bars[-6]["close"])) / float(bars[-6]["close"]) * 100.0
            sl = float(plan.get("stop_loss") or round(price * 0.97, 3 if etf else 2))
            tp = float(plan.get("target_price") or round(price * 1.02, 3 if etf else 2))
            action = str(dec.get("action") or "WAIT")
            badge = str(dec.get("badge") or "🟡 观望")
            headline = str(dec.get("headline") or "")
        except Exception as exc:
            return {
                **m,
                "name": m.get("name") or c,
                "is_etf": etf,
                "last_price": 0.0,
                "last_pct": 0.0,
                "min_lot_cost": 0.0,
                "action": "WAIT",
                "badge": "⚪ 行情暂缺",
                "stop_loss": 0.0,
                "target_price": 0.0,
                "follow_verdict": "⚪ 暂无法体检",
                "follow_pill": "pill-wait",
                "follow_advice": f"暂时拉不到 {c} 的日 K 数据（{exc}），请点看图重试。",
                "suggested_qty": 0,
            }

        hard_hits: list[str] = []
        if not etf:
            try:
                intel = fetch_enriched_stock_intel(ctx.db, c, name, limit=4)
                hard_hits = list(intel.get("hard_risk_hits") or [])
            except Exception:
                pass
            if "ST" in name.upper() or "退" in name:
                hard_hits.insert(0, "ST/退市风险")
        elif any(k in name for k in ("退市", "终止上市", "清算")):
            hard_hits.append("ETF清算/退市风险")

        lot_cost = calc_min_lot_cost(price, etf) if price > 0 else 0.0
        suggested_qty = 100
        if deployable_cash >= lot_cost > 0:
            lots = max(1, int(deployable_cash // lot_cost))
            suggested_qty = lots * 100

        # 给出反接盘跟单建议
        if trust_level == "danger":
            fv, fp = "⛔ 别跟（大V疑似高危）", "pill-forbid"
            fa = f"发言者可信度仅 {trust_score} 分，命中高危信号，哪怕标的好也不要因他跟单！"
        elif m.get("claimed_stance") == "BEAR":
            fv, fp = "👀 大V看空/减仓", "pill-sell"
            fa = f"大V提到卖出/减仓。当前本机信号：{badge}；如果你持有请核对止损线 ¥{sl}。"
        elif hard_hits:
            fv, fp = "⛔ 别碰（硬排雷拦截）", "pill-forbid"
            fa = f"命中高危雷点（{'、'.join(hard_hits[:3])}），一票否决！"
        elif action == "FORBID":
            fv, fp = "⛔ 别碰（红灯禁入）", "pill-forbid"
            fa = headline or "当前处于不追高或下跌不抄底红灯区间，坚决不跟。"
        elif bias20 > 3.5 or ret_5d > 6.0:
            fv, fp = "⏳ 已经晚了·别追高", "pill-sell"
            fa = f"近 5 日已涨 {ret_5d:+.1f}%（偏离20日线 {bias20:+.1f}%），现在跟就是替人接盘！等回踩企稳再看。"
        elif real_cash > 0 and lot_cost > real_cash:
            fv, fp = "💰 买不起（超可用现金）", "pill-wait"
            fa = f"1手门槛约 ¥{lot_cost:,.0f}，超过你当前可用现金 ¥{real_cash:,.0f}，硬买会打乱资金计划。"
        elif action == "BUY" and (real_cash <= 0 or lot_cost <= deployable_cash):
            fv, fp = "🟢 体检通过·可轻仓关注", "pill-buy"
            fa = f"三关全过未追高！若打算试错，建议最多买 {suggested_qty} 股（约 ¥{lot_cost * (suggested_qty // 100):,.0f}），严格止损 ¥{sl}。"
        elif action == "BUY":
            fv, fp = "🟡 标的合格·仓位额度不够", "pill-wait"
            fa = f"标的过关，但按大盘上限 {max_pos_pct:.0f}% 今日新增额度仅 ¥{deployable_cash:,.0f}，1手约 ¥{lot_cost:,.0f} 会超仓位线，建议先观望。"
        else:
            fv, fp = "🟡 暂观望·等绿灯买点", "pill-wait"
            fa = f"{headline or '暂未触发绿灯买点'}（现价 ¥{price}，参考止损 ¥{sl}）。"

        return {
            **m,
            "name": name,
            "is_etf": etf,
            "last_price": round(price, 3 if etf else 2),
            "last_pct": round(pct, 2),
            "bias20": round(bias20, 2),
            "ret_5d": round(ret_5d, 2),
            "min_lot_cost": lot_cost,
            "action": action,
            "badge": badge,
            "headline": headline,
            "stop_loss": sl,
            "target_price": tp,
            "hard_risk_hits": hard_hits,
            "follow_verdict": fv,
            "follow_pill": fp,
            "follow_advice": fa,
            "suggested_qty": suggested_qty if fp == "pill-buy" else 100,
        }

    with ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(_check_one, targets))


def run_kol_audit_and_save(
    ctx: Any,
    handle: str,
    posts: list[dict[str, Any]],
    platform: str = "x",
    display_name: str = "",
    save_watchlist: bool = True,
    source_mode: str = "paste",
) -> dict[str, Any]:
    """执行完整的两关流程（鉴谎 + 标的体检）并自动归档进打假台账。"""
    audit = audit_kol_authenticity(ctx, handle, posts, platform=platform)
    diagnosed = diagnose_kol_symbols(ctx, audit["mentions"], audit["trust_level"], audit["trust_score"])

    kol_row = None
    if save_watchlist and audit["handle"] != "匿名大V":
        kol_row = ctx.db.upsert_kol(
            platform=platform,
            handle=audit["handle"],
            display_name=display_name or audit["handle"],
            last_trust_score=audit["trust_score"],
            last_verdict=audit["trust_verdict"],
        )

    kol_id = kol_row["id"] if kol_row else None
    hs_set = set(audit.get("hindsight_codes") or [])
    saved_calls = 0
    for d in diagnosed:
        if float(d.get("last_price") or 0.0) <= 0:
            continue
        ctx.db.add_kol_call(
            {
                "kol_id": kol_id,
                "platform": platform,
                "handle": audit["handle"],
                "post_id": d.get("post_id", ""),
                "post_time": d.get("post_time", today_str()),
                "post_url": d.get("post_url", ""),
                "post_text": d.get("post_text", ""),
                "code": d["code"],
                "name": d["name"],
                "is_etf": d["is_etf"],
                "claimed_stance": d.get("claimed_stance", "BULL"),
                "claimed_price": d.get("claimed_price", 0.0),
                "ref_price": d["last_price"],
                "hindsight_flag": d["code"] in hs_set,
                "trust_score": audit["trust_score"],
                "audit_summary": f"{d['follow_verdict']}：{d['follow_advice']}"[:200],
            }
        )
        saved_calls += 1

    return {
        "ok": True,
        "source_mode": source_mode,
        "handle": audit["handle"],
        "display_name": display_name or audit["handle"],
        "platform": platform,
        "post_count": audit["post_count"],
        "trust_score": audit["trust_score"],
        "trust_level": audit["trust_level"],
        "trust_verdict": audit["trust_verdict"],
        "checks": audit["checks"],
        "symbols": diagnosed,
        "saved_calls": saved_calls,
        "raw_posts_preview": [
            {"post_time": p.get("post_time", ""), "text": str(p.get("text") or "")[:200], "post_url": p.get("post_url", "")}
            for p in posts[:5]
        ],
    }


def evaluate_kol_ledger(ctx: Any, handle_filter: str | None = None, limit: int = 60) -> dict[str, Any]:
    """实时计算大V历史喊单台账净收益与胜率排行榜。"""
    calls = ctx.db.list_kol_calls(handle=handle_filter, limit=limit)
    if not calls:
        return {"calls": [], "leaderboard": []}

    secids: list[str] = []
    for r in calls:
        c = normalize_code(r["code"])
        if len(c) == 6 and c.isdigit():
            sid = f"{'1' if c.startswith(('5', '6', '9')) else '0'}.{c}"
            if sid not in secids:
                secids.append(sid)
    quotes: dict[str, dict[str, Any]] = {}
    if secids:
        try:
            quotes = fetch_batch_quotes(secids[:40], timeout=8)
        except Exception:
            pass

    stats: dict[str, dict[str, Any]] = {}
    enriched_calls: list[dict[str, Any]] = []
    for r in calls:
        ep = float(r.get("ref_price") or 0.0)
        cur = float((quotes.get(r["code"]) or {}).get("price") or ep)
        etf = bool(r.get("is_etf"))
        if ep > 0:
            amt_buy = 10000.0
            amt_sell = amt_buy * (cur / ep)
            fee = calc_fee(amt_buy, "BUY", etf) + calc_fee(amt_sell, "SELL", etf)
            raw_ret = (amt_sell - fee - amt_buy) / amt_buy * 100.0
            net_ret = round(-raw_ret if r.get("claimed_stance") == "BEAR" else raw_ret, 2)
        else:
            net_ret = 0.0
        enriched_calls.append(
            {
                **r,
                "current_price": round(cur, 3 if etf else 2),
                "net_return_pct": net_ret,
                "is_win": net_ret > 0,
            }
        )
        key = str(r["handle"])
        st = stats.setdefault(
            key,
            {
                "handle": key,
                "platform": r.get("platform", "x"),
                "call_count": 0,
                "wins": 0,
                "sum_ret": 0.0,
                "hindsight_count": 0,
                "last_trust_score": int(r.get("trust_score") or 50),
            },
        )
        st["call_count"] += 1
        if net_ret > 0:
            st["wins"] += 1
        st["sum_ret"] += net_ret
        if r.get("hindsight_flag"):
            st["hindsight_count"] += 1

    leaderboard = []
    for st in stats.values():
        cnt = max(1, st["call_count"])
        leaderboard.append(
            {
                "handle": st["handle"],
                "platform": st["platform"],
                "call_count": st["call_count"],
                "win_rate": round(st["wins"] / cnt * 100.0, 1),
                "avg_return_pct": round(st["sum_ret"] / cnt, 2),
                "hindsight_count": st["hindsight_count"],
                "last_trust_score": st["last_trust_score"],
            }
        )
    leaderboard.sort(key=lambda x: (-x["last_trust_score"], -x["win_rate"], -x["call_count"]))
    return {"calls": enriched_calls, "leaderboard": leaderboard}
