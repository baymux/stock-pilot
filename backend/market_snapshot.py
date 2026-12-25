# -*- coding: utf-8 -*-
from __future__ import annotations

"""全市场 A 股 / ETF 分层快筛快照模块（Stock Pilot v1.8）。

参考 simonlin1212/a-stock-data (Apache-2.0) 公开接口形态，纯 Python 标准库 urllib 实现。
安全与完整性保证：
  1. 严格记录每批元数据（开始/结束时间、接口声明总数、去重代码数、页数、完整性标志）。
  2. 任意分页失败或结构异常即中止，绝不用残缺批次覆盖上次完整快照缓存。
  3. 分层筛选仅用于研究与人工核对，绝不直接触发任何自动交易委托。
"""

import http.client
import json
import math
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any

from .calendar_cn import now_cn
from .config import calc_min_lot_cost, is_etf_code, normalize_code
from .db import Database
from .market import HEADERS, fetch_suspension_list, record_data_capability
from .market_universe import SOURCE as BACKUP_SOURCE, expected_day, fetch_backup

_SCOPE_FS: dict[str, str] = {
    "ashare": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
    "etf": "b:MK0021,b:MK0022,b:MK0023,b:MK0024",
}

_COMPLETE_KEY = "market_snapshot:complete:v1:{scope}"
_LAST_ATTEMPT_KEY = "market_snapshot:last_attempt:v1:{scope}"


def _http_get_json(url: str, timeout: int = 8, *, headers=None, fmt="json"):
    """主备共用这一网络入口，离线替换它即可阻断所有快照请求。"""
    req = urllib.request.Request(url, headers=headers or HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(8*1024*1024+1)
    if len(raw) > 8*1024*1024:
        raise ValueError("快照响应超出大小限制")
    if fmt == "bytes":
        return raw
    if fmt == "gbk":
        return raw.decode("gbk")
    payload = json.loads(raw.decode("utf-8"))
    # 东财接口已请求 f124；源端若省略该列，不能把本地请求时刻当成行情时间。
    if "push2.eastmoney.com/api/qt/clist/" in url and isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("diff"), list):
            for row in data["diff"]:
                if isinstance(row, dict):
                    row.setdefault("f124", None)
    return payload


def _safe_num(val: Any) -> float | None:
    if val in (None, "", "-", "--"):
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def _normalize_row(raw: dict[str, Any], scope: str) -> dict[str, Any] | None:
    code = normalize_code(str(raw.get("f12") or ""))
    if len(code) != 6 or not code.isdigit():
        return None
    if scope == "ashare" and not code.startswith(("00", "30", "60", "68")):
        return None
    name = str(raw.get("f14") or code).strip()
    price = _safe_num(raw.get("f2"))
    pct = _safe_num(raw.get("f3"))
    vol = _safe_num(raw.get("f5"))
    amount = _safe_num(raw.get("f6"))
    turnover = _safe_num(raw.get("f8"))
    pe_dyn = _safe_num(raw.get("f9"))
    pb = _safe_num(raw.get("f23"))
    etf_flag = (scope == "etf") or is_etf_code(code)
    return {
        "code": code,
        "name": name,
        "is_etf": etf_flag,
        "price": round(price, 3 if etf_flag else 2) if (price is not None and price > 0) else 0.0,
        "pct": round(pct, 2) if pct is not None else None,
        "volume": vol if vol is not None else None,
        "amount": amount if amount is not None else 0.0,
        "turnover": round(turnover, 2) if turnover is not None else None,
        "pe_dyn": round(pe_dyn, 2) if pe_dyn is not None else None,
        "industry": raw.get("f100") if raw.get("f100") not in ("-","--") else None,
        "net": _safe_num(raw.get("f62")),
        "pb": round(pb, 2) if pb is not None else None,
    }


def _cache_current(meta, now):
    # TTL 内也不能把今早取得的昨收价格带进开盘后的新一轮筛选。
    finished = meta.get("finished_at") or ""
    if not meta.get("complete") or finished[:10] != now.date().isoformat():
        return False
    try:
        if now.strftime("%H:%M") >= "09:30" and finished[11:16] < "09:30":
            return False
        return not meta.get("price_dates") or meta["price_dates"] == [expected_day(now)]
    except ValueError:
        return False


