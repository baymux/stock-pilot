"""模拟策略选择与统一历史回放。择策仅依赖当时基准趋势及可用信号。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import math

from . import calendar_cn as cal, market, profiles
from .backtest import run_portfolio_backtest
from .chanlun import analyze_chanlun
from .config import CORE_ETF_POOL, LOW_PRICE_BLUECHIP_POOL, is_etf_code
from .indicators import compute_indicators
from .recommender import _score_candidate, screen_recommendations, market_trend
from .strategy import evaluate_stock

AUTO = "adaptive"
STOCK = "ashare_steady"
ETF = "etf_rotation"
LABELS = {AUTO: "自动择策", STOCK: "A 股精选", ETF: "ETF 轮动", "watchlist": "仅自选"}
DEFENSIVE = {x["code"] for x in CORE_ETF_POOL if x["role"] == "defense"}


def choose(mode, pools, prior=None):
    """防守立即收紧。进攻与震荡切换要求连续两轮领先，空档不追单。"""
    prior = prior or {}
    groups = {k: [x for x in pools[k] if x["action"] == "BUY" and not x.get("hard_veto")
                  and (mode != "defense" or x["code"] in DEFENSIVE)] for k in (STOCK, ETF)}
    scores = {k: max((x["score"] for x in rows), default=0) for k, rows in groups.items()}
    label = {"normal": "趋势向上", "caution": "震荡", "defense": "防守"}.get(mode)
    if not label or not any(scores.values()):
        return dict(selected="", reason="无有效趋势或两组均无可用买点，观望", scores=scores)
    bias = 5 if mode == "normal" else -5
    lead = STOCK if scores[STOCK] and (not scores[ETF] or scores[STOCK]+bias > scores[ETF]) else ETF
    previous = prior.get("last")
    prefix = f'{label} · A 股买点最高 {scores[STOCK]} 分，ETF {scores[ETF]} 分 · '
    if (previous and lead != previous and mode != "defense" and prior.get("pending") != lead):
        return dict(selected="", pending=lead, last=previous, scores=scores,
                    reason=prefix + LABELS[lead] + "首次领先，等待下轮确认")
    return dict(selected=lead, last=lead, scores=scores,
                reason=prefix + ("仅允许防守型 ETF" if mode == "defense" else
                                  f'同分附近优先{LABELS[STOCK if bias > 0 else ETF]}，选择{LABELS[lead]}'))


def scan(ctx, cash, session):
    db = ctx.db
    key = "paper:choice:" + str(session)
    def skip(reason):
        last = db.read_state(key).get("last")
        db.save_state(key, dict(last=last, reason=reason, selected=""))
        return dict(items=[], choice=reason, failed_count=1)
    try:
        bench = market.fetch_klines(db, "510300", period="1d", limit=120, force_refresh=True)
        trend = market_trend(bench["bars"])
        if not trend or market.evaluate_quote_freshness(bench)["state"] != "live":
            return skip("基准缺价、延迟或样本不足，暂停新增")
        groups = {}
        for k in (STOCK, ETF):
            r = screen_recommendations(ctx, style=k, limit=12, max_budget=cash,
                                       paper_only=True, paper_regime=trend)
            if r["failed_count"] or r.get("unverified"):
                return skip(LABELS[k]+"行情缺失或过期，暂停新增 · "+ "、".join(r.get("missing", [])))
            groups[k] = [i for i in r["items"] if not db.get_position(i["code"])]
        if (market.evaluate_quote_freshness(bench)["state"] != "live"
                or any(market.evaluate_quote_freshness(x)["state"] != "live"
                       for rows in groups.values() for x in rows)):
            return skip("两组报价或基准已失效，暂停新增")
        choice = choose(trend["mode"], groups, db.read_state(key))
        choice.update(mode=trend["mode"], time=bench["market_time"])
        db.save_state(key, choice)
        rows = groups.get(choice["selected"], [])
        if trend["mode"] == "defense":
            rows = [r for r in rows if r["code"] in DEFENSIVE]
        return dict(items=rows, choice=choice["reason"]+" · 基准 "+choice["time"],
                    market_regime=trend, failed_count=0)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError):
        return skip("基准或候选获取失败，暂停新增")


def replay(book, days, capital, cfg, watch=()):
    """历史仅使用各收盘时已出现的技术信号。统一在下一交易日开盘撮合。"""
    if "510300" not in book or not any(not m["is_etf"] for m in book.values()):
        raise ValueError("两类样本或基准不足，待积累")
    dates = [b["time"] for b in book["510300"]["bars"]]
    warm = len(dates) - days
    if warm < 64 or any(not profiles.valid_window(m["bars"]) or
                        [b["time"] for b in m["bars"]] != dates for m in book.values()):
        raise ValueError("样本不齐或预热不足，待积累")
    kinds = [AUTO, STOCK, ETF] + (["watchlist"] if watch else [])
    signals = {k: {} for k in kinds}
    prior, decisions, caps = {}, [], {}
    for i in range(warm, len(dates)-1):
        day = dates[i]
        regime = market_trend(book["510300"]["bars"][:i+1])
        caps[day] = regime["max_pos_pct"]/100
        pools = {STOCK: [], ETF: []}
        for code, m in book.items():
            bars = m["bars"][:i+1]
            if not bars[-1].get("volume") or bars[-1].get("suspended"):
                continue
            ind = compute_indicators(bars)
            dec = evaluate_stock(bars, ind, analyze_chanlun(bars, ind), risk_cfg=cfg, is_etf=m["is_etf"])
            if dec["action"] != "BUY":
                continue
            kind = ETF if m["is_etf"] else STOCK
            a = dict(m, bars=bars, indicators=ind, decision=dec, code=code)
            row = _score_candidate(a, kind, None, m, regime)
            if row["action"] == "BUY" and not row["hard_veto"]:
                if code in watch:
                    signals["watchlist"].setdefault(day, {})[code] = row["score"]
                if m.get("core", True):
                    pools[kind].append(row)
        prior = choose(regime["mode"], pools, prior)
        decisions.append(dict(day=day, **prior))
        for k in (AUTO, STOCK, ETF):
            group = pools.get(prior["selected"] if k == AUTO else k, [])
            signals[k][day] = {x["code"]: x["score"] for x in group
                               if k != AUTO or regime["mode"] != "defense" or x["code"] in DEFENSIVE}
    rows = []
    for k in kinds:
        r = run_portfolio_backtest(book, initial_cash=capital, risk_cfg=cfg, warmup_bars=warm,
                                   max_pos_pct=cfg["max_single_pos_pct"], slippage_bps=5,
                                   benchmark_bars=book["510300"]["bars"], audit=True,
                                   daily_scores=signals[k], daily_caps=caps)
        rows.append(dict(key=k, label=LABELS[k], **{f:r[f] for f in (
            "total_return_pct", "max_drawdown_pct", "win_rate", "trade_count", "total_fees",
            "final_equity", "equity_curve", "execution_audit", "benchmark_return_pct")}))
    return dict(rows=rows, start=dates[warm], end=dates[-1], capital=capital, decisions=decisions,
                codes=sorted(book), slippage_bps=5)


def compare(db, days):
    if days not in (20, 60, 120):
        raise ValueError("请选择 20、60 或 120 个交易日")
    now = cal.now_cn()
    day = now.date() if now.hour >= 16 else now.date()-timedelta(days=1)
    dates = []
    while len(dates) < days+65:
        if not cal.is_calendar_known(day):
            raise ValueError("交易日历不足，待积累")
        if cal.is_trading_day(day):
            dates.append(str(day))
        day -= timedelta(days=1)
    dates.reverse()
    cfg = db.get_risk_config()
    capital = db.get_account()["initial_cash"]
    watch = db.list_watchlist()[:20]
    pool = {x["code"]: dict(x, core=True) for x in CORE_ETF_POOL + LOW_PRICE_BLUECHIP_POOL}
    for w in watch:
        pool.setdefault(w["code"], dict(w, core=False))
    def load(code):
        try:
            data = market.fetch_klines(db, code, "1d", limit=240)
            bars = [b for b in data["bars"] if dates[0] <= b["time"] <= dates[-1]]
            if (data.get("adjust") != "qfq" or data.get("is_stale") or
                    [b["time"] for b in bars] != dates or
                    any(not all(math.isfinite(float(b[f])) and float(b[f]) > 0
                                for f in ("open","high","low","close")) for b in bars)):
                return None
            return dict(pool[code], bars=bars, is_etf=is_etf_code(code), source=data["source"], adjust="qfq")
        except (ValueError, TypeError, KeyError, RuntimeError, OSError):
            return None
    with ThreadPoolExecutor(max_workers=6) as workers:
        book = {c:m for c,m in zip(pool, workers.map(load, pool)) if m}
    if not all(any(m["core"] and m["is_etf"] == v for m in book.values()) for v in (True,False)):
        raise ValueError("ETF 或 A 股没有完整前复权样本，待积累")
    watch_codes = [w["code"] for w in watch if w["code"] in book]
    return dict(replay(book, days, capital, cfg, watch_codes), excluded=sorted(pool.keys()-book.keys()))
