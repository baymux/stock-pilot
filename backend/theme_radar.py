# -*- coding: utf-8 -*-
from __future__ import annotations

"""趋势题材雷达引擎（v6.3.0）。

纯基于本地已有免费数据源聚合计算：
  1. 近 5 个交易日涨停池缓存（radar:pool:YYYY-MM-DD）— 统计当日涨停、5日上榜天数、连板高度、核心龙头
  2. 东方财富板块资金流与成分股（fund_flow）— 补充板块净流入、涨跌幅与核心成分股
  3. 热门炒作题材事件（hot_center）— 补充题材热度、催化标题与领涨股
  4. 腾讯实时批量行情与日 K（market）— 计算主线个股梯队、近 5 日涨幅、20 日位置与等权参考指数日/周/月 K
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
import threading
import time
from typing import Any

from . import calendar_cn as cal, fund_flow, hot_center, market, radar
from .config import normalize_code
from .db import Database

_CACHE_LOCK = threading.Lock()
_RADAR_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_DETAIL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_KLINE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

RADAR_TTL = 120.0
DETAIL_TTL = 300.0
KLINE_TTL = 180.0

_NOISE_EXTRA = frozenset({
    "融资融券", "深股通", "沪股通", "转融券标的", "富时罗素", "标普道琼斯", "标普概念",
    "MSCI中国", "昨日涨停", "昨日连板", "昨日首板", "昨日触板", "昨日涨停_含一字",
    "昨日连板_含一字", "百元股", "高股息", "央国企改革", "国企改革", "破净股", "低价股",
    "ST股", "ST板块", "微盘股", "中证500", "沪深300_", "上证180_", "深证100R", "创业板综",
    "创业成份", "科创50", "HS300_", "AH股", "B股", "CDR", "含可转债", "含B股", "含H股",
    "股权激励", "预盈预增", "预亏预减", "机构重仓", "基金重仓", "社保重仓", "证金持股",
    "北向资金", "QFII重仓", "养老金", "长江三角", "珠江三角", "粤港自贸", "上海板块",
    "浙江板块", "广东板块", "江苏板块", "北京板块", "深圳特区", "西部大开发", "东北振兴",
    "注册制次新股", "次新股", "新股与次新股", "送转预期", "高送转", "举牌", "回购增持再贷款概念",
    "标准普尔", "道琼斯", "央视50_", "内贸流通", "中特估", "低市盈率", "高市盈率",
    "百日新高", "茅指数", "宁组合", "核心资产", "创新基金", "大盘股", "小盘股", "中盘股",
})


def clear_theme_radar_cache() -> None:
    with _CACHE_LOCK:
        _RADAR_CACHE.clear()
        _DETAIL_CACHE.clear()
        _KLINE_CACHE.clear()


def _is_noise_theme(name: str) -> bool:
    nm = str(name or "").strip()
    if not nm or len(nm) <= 1:
        return True
    if nm in _NOISE_EXTRA:
        return True
    if nm.endswith("_") or nm.startswith("昨日") or "重仓" in nm or "板块" == nm:
        return True
    try:
        if fund_flow.is_noise_concept(nm):
            return True
    except Exception:
        pass
    return False


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return default if f != f else f
    except (TypeError, ValueError):
        return default


def _board_regime(code: str) -> str:
    c = normalize_code(code)
    if c.startswith(("300", "301", "688", "689")):
        return "20cm"
    if c.startswith(("8", "4", "92")):
        return "30cm"
    return "10cm"


def _unpack_pool_rows(raw_obj: Any) -> list[dict[str, Any]]:
    if isinstance(raw_obj, list):
        return [r for r in raw_obj if isinstance(r, dict)]
    if isinstance(raw_obj, dict):
        if isinstance(raw_obj.get("value"), dict) and isinstance(raw_obj["value"].get("rows"), list):
            return [r for r in raw_obj["value"]["rows"] if isinstance(r, dict)]
        if isinstance(raw_obj.get("value"), list):
            return [r for r in raw_obj["value"] if isinstance(r, dict)]
        if isinstance(raw_obj.get("rows"), list):
            return [r for r in raw_obj["rows"] if isinstance(r, dict)]
    return []


def _load_recent_radar_pools(db: Database, *, days: int = 5, allow_live: bool = True) -> list[tuple[str, list[dict[str, Any]]]]:
    out: list[tuple[str, list[dict[str, Any]]]] = []
    try:
        lock = getattr(db, "_lock", None)
        if lock is not None:
            with lock:
                cur = db._conn.execute(
                    "SELECT key, value FROM kv_settings WHERE key LIKE 'radar:pool:%' ORDER BY key DESC LIMIT ?",
                    (max(days * 2, 10),),
                )
                rows = cur.fetchall()
        else:
            cur = db._conn.execute(
                "SELECT key, value FROM kv_settings WHERE key LIKE 'radar:pool:%' ORDER BY key DESC LIMIT ?",
                (max(days * 2, 10),),
            )
            rows = cur.fetchall()
    except Exception:
        rows = []
    for k, v in rows:
        day_s = str(k).replace("radar:pool:", "", 1).strip()
        try:
            obj = json.loads(v) if isinstance(v, str) else v
        except Exception:
            continue
        items = _unpack_pool_rows(obj)
        if items:
            out.append((day_s, items))
        if len(out) >= days:
            break

    if not out and allow_live:
        try:
            td = radar.trade_day(cal.now_cn())
            if td:
                live = radar.pool(db, td)
                items = _unpack_pool_rows(live)
                if items:
                    out.append((td, items))
        except Exception:
            pass
    return out


def _classify_stage(score_1d: int, days_on_list: int, today_lu: int, board_pct: float, max_height: int) -> tuple[str, str]:
    if score_1d >= 74 and (today_lu >= 3 or max_height >= 3 or board_pct >= 2.5):
        return "主升", "hot"
    if today_lu >= 2 and days_on_list >= 2 and board_pct >= 0.5:
        return "扩散", "up"
    if today_lu >= 1 and days_on_list <= 2 and board_pct >= 0.0:
        return "启动", "launch"
    if (board_pct <= -1.2 and today_lu <= 1) or (today_lu == 0 and days_on_list >= 2 and board_pct < 0.5):
        return "退潮", "fade"
    return "分歧", "split"


def _compute_scores(
    *,
    today_lu: int,
    count_5d: int,
    days_on_list: int,
    max_height: int,
    board_pct: float,
    net_inflow_yi: float,
    event_heat: float,
) -> tuple[int, int]:
    s1 = 22.0
    s1 += min(28.0, today_lu * 6.5)
    s1 += min(16.0, max_height * 4.0)
    s1 += max(-12.0, min(16.0, board_pct * 3.8))
    if net_inflow_yi > 0:
        s1 += min(14.0, net_inflow_yi * 1.1)
    elif net_inflow_yi < 0:
        s1 += max(-10.0, net_inflow_yi * 0.7)
    if event_heat > 0:
        s1 += min(12.0, (event_heat / 200000.0) * 10.0)
    score_1d = int(round(max(12.0, min(98.0, s1))))

    s5 = 16.0
    s5 += min(30.0, days_on_list * 7.5)
    s5 += min(22.0, count_5d * 2.1)
    s5 += min(12.0, max_height * 3.0)
    s5 += score_1d * 0.30
    score_5d = int(round(max(12.0, min(98.0, s5))))
    return score_1d, score_5d


def _match_board(name: str, board_map: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if name in board_map:
        return board_map[name]
    for bname, info in board_map.items():
        if len(name) >= 2 and len(bname) >= 2 and (name in bname or bname in name):
            return info
    return None


def build_theme_radar(
    db: Database,
    *,
    sort_by: str = "1d",
    refresh: bool = False,
    limit: int = 18,
    allow_live: bool = True,
) -> dict[str, Any]:
    sort_key = "5d" if str(sort_by or "") == "5d" else "1d"
    cache_key = f"{sort_key}:{limit}:{'live' if allow_live else 'cache'}"
    now_ts = time.time()
    if allow_live and not refresh:
        with _CACHE_LOCK:
            hit = _RADAR_CACHE.get(cache_key)
            if hit and (now_ts - hit[0]) < RADAR_TTL:
                return hit[1]

    pools = _load_recent_radar_pools(db, days=5, allow_live=allow_live)
    pool_ok = bool(pools)
    snapshot_date = pools[0][0] if pools else str(cal.now_cn().date())

    ff_ok = False
    board_map: dict[str, dict[str, Any]] = {}
    if allow_live:
        try:
            ff = fund_flow.get_fund_flow_overview(db, refresh=refresh)
            if ff.get("ok"):
                ff_ok = True
                for kind_k in ("concept", "industry"):
                    bucket = ff.get(kind_k) or {}
                    for it in (bucket.get("items") or []):
                        bname = str(it.get("name") or "").strip()
                        if not bname or it.get("is_noise") or _is_noise_theme(bname):
                            continue
                        net_yi = round(_to_float(it.get("net_inflow")) / 1e8, 2)
                        board_map.setdefault(
                            bname,
                            dict(
                                bk_code=str(it.get("code") or ""),
                                kind="概念" if kind_k == "concept" else "行业",
                                name=bname,
                                net_inflow_yi=net_yi,
                                board_pct=round(_to_float(it.get("change_pct")), 2),
                            ),
                        )
        except Exception:
            ff_ok = False

    ce_ok = False
    events_list: list[dict[str, Any]] = []
    if allow_live:
        try:
            ce = hot_center.fetch_concept_events(refresh=refresh)
            if ce.get("ok"):
                ce_ok = True
                for d in (ce.get("days") or [])[:2]:
                    for ev in (d.get("events") or []):
                        events_list.append(ev)
        except Exception:
            ce_ok = False

    themes_acc: dict[str, dict[str, Any]] = {}

    def _ensure(name: str, kind_hint: str = "概念") -> dict[str, Any]:
        if name not in themes_acc:
            themes_acc[name] = dict(
                name=name,
                kind=kind_hint,
                bk_code="",
                today_limit_up=0,
                count_5d=0,
                days_set=set(),
                max_height=0,
                net_inflow_yi=0.0,
                board_pct=0.0,
                event_heat=0.0,
                catalysts=[],
                stocks_map={},
            )
        return themes_acc[name]

    # 1. 近 5 日涨停池汇总
    for idx_d, (day_s, rows) in enumerate(pools):
        is_latest = idx_d == 0
        for row in rows:
            code = normalize_code(str(row.get("code") or ""))
            sname = str(row.get("name") or code).strip()
            height = int(_to_float(row.get("height"), 1.0))
            pattern = str(row.get("pattern") or (f"{height}连板" if height >= 2 else "首板"))
            concepts = [str(x).strip() for x in (row.get("concepts") or []) if str(x).strip()]
            ind = str(row.get("industry") or "").strip()
            labels: list[tuple[str, str]] = [(c, "概念") for c in concepts]
            if ind:
                labels.append((ind, "行业"))
            seen_lbl: set[str] = set()
            for lbl, kh in labels:
                if lbl in seen_lbl or _is_noise_theme(lbl):
                    continue
                seen_lbl.add(lbl)
                rec = _ensure(lbl, kh)
                rec["count_5d"] += 1
                rec["days_set"].add(day_s)
                if is_latest:
                    rec["today_limit_up"] += 1
                if height > rec["max_height"]:
                    rec["max_height"] = height
                if code:
                    prev = rec["stocks_map"].get(code)
                    if not prev or height > prev["height"] or (is_latest and not prev["is_today"]):
                        rec["stocks_map"][code] = dict(
                            code=code,
                            name=sname,
                            height=height,
                            pattern=pattern,
                            time=str(row.get("time") or ""),
                            opens=int(_to_float(row.get("opens"), 0)),
                            is_today=is_latest,
                        )

    # 2. 注入热门炒作题材事件
    for ev in events_list:
        heat = _to_float(ev.get("heat"))
        title = str(ev.get("title") or "").strip()
        ev_names = [str(ev.get("direction") or "").strip()]
        for th in (ev.get("themes") or []):
            ev_names.append(str(th.get("name") or "").strip())
        for tname in dict.fromkeys(x for x in ev_names if x and not _is_noise_theme(x)):
            rec = _ensure(tname, "题材")
            rec["event_heat"] = max(rec["event_heat"], heat)
            if title and title not in rec["catalysts"] and len(rec["catalysts"]) < 2:
                rec["catalysts"].append(title)
            for ld in (ev.get("leaders") or []):
                lc = normalize_code(str(ld.get("code") or ""))
                if not lc:
                    continue
                if lc not in rec["stocks_map"]:
                    rec["stocks_map"][lc] = dict(
                        code=lc,
                        name=str(ld.get("name") or lc),
                        height=1 if "板" in str(ld.get("board_tag") or "") else 0,
                        pattern=str(ld.get("board_tag") or ""),
                        time="",
                        opens=0,
                        is_today=True,
                        pct_hint=_to_float(ld.get("change_pct")),
                    )

    # 3. 融合板块资金流与补入高净流入主线
    for name, rec in themes_acc.items():
        b = _match_board(name, board_map)
        if b:
            rec["bk_code"] = b["bk_code"]
            rec["net_inflow_yi"] = b["net_inflow_yi"]
            rec["board_pct"] = b["board_pct"]
            if rec["kind"] == "题材":
                rec["kind"] = b["kind"]

    if board_map:
        top_inflow = sorted(board_map.values(), key=lambda x: x["net_inflow_yi"], reverse=True)[:10]
        for b in top_inflow:
            if b["name"] in themes_acc or b["net_inflow_yi"] <= 0:
                continue
            rec = _ensure(b["name"], b["kind"])
            rec["bk_code"] = b["bk_code"]
            rec["net_inflow_yi"] = b["net_inflow_yi"]
            rec["board_pct"] = b["board_pct"]

    items: list[dict[str, Any]] = []
    for name, rec in themes_acc.items():
        days_cnt = len(rec["days_set"])
        s1, s5 = _compute_scores(
            today_lu=rec["today_limit_up"],
            count_5d=rec["count_5d"],
            days_on_list=days_cnt,
            max_height=rec["max_height"],
            board_pct=rec["board_pct"],
            net_inflow_yi=rec["net_inflow_yi"],
            event_heat=rec["event_heat"],
        )
        stage, stage_tone = _classify_stage(s1, days_cnt, rec["today_limit_up"], rec["board_pct"], rec["max_height"])
        leaders = sorted(
            rec["stocks_map"].values(),
            key=lambda x: (-int(bool(x.get("is_today"))), -int(x.get("height", 0)), -_to_float(x.get("pct_hint")), str(x.get("time") or "99:99:99")),
        )[:6]
        lead_names = [x["name"] for x in leaders[:5]]
        items.append(dict(
            name=name,
            kind=rec["kind"],
            bk_code=rec["bk_code"],
            score_1d=s1,
            score_5d=s5,
            display_score=s5 if sort_key == "5d" else s1,
            stage=stage,
            stage_tone=stage_tone,
            today_limit_up=rec["today_limit_up"],
            count_5d=rec["count_5d"],
            days_on_list=days_cnt,
            max_height=rec["max_height"],
            net_inflow_yi=round(rec["net_inflow_yi"], 2),
            board_pct=round(rec["board_pct"], 2),
            event_heat=round(rec["event_heat"], 0),
            catalysts=rec["catalysts"],
            core_names=lead_names,
            leader_code=leaders[0]["code"] if leaders else "",
            leader_name=leaders[0]["name"] if leaders else "",
            leaders=[dict(code=x["code"], name=x["name"], height=x["height"], pattern=x["pattern"]) for x in leaders],
        ))

    items.sort(key=lambda x: (-x["display_score"], -x["today_limit_up"], -x["count_5d"], -x["net_inflow_yi"], x["name"]))
    top = items[:max(1, limit)]
    for i, it in enumerate(top, start=1):
        it["rank"] = i

    avg_heat = int(round(sum(x["display_score"] for x in top) / len(top))) if top else 0
    active_cnt = sum(1 for x in top if x["stage"] in ("主升", "扩散", "启动") or x["score_1d"] >= 55)
    sources = [
        dict(name="5日涨停梯队", ok=pool_ok),
        dict(name="板块资金流", ok=ff_ok),
        dict(name="热门炒作题材", ok=ce_ok),
    ]
    payload = dict(
        ok=True,
        sort_by=sort_key,
        snapshot_date=snapshot_date,
        updated_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        avg_heat=avg_heat,
        active_count=active_cnt,
        total_themes=len(items),
        sources_ok=sum(1 for s in sources if s["ok"]),
        sources_total=len(sources),
        sources=sources,
        themes=top,
    )
    if allow_live:
        with _CACHE_LOCK:
            _RADAR_CACHE[cache_key] = (now_ts, payload)
    return payload


def _normalize_bars(raw_bars: list[dict[str, Any]], limit: int = 60) -> list[dict[str, Any]]:
    out = []
    for b in raw_bars or []:
        t = str(b.get("time") or "").strip()
        op = _to_float(b.get("open"))
        hi = _to_float(b.get("high"))
        lo = _to_float(b.get("low"))
        cl = _to_float(b.get("close"))
        if not t or cl <= 0:
            continue
        if op <= 0:
            op = cl
        if hi <= 0:
            hi = max(op, cl)
        if lo <= 0:
            lo = min(op, cl)
        out.append(dict(
            time=t[:10],
            open=round(op, 3),
            high=round(hi, 3),
            low=round(lo, 3),
            close=round(cl, 3),
            volume=round(_to_float(b.get("volume")), 2),
        ))
    return out[-limit:] if limit > 0 else out


def _calc_bar_stats(bars: list[dict[str, Any]]) -> tuple[float, float]:
    if len(bars) < 2:
        return 0.0, 50.0
    last_c = bars[-1]["close"]
    base_5 = bars[-6]["close"] if len(bars) >= 6 else bars[0]["close"]
    ret_5d = round(((last_c - base_5) / base_5) * 100.0, 2) if base_5 > 0 else 0.0
    win20 = bars[-20:] if len(bars) >= 20 else bars
    lo20 = min(b["low"] for b in win20)
    hi20 = max(b["high"] for b in win20)
    pos_20d = round(((last_c - lo20) / (hi20 - lo20)) * 100.0, 1) if hi20 > lo20 else 50.0
    return ret_5d, max(0.0, min(100.0, pos_20d))


def _aggregate_ohlc(daily_bars: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    if not daily_bars:
        return []
    buckets: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for b in daily_bars:
        ds = str(b["time"])[:10]
        try:
            dt = date.fromisoformat(ds)
        except ValueError:
            continue
        if mode == "weekly":
            iso = dt.isocalendar()
            bk = f"{iso[0]}-W{iso[1]:02d}"
        else:
            bk = ds[:7]
        if bk not in buckets:
            buckets[bk] = []
            order.append(bk)
        buckets[bk].append(b)
    out = []
    for bk in order:
        grp = buckets[bk]
        out.append(dict(
            time=grp[-1]["time"],
            open=grp[0]["open"],
            high=max(x["high"] for x in grp),
            low=min(x["low"] for x in grp),
            close=grp[-1]["close"],
            volume=round(sum(x["volume"] for x in grp), 2),
        ))
    return out


def _synthesize_equal_weight_index(bar_map: dict[str, list[dict[str, Any]]], *, base_value: float = 1000.0) -> dict[str, Any]:
    series_list = [bars for bars in bar_map.values() if len(bars) >= 5]
    if not series_list:
        return dict(daily=[], weekly=[], monthly=[], base_value=base_value, latest_value=base_value, latest_pct=0.0, member_count=0)

    all_dates = sorted({b["time"] for bars in series_list for b in bars})[-60:]
    norm_maps: list[dict[str, dict[str, float]]] = []
    for bars in series_list:
        first_c = bars[0]["close"]
        for b in bars:
            if b["time"] in all_dates and b["close"] > 0:
                first_c = b["close"]
                break
        if first_c <= 0:
            continue
        m: dict[str, dict[str, float]] = {}
        factor = base_value / first_c
        for b in bars:
            m[b["time"]] = dict(
                open=b["open"] * factor,
                high=b["high"] * factor,
                low=b["low"] * factor,
                close=b["close"] * factor,
                volume=b["volume"],
            )
        norm_maps.append(m)

    if not norm_maps:
        return dict(daily=[], weekly=[], monthly=[], base_value=base_value, latest_value=base_value, latest_pct=0.0, member_count=0)

    daily: list[dict[str, Any]] = []
    last_known: list[float] = [base_value for _ in norm_maps]
    for d in all_dates:
        opens: list[float] = []
        highs: list[float] = []
        lows: list[float] = []
        closes: list[float] = []
        vol_sum = 0.0
        for i, m in enumerate(norm_maps):
            if d in m:
                pt = m[d]
                opens.append(pt["open"])
                highs.append(pt["high"])
                lows.append(pt["low"])
                closes.append(pt["close"])
                last_known[i] = pt["close"]
                vol_sum += pt["volume"]
            else:
                v = last_known[i]
                opens.append(v)
                highs.append(v)
                lows.append(v)
                closes.append(v)
        n = len(closes)
        op = round(sum(opens) / n, 2)
        cl = round(sum(closes) / n, 2)
        hi = round(max(sum(highs) / n, op, cl), 2)
        lo = round(min(sum(lows) / n, op, cl), 2)
        daily.append(dict(time=d, open=op, high=hi, low=lo, close=cl, volume=round(vol_sum, 2)))

    latest_v = daily[-1]["close"] if daily else base_value
    prev_v = daily[-2]["close"] if len(daily) >= 2 else base_value
    latest_pct = round(((latest_v - prev_v) / prev_v) * 100.0, 2) if prev_v > 0 else 0.0
    return dict(
        daily=daily,
        weekly=_aggregate_ohlc(daily, "weekly"),
        monthly=_aggregate_ohlc(daily, "monthly"),
        base_value=base_value,
        latest_value=latest_v,
        latest_pct=latest_pct,
        member_count=len(norm_maps),
    )


def _classify_stock_role_stage(height: int, rank_idx: int, pct: float, ret_5d: float, regime: str) -> tuple[str, str]:
    if height >= 2 or rank_idx == 0:
        role = f"{regime} | 高度龙头候选"
    elif rank_idx <= 2 or pct >= 7.0:
        role = f"{regime} | 先锋候选"
    elif rank_idx <= 5:
        role = f"{regime} | 中军核心"
    else:
        role = f"{regime} | 趋势跟随"

    if height >= 2 or pct >= 9.5:
        stage = "加速"
    elif ret_5d >= 12.0 or pct >= 4.0:
        stage = "主升"
    elif pct >= 0.8:
        stage = "启动"
    elif pct <= -3.0:
        stage = "回调"
    else:
        stage = "分歧"
    return role, stage


def build_theme_detail(db: Database, theme_name: str, *, refresh: bool = False) -> dict[str, Any]:
    name = str(theme_name or "").strip()
    if not name:
        return dict(ok=False, error="缺少题材名称")

    now_ts = time.time()
    if not refresh:
        with _CACHE_LOCK:
            hit = _DETAIL_CACHE.get(name)
            if hit and (now_ts - hit[0]) < DETAIL_TTL:
                return hit[1]

    radar_data = build_theme_radar(db, sort_by="1d", refresh=False, limit=1000, allow_live=True)
    meta = next((x for x in radar_data["themes"] if x["name"] == name), None)
    if meta is None:
        meta = dict(
            name=name, kind="概念", bk_code="", score_1d=50, score_5d=50, stage="分歧", stage_tone="split",
            today_limit_up=0, count_5d=0, days_on_list=0, max_height=0, net_inflow_yi=0.0, board_pct=0.0,
            catalysts=[], core_names=[], leaders=[],
        )

    cand_map: dict[str, dict[str, Any]] = {}
    for ld in (meta.get("leaders") or []):
        c = normalize_code(str(ld.get("code") or ""))
        if c:
            cand_map[c] = dict(
                code=c,
                name=str(ld.get("name") or c),
                height=int(_to_float(ld.get("height"), 0)),
                pattern=str(ld.get("pattern") or ""),
                net_inflow=0.0,
                change_pct_hint=0.0,
            )

    bk_code = str(meta.get("bk_code") or "").strip()
    if bk_code:
        try:
            cons = fund_flow.fetch_board_constituents(bk_code, limit=20)
            if cons.get("ok"):
                for it in (cons.get("items") or []):
                    c = normalize_code(str(it.get("code") or ""))
                    if not c:
                        continue
                    prev = cand_map.get(c)
                    if prev:
                        prev["net_inflow"] = _to_float(it.get("net_inflow"))
                        prev["change_pct_hint"] = _to_float(it.get("change_pct"))
                    else:
                        cand_map[c] = dict(
                            code=c,
                            name=str(it.get("name") or c),
                            height=0,
                            pattern="",
                            net_inflow=_to_float(it.get("net_inflow")),
                            change_pct_hint=_to_float(it.get("change_pct")),
                        )
        except Exception:
            pass

    codes = list(cand_map.keys())[:30]
    quotes: dict[str, dict[str, Any]] = {}
    if codes:
        try:
            quotes = market.fetch_tencent_batch_quotes(codes, timeout=6) or {}
        except Exception:
            quotes = {}

    # 初步排序选出前 8 只拉取日 K（用于梯队指标 + 等权参考指数）
    prelim: list[dict[str, Any]] = []
    up_cnt = 0
    quoted_cnt = 0
    for c in codes:
        info = cand_map[c]
        q = quotes.get(c) or {}
        price = _to_float(q.get("price"))
        pct = _to_float(q.get("pct"), info["change_pct_hint"])
        amount = _to_float(q.get("amount"))
        if price > 0:
            quoted_cnt += 1
            if pct > 0:
                up_cnt += 1
        prelim.append(dict(
            code=c,
            name=str(q.get("name") or info["name"]),
            regime=_board_regime(c),
            price=round(price, 3),
            pct=round(pct, 2),
            amount_yi=round(amount / 1e8, 2),
            net_inflow_yi=round(info["net_inflow"] / 1e8, 2),
            height=info["height"],
            pattern=info["pattern"],
            ret_5d=0.0,
            pos_20d_pct=50.0,
        ))

    prelim.sort(key=lambda x: (-x["height"], -x["pct"], -x["amount_yi"], x["code"]))
    top_for_kline = prelim[:8]

    bar_map: dict[str, list[dict[str, Any]]] = {}

    def _load_one_kline(code_str: str) -> tuple[str, list[dict[str, Any]]]:
        try:
            kl = market.fetch_klines(db, code_str, period="1d", limit=90, force_refresh=False, allow_tushare=False)
            bars = _normalize_bars((kl or {}).get("bars") or [], limit=60)
            return code_str, bars
        except Exception:
            return code_str, []

    if top_for_kline:
        with ThreadPoolExecutor(max_workers=min(6, len(top_for_kline))) as ex:
            for code_str, bars in ex.map(_load_one_kline, [x["code"] for x in top_for_kline]):
                if bars:
                    bar_map[code_str] = bars

    for it in prelim:
        bars = bar_map.get(it["code"])
        if bars:
            r5, p20 = _calc_bar_stats(bars)
            it["ret_5d"] = r5
            it["pos_20d_pct"] = p20
            if it["price"] <= 0:
                it["price"] = round(bars[-1]["close"], 3)

    # 计算综合领导力分并标注角色与阶段
    for it in prelim:
        lead_score = (
            28.0
            + min(30.0, it["height"] * 10.0)
            + max(-10.0, min(20.0, it["pct"] * 2.0))
            + max(-8.0, min(16.0, it["ret_5d"] * 0.6))
            + min(12.0, max(0.0, it["amount_yi"]) * 0.45)
        )
        it["leadership"] = int(round(max(10.0, min(99.0, lead_score))))

    prelim.sort(key=lambda x: (-x["leadership"], -x["height"], -x["pct"], x["code"]))
    for i, it in enumerate(prelim):
        role, s_stage = _classify_stock_role_stage(it["height"], i, it["pct"], it["ret_5d"], it["regime"])
        it["role"] = role
        it["stock_stage"] = s_stage
        it["rank"] = i + 1

    top5_pcts = [x["pct"] for x in prelim[:5] if x["price"] > 0 or x["pct"] != 0]
    leader_avg_pct = round(sum(top5_pcts) / len(top5_pcts), 2) if top5_pcts else round(_to_float(meta.get("board_pct")), 2)
    breadth_pct = int(round((up_cnt / quoted_cnt) * 100.0)) if quoted_cnt > 0 else 0

    leader_item = prelim[0] if prelim else None
    leader_code = leader_item["code"] if leader_item else ""
    leader_klines = bar_map.get(leader_code, [])

    index_data = _synthesize_equal_weight_index(bar_map, base_value=1000.0)
    payload = dict(
        ok=True,
        theme=dict(
            name=meta["name"],
            kind=meta["kind"],
            bk_code=meta["bk_code"],
            score_1d=meta["score_1d"],
            score_5d=meta["score_5d"],
            stage=meta["stage"],
            stage_tone=meta["stage_tone"],
            today_limit_up=meta["today_limit_up"],
            count_5d=meta["count_5d"],
            days_on_list=meta["days_on_list"],
            max_height=meta["max_height"],
            net_inflow_yi=meta["net_inflow_yi"],
            board_pct=meta["board_pct"],
            catalysts=meta.get("catalysts") or [],
            core_names=[x["name"] for x in prelim[:5]],
            leader_avg_pct=leader_avg_pct,
            up_count=up_cnt,
            total_quoted=quoted_cnt,
            breadth_pct=breadth_pct,
            snapshot_date=radar_data["snapshot_date"],
        ),
        stocks=prelim,
        leader_meta=leader_item,
        leader_klines=leader_klines,
        index_data=index_data,
        updated_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
    )
    with _CACHE_LOCK:
        _DETAIL_CACHE[name] = (now_ts, payload)
    return payload


def fetch_theme_stock_kline(db: Database, code: str) -> dict[str, Any]:
    norm = normalize_code(code)
    if not norm:
        return dict(ok=False, error="股票代码格式不正确")
    now_ts = time.time()
    with _CACHE_LOCK:
        hit = _KLINE_CACHE.get(norm)
        if hit and (now_ts - hit[0]) < KLINE_TTL:
            return hit[1]
    try:
        kl = market.fetch_klines(db, norm, period="1d", limit=90, force_refresh=False, allow_tushare=False)
        bars = _normalize_bars((kl or {}).get("bars") or [], limit=60)
        if not bars:
            return dict(ok=False, error="暂未获取到日 K 数据")
        ret_5d, pos_20d = _calc_bar_stats(bars)
        last_b = bars[-1]
        prev_b = bars[-2] if len(bars) >= 2 else last_b
        pct = round(((last_b["close"] - prev_b["close"]) / prev_b["close"]) * 100.0, 2) if prev_b["close"] > 0 else 0.0
        payload = dict(
            ok=True,
            code=norm,
            name=str((kl or {}).get("name") or norm),
            price=last_b["close"],
            pct=pct,
            ret_5d=ret_5d,
            pos_20d_pct=pos_20d,
            bars=bars,
        )
        with _CACHE_LOCK:
            _KLINE_CACHE[norm] = (now_ts, payload)
        return payload
    except Exception as exc:
        return dict(ok=False, error=f"获取 K 线失败：{str(exc)[:60]}")


def get_pipeline_theme_signals(db: Database, *, limit: int = 5) -> dict[str, Any]:
    """纯本地缓存读取活跃主线题材与核心龙头，供一键投研 Stage 1/2 零耗时引用。"""
    try:
        rd = build_theme_radar(db, sort_by="1d", limit=max(8, limit), allow_live=False)
        active = [x for x in (rd.get("themes") or []) if x.get("stage") in ("主升", "扩散", "启动") or x.get("score_1d", 0) >= 52]
        top = (active or (rd.get("themes") or []))[:limit]
        focus_names = [x["name"] for x in top if x.get("name")]
        leader_codes: list[dict[str, str]] = []
        seen: set[str] = set()
        for t in top:
            for ld in (t.get("leaders") or [])[:2]:
                c = normalize_code(str(ld.get("code") or ""))
                if c and c not in seen:
                    seen.add(c)
                    leader_codes.append(dict(code=c, name=str(ld.get("name") or c), theme=t["name"]))
        return dict(ok=bool(top), focus_names=focus_names, leaders=leader_codes[:8], themes=top)
    except Exception:
        return dict(ok=False, focus_names=[], leaders=[], themes=[])