def _confirm_closed(old, new, now):
    """仅同日收盘后只变更秒戳的腾讯报价可复核。复核读取独立分时，保留两个原戳。"""
    if (new.get("source") != "tencent_quote" or new.get("suspended") or not new.get("volume")
            or not new.get("amount") or dict(old, market_time=new["market_time"]) != new):
        return
    before, after = (datetime.fromisoformat(item["market_time"]) for item in (old, new))
    day = new["price_date"]
    if (day != str(before.date()) or day != str(after.date()) or day != str(now.date())
            or before > now.replace(tzinfo=None) or after.hour < 16
            or not 0 < (before-after).total_seconds() <= 60):
        return
    symbol = new["exchange"] + new["code"]
    data = _http_get_json("https://ifzq.gtimg.cn/appstock/app/minute/query?code="+symbol, timeout=4)["data"][symbol]
    close = [v for v in data["data"]["data"] if v.startswith("1500 ")]
    if len(close)!=1:
        return
    end, price, volume, amount = close[0].split()[:4]
    # 比较原始量，腾讯科创板分时与报价均为股，其他沪深股票通常为手。
    if (end == "1500" and data["data"]["date"] == day.replace("-", "")
            and data["qt"][symbol][2] == new["code"] and float(price) == new["price"]
            and float(volume) == new["volume"] and abs(float(amount)-new["amount"]) <= 0.01):
        return dict(previous=old["market_time"], current=new["market_time"],
                    verified_at=day+" 15:00", source="腾讯收盘分时", price=float(price),
                    raw_volume=float(volume), amount=float(amount))


def _recheck_batch(cached, rows, now):
    checks = {}
    previous = {r["code"]:r for r in cached[0]["rows"]}
    candidates = [(previous[i["code"]], i) for i in rows if i["code"] in previous
                  and i.get("market_time") and i["market_time"] < (previous[i["code"]].get("market_time") or "")]
    if len(candidates) > 12:
        return checks
    for old, new in candidates:
        try:
            proof = _confirm_closed(old, new, now)
            if proof:
                checks[new["code"]] = (old, proof)
        except (OSError, http.client.HTTPException, KeyError, IndexError, TypeError, ValueError) as exc:
            if getattr(exc,"code",0) in (401,403,429):
                break
    return checks


def fetch_market_snapshot(
    db: Database,
    *,
    scope: str = "ashare",
    force_refresh: bool = False,
    page_size: int = 100,
    max_pages: int = 80,
    ttl_sec: int = 1800,
) -> dict[str, Any]:
    """分页拉取全市场快照；仅完整批次才会写入并覆盖 complete 缓存。"""
    sc = "etf" if str(scope or "ashare").lower() == "etf" else "ashare"
    ck_complete = _COMPLETE_KEY.format(scope=sc)
    ck_attempt = _LAST_ATTEMPT_KEY.format(scope=sc)
    cached = db.get_kline_cache(ck_complete)
    started = now_cn()
    attempt=db.get_kline_cache(ck_attempt)
    if (cached and not force_refresh and 0 <= time.time()-cached[1] < ttl_sec
            and _cache_current(cached[0].get("meta", {}), started)):
        payload = dict(cached[0])
        payload["from_cache"] = True
        if attempt and not attempt[0].get("complete"):
            payload.update(using_last_complete=True,latest_attempt=attempt[0],error="最近批次不完整，保留上次快照仅供回看")
        return payload

    fs = _SCOPE_FS[sc]
    ps = max(20, min(100, int(page_size)))
    batch_id = f"snap_{sc}_{now_cn().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    batch_seq = time.time_ns()
    started_at = started.strftime("%Y-%m-%d %H:%M:%S")
    duplicates = set()
    seen = set()
    dates = set()
    rows_by_code: dict[str, dict[str, Any]] = {}
    declared_total = 0
    raw_count = 0
    duplicate_count = 0
    excluded_scope_count = 0
    invalid_count = 0
    pages_expected = 1
    pages_fetched = 0
    retries = 0
    error_msg = ""

    try:
        page = 1
        while page <= pages_expected:
            if page > max_pages:
                error_msg = f"分页数超过上限（{pages_expected} > {max_pages}），已拒绝覆盖完整快照"
                break
            url = (
                "https://push2.eastmoney.com/api/qt/clist/get"
                f"?pn={page}&pz={ps}&po=0&np=1&ut=bd1d9ddb04089700cf9c27f6f7426281"
                f"&fltt=2&invt=2&fid=f12&fs={urllib.parse.quote(fs)}"
                "&fields=f2,f3,f5,f6,f8,f9,f12,f14,f23,f124,f62,f100"
            )
            try:
                payload = _http_get_json(url, timeout=8)
            except (ConnectionError, TimeoutError, http.client.HTTPException):
                # 同页最多补拉一次，每批最多两次，不混入上一轮结果。
                if retries >= 2:
                    raise
                retries += 1
                time.sleep(0.4 * retries)
                payload = _http_get_json(url, timeout=8)
            if not isinstance(payload, dict):
                error_msg = f"第 {page} 页响应非 JSON 对象"
                break
            data = payload.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("diff"), list):
                error_msg = f"第 {page} 页缺少 data.diff 列表"
                break
            if page == 1:
                declared_total = int(data.get("total") or 0)
                if declared_total <= 0:
                    error_msg = "接口声明 total<=0，视为异常空快照"
                    break
                pages_expected = max(1, math.ceil(declared_total / float(ps)))
            else:
                page_total = int(data.get("total") or 0)
                if page_total != declared_total:
                    error_msg = f"第 {page} 页总数漂移（{page_total} != {declared_total}），拒绝覆盖完整快照"
                    break
            diff = data["diff"]
            if not diff:
                error_msg = f"第 {page}/{pages_expected} 页返回空列表，批次不完整"
                break
            raw_count += len(diff)
            if len(diff) != min(ps, declared_total - (page-1)*ps):
                error_msg = f"第 {page} 页行数异常"
            for raw in diff:
                if not isinstance(raw, dict):
                    invalid_count += 1
                    continue
                raw_code = str(raw.get("f12") or "").strip()
                if len(raw_code) != 6 or not raw_code.isdigit():
                    invalid_count += 1
                    continue
                if raw_code in seen:
                    duplicates.add(raw_code)
                    duplicate_count += 1
                    continue
                seen.add(raw_code)
                norm = _normalize_row(raw, sc)
                if not norm:
                    if normalize_code(str(raw.get("f12") or "")):
                        excluded_scope_count += 1
                    else:
                        invalid_count += 1
                    continue
                stamp = ""
                if "f124" in raw:
                    try:
                        if int(raw["f124"]) <= 0:
                            raise ValueError
                        stamp = datetime.fromtimestamp(int(raw["f124"]), timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
                        dates.add(stamp[:10])
                    except (ValueError, TypeError, OverflowError, OSError):
                        invalid_count += 1
                        continue
                if norm["price"] <= 0:
                    invalid_count += 1
                    continue
                norm.update(market_time=stamp, price_date=stamp[:10], source="eastmoney_clist",
                            currency="CNY", price_unit="元", volume_unit="手", adjust="none")
                rows_by_code[norm["code"]] = norm
            pages_fetched = page
            page += 1
    except Exception as exc:
        error_msg = f"分页拉取失败（第 {pages_fetched + 1} 页）：{type(exc).__name__}"

    finished = now_cn()
    finished_at = finished.strftime("%Y-%m-%d %H:%M:%S")
    if started_at[:10] != finished_at[:10]:
        error_msg = "快照跨日，拒绝替换"
    if dates:
        try:
            if (dates != {expected_day(finished)}
                    or any(not r["market_time"] or r["market_time"] > finished_at for r in rows_by_code.values())):
                error_msg = "快照时点异常或日期不一致，拒绝替换"
        except ValueError as exc:
            error_msg = str(exc)
    unique_count = len(rows_by_code)
    complete = (
        (not error_msg)
        and (pages_fetched == pages_expected)
        and (raw_count == declared_total)
        and (invalid_count == 0)
        and (duplicate_count == 0)
        and (unique_count > 0)
    )
    if not complete and not error_msg:
        if duplicate_count > 0:
            error_msg = f"快照存在重复代码 {duplicate_count} 条，批次降级为不完整"
        elif raw_count < declared_total:
            error_msg = f"快照实收行数不足：{raw_count}/{declared_total}，拒绝覆盖完整快照"
        else:
            error_msg = "快照批次完整性校验未通过"

    batch_meta = {
        "batch_id": batch_id, "sequence": batch_seq, "price_dates": sorted(dates),
        "priced_count": sum(bool(row["market_time"] and row["price"]) for row in rows_by_code.values()),
        "coverage_pct": round(100*unique_count/declared_total, 2) if declared_total else None,
        "scope": sc,
        "scope_label": "场内ETF" if sc == "etf" else "沪深A股（不含北交所）",
        "started_at": started_at,
        "finished_at": finished_at,
        "declared_total": declared_total,
        "raw_count": raw_count,
        "duplicate_count": duplicate_count, "duplicate_codes": sorted(duplicates),
        "excluded_scope_count": excluded_scope_count,
        "invalid_count": invalid_count,
        "unique_count": unique_count,
        "pages_fetched": pages_fetched,
        "retries": retries,
        "pages_expected": pages_expected,
        "complete": complete,
        "source": "eastmoney_clist",
        "error": error_msg,
    }
    rows = list(rows_by_code.values())
    if error_msg and max_pages >= pages_expected and max_pages > 0 and started_at[:10]==finished_at[:10]:
        # 包括中途掉线、空页和无效报价。整批独立重取，主源片段绝不拼入备用结果。
        batch_meta["primary_pages"]=pages_fetched
        batch_meta["primary_invalid"]=invalid_count
        try:
            backup, rows = fetch_backup(sc, started, _http_get_json, now_cn)
        except Exception as exc:
            # 上游返回非预期格式或连接提前中断，仍需持久化本轮失败，保护上一完整批次。
            backup, rows = dict(source=BACKUP_SOURCE, complete=False, error=f"备用源异常（{type(exc).__name__}）"), []
        batch_meta.update(backup, primary_error=error_msg, primary_retries=retries,
                          finished_at=now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        if batch_meta["complete"] and not _cache_current(batch_meta, now_cn()):
            batch_meta.update(complete=False, error="行情批次跨越交易日或开盘，请刷新")
        complete = batch_meta["complete"]
        error_msg = batch_meta["error"]
    checks = _recheck_batch(cached, rows, now_cn()) if complete and cached else {}
    with db.transaction(immediate=True):
        latest = db.get_kline_cache(ck_attempt)
        cached = db.get_kline_cache(ck_complete)
        if latest and latest[0].get("sequence", 0) > batch_seq:
            batch_meta.update(complete=False, error="较新批次已结束，忽略乱序响应")
            db.record_review("snapshot", sc, batch_meta)
            return dict(ok=False, meta=batch_meta, rows=[], error=batch_meta["error"])
        if complete and cached:
            previous={r["code"]:r for r in cached[0]["rows"]}
            conflicts={}
            for item in rows:
                old=previous.get(item["code"])
                if not old or not item.get("market_time") or not old.get("market_time"):
                    continue
                if (item["market_time"]<old["market_time"] or
                        item["market_time"]==old["market_time"] and item["price"]!=old["price"]):
                    check=checks.get(item["code"])
                    if check and check[0]==old:
                        batch_meta.setdefault("confirmed_closes",{})[item["code"]]=check[1]
                    else:
                        conflicts[item["code"]]=[old,item]
            if conflicts:
                complete=False
                error_msg="报价时间倒退或同刻冲突，暂停使用"
                batch_meta.update(complete=False,conflicts=conflicts,error=error_msg)
        if complete and not _cache_current(batch_meta, now_cn()):
            error_msg="行情核验期间跨越交易日或开盘，请刷新"
            complete=False
            batch_meta.update(complete=False,error=error_msg)
        db.set_kline_cache(ck_attempt, batch_meta)
        db.record_review("snapshot", sc, batch_meta)
        if complete:
            result = dict(ok=True, from_cache=False, using_last_complete=False,
                          meta=batch_meta, rows=rows)
            db.set_kline_cache(ck_complete, result)
    if complete:
        record_data_capability(
            "market_snapshot",
            status="ready" if batch_meta["priced_count"] == len(rows) else "degraded",
            source=batch_meta["source"],
            effective_date=", ".join(batch_meta["price_dates"]),
            ok_count=batch_meta["priced_count"],
            fail_count=len(rows)-batch_meta["priced_count"],
            detail=(f"{sc} 有价且有源时间 {batch_meta['priced_count']}/{len(rows)} 条"
                    f"（{batch_meta['pages_fetched']}/{batch_meta['pages_expected']} 批）"),
        )
        return result

    # 失败/不完整绝不覆盖上次完整快照！
    last_complete_meta = cached[0].get("meta") if (cached and isinstance(cached[0], dict)) else None
    record_data_capability(
        "market_snapshot",
        status="degraded" if last_complete_meta else "unavailable",
        source=batch_meta["source"],
        effective_date=", ".join((last_complete_meta or {}).get("price_dates") or []),
        ok_count=0,
        fail_count=1,
        detail=error_msg or "快照批次不完整，已保留上次完整快照",
    )
    return {
        "ok": False,
        "from_cache": False,
        "using_last_complete": False,
        "meta": batch_meta,
        "last_complete_meta": last_complete_meta,
        "rows": [],
        "error": error_msg or "快照批次不完整，已保留上次完整快照",
    }


def filter_market_snapshot(
    rows: list[dict[str, Any]],
    *,
    max_budget: float = 0.0,
    exclude_st: bool = True,
    suspended_codes: set[str] | list[str] | None = None,
    min_amount: float = 10000000.0,
    max_pct: float = 6.0,
    min_pct: float = -5.0,
    limit: int = 30,
    risk_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """分层筛选全市场快照：逐项统计排除原因，绝不静默丢弃。"""
    susp_set = {normalize_code(c) for c in (suspended_codes or []) if normalize_code(c)}
    excluded = {
        "invalid_price": 0,
        "out_of_scope": 0,
        "st_or_delist": 0,
        "suspended": 0,
        "zero_volume": 0,
        "low_liquidity": 0,
        "extreme_move": 0,
        "unaffordable": 0,
    }
    passed: list[dict[str, Any]] = []
    budget = max(0.0, float(max_budget or 0.0))

    for raw in rows:
        code = normalize_code(str(raw.get("code") or ""))
        name = str(raw.get("name") or code)
        price = float(raw.get("price") or 0.0)
        etf_flag = bool(raw.get("is_etf"))
        if price <= 0:
            excluded["invalid_price"] += 1
            continue
        if raw.get("instrument") == "cdr" or code.startswith("689"):
            excluded["out_of_scope"] += 1
            continue
        if code in susp_set or raw.get("suspended"):
            excluded["suspended"] += 1
            continue
        if exclude_st and ("ST" in name.upper() or "退" in name):
            excluded["st_or_delist"] += 1
            continue
        vol = raw.get("volume")
        if vol is None or float(vol) <= 0:
            excluded["zero_volume"] += 1
            continue
        amt = float(raw.get("amount") or 0.0)
        if min_amount > 0 and amt < min_amount:
            excluded["low_liquidity"] += 1
            continue
        pct = raw.get("pct")
        if pct is not None and (float(pct) > max_pct or float(pct) < min_pct):
            excluded["extreme_move"] += 1
            continue
        lot_cost = calc_min_lot_cost(price, etf_flag, risk_cfg=risk_cfg)
        if budget > 0 and lot_cost > budget:
            excluded["unaffordable"] += 1
            continue
        passed.append(
            {
                **raw,
                "min_lot_cost": lot_cost,
                "affordable_lots": int(budget // lot_cost) if (budget > 0 and lot_cost > 0) else None,
            }
        )

    # 优先高流动性 + 温和上涨（靠近 1%~2.5% 区间）
    passed.sort(
        key=lambda x: (
            -(float(x.get("amount") or 0.0)),
            abs(float(x.get("pct") or 0.0) - 1.5),
            str(x.get("code") or ""),
        )
    )
    return {
        "input_count": len(rows),
        "passed_count": len(passed),
        "excluded": excluded,
        "items": passed[: max(1, int(limit))],
    }


def get_layered_market_screener(
    ctx: Any,
    *,
    scope: str = "ashare",
    max_budget: float | None = None,
    force_refresh: bool = False,
    limit: int = 30,
) -> dict[str, Any]:
    """组合调用全市场完整快照 + 当日停复牌列表 + 分层过滤（只读研究接口）。"""
    risk_cfg = ctx.db.get_risk_config()
    budget = float(risk_cfg.get("usable_budget") or 0.0) if max_budget is None else max(0.0, float(max_budget))
    snap = fetch_market_snapshot(ctx.db, scope=scope, force_refresh=force_refresh)
    try:
        susp = fetch_suspension_list(ctx.db) if snap.get("ok") else {"ok": False, "error": "快照不完整"}
    except (OSError, http.client.HTTPException, ValueError) as exc:
        susp = {"ok": False, "error": f"停复牌接口异常（{type(exc).__name__}）"}
    susp_codes = susp.get("codes") or []
    susp_note = (
        f"已结合当日停复牌核验（{len(susp_codes)} 只停牌）"
        if susp.get("ok")
        else f"停复牌状态未知：{susp.get('error') or '接口异常'}"
    )
    if not snap.get("ok") or snap.get("using_last_complete"):
        return {
            "ok": False,
            "scope": snap["meta"]["scope"],
            "meta": snap["meta"],
            "last_complete_meta": snap.get("last_complete_meta"),
            "suspension_ok": bool(susp.get("ok")),
            "suspension_note": susp_note,
            "error": snap.get("error") or "全市场快照拉取失败",
            "items": [],
            "excluded": {},
        }
    filtered = filter_market_snapshot(
        snap["rows"],
        max_budget=budget,
        exclude_st=True,
        suspended_codes=susp_codes if susp.get("ok") else None,
        min_amount=(5000000.0 if snap["meta"]["scope"] == "etf" else 20000000.0),
        limit=limit,
        risk_cfg=risk_cfg,
    )
    return {
        "ok": True,
        "scope": snap["meta"]["scope"],
        "budget_yuan": budget,
        "from_cache": bool(snap.get("from_cache")),
        "meta": snap["meta"],
        "suspension_ok": bool(susp.get("ok")),
        "suspension_note": susp_note,
        **filtered,
        "disclaimer": "全市场快照分层初筛结果仅供研究与人工核对，不包含技术面/公告深挖，绝不自动下单。",
    }


# 新手问句只使用可从完整快照逐条核对的字段，自由问句仍可使用原来的外部查询。
PRESETS = {
    "A股价格低于10元，成交额至少1亿元": ("ashare", 10, -5, 6),
    "A股涨幅0到3%，成交额至少1亿元": ("ashare", None, 0, 3),
    "ETF涨跌幅在正负2%内，成交额至少1亿元": ("etf", None, -2, 2),
    "ETF价格低于3元，成交额至少1亿元": ("etf", 3, -5, 6),
}


def preset_search(db, keyword):
    scope, price, low, high = PRESETS[keyword]
    snap = fetch_market_snapshot(db, scope=scope)
    retried = not snap["ok"] or bool(snap.get("using_last_complete"))
    if retried:
        # 整批重新取数，不拼接两次响应。并发请求已经完成的有效快照也可复用。
        time.sleep(1)
        snap = fetch_market_snapshot(db, scope=scope)
        if not snap["ok"] or snap.get("using_last_complete"):
            label = "场内 ETF" if scope == "etf" else "沪深 A 股"
            reason = snap.get("error") or "行情批次未通过完整性校验"
            message = f"{label} 行情重试后仍不完整，未返回候选。{reason}。请稍后重试。"
            return dict(ok=False, message=message, error=message, items=[])
    rows = [r for r in snap["rows"] if r.get("pct") is not None and (not price or r["price"] < price)]
    result = filter_market_snapshot(rows, min_amount=1e8, min_pct=low, max_pct=high,
                                    limit=len(rows), risk_cfg=db.get_risk_config())
    return dict(ok=True, items=result["items"], total=result["passed_count"], source=snap["meta"]["source"],
                source_label=("重试后取得完整快照" if retried else "完整快照") + " · 本地逐条筛选",
                fetched_at=snap["meta"]["finished_at"])
