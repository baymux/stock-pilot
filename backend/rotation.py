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
DUAL = ("paired", "stock_first")
LABELS.update(paired="双池综合", stock_first="双池先看 A 股")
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


def _dual_notes(audit):
    """将同因代码合并到执行记录，避免把补采计为额外交易信号。"""
    groups = {}
    for code, reason in audit["missing"].items():
        groups.setdefault(reason, []).append(code)
    for key, title in (("early", "缓存报价临期重取"), ("retry", "批末报价延迟补采")):
        if audit[key]:
            groups[title] = list(audit[key])
    return [dict(code="", name="双池行情", event="CHECK",
                 detail=reason + " · " + "、".join(sorted(codes)[i:i+12]))
            for reason, codes in groups.items() for i in range(0, len(codes), 12)]


def dual_scan(ctx, cash, session, strategy):
    """独立于研究页刷新，对两类合格标的重新取价。过期研究结果不能触发成交。"""
    from . import selection_pool as pool
    from .pool_tracking import duel
    db = ctx.db
    bench = market.fetch_klines(db, "510300", period="1d", limit=120, force_refresh=True)
    trend = market_trend(bench["bars"])
    if not trend or market.evaluate_quote_freshness(bench)["state"] != "live":
        return dict(items=[], failed_count=1, choice="510300 基准样本不足或报价失效 · 批末补采 0 只")
    data = screen_recommendations(ctx,style="all",paper_only=True,paper_regime=trend,
                                  research_codes=pool.collect(db),max_budget=cash,dual_pool=True)
    run = pool.assemble(db,data,pool.settings(db),cal.now_cn())
    by_code = {r["code"]:r for r in data["items"]}
    audit = data.get("scan_audit", dict(early={}, retry={}, missing={}))
    missing = audit["missing"]
    for code in run["missing"]:
        missing.setdefault(code, "价格、日期或行情状态缺失")
    # 横向评分和组合检查也会耗时。最终以同一时刻重新验证，绝不沿用旧 live 标签。
    now = cal.now_cn()
    for code, row in by_code.items():
        q = row["quote_freshness"] = market.evaluate_quote_freshness(row, now_dt=now)
        if q["state"] != "live":
            missing[code] = q["reason"]
    bench_invalid = (market.evaluate_quote_freshness(bench, now_dt=now)["state"] != "live"
                     or not run["benchmark_live"] or "510300" in missing)
    if bench_invalid:
        missing.setdefault("510300", "筛选期间基准失效")
    recovered = len(audit["retry"].keys() - missing.keys())
    audit.update(checked_at=now.strftime("%Y-%m-%d %H:%M:%S"), retry_count=len(audit["retry"]),
                 recovered_count=recovered, early_count=len(audit["early"]),
                 final_quotes={code: by_code[code]["quote_freshness"]["quote_time"] for code in sorted(
                     audit["early"].keys() | audit["retry"].keys()) if code in by_code and code not in missing})
    detail = f' · 临期重取 {len(audit["early"])} 只 · 批末补采 {len(audit["retry"])} 只，恢复 {recovered} 只'
    if bench_invalid:
        return dict(items=[], failed_count=len(missing), choice="筛选期间基准失效"+detail,
                    blocks=_dual_notes(audit), scan_audit=audit)
    valid = [r for r in run["rows"] if r["state"]=="live" and r["code"] not in missing
             and not db.get_position(r["code"])]
    selected = duel(valid,trend["mode"],strategy=="stock_first")
    accepted = {r["code"] for r in selected}
    blocks = [dict(code=r["code"],name=r["name"],event="BLOCKED",
                   detail="、".join(r["risk"]) or "防守阶段只考虑防守型 ETF")
              for r in valid if r["action"]=="BUY" and r["code"] not in accepted]
    picks = [dict(by_code[r["code"]],score=r["score"],style_label=LABELS[strategy]) for r in selected]
    a = sum(not r["is_etf"] for r in picks)
    reason = f'{LABELS[strategy]} · A 股 {a} 个买点，ETF {len(picks)-a} 个，缺失 {len(missing)} 只'
    if missing:
        reason += "，缺数标的不参与"
    notes={x["code"]:x["detail"] for x in blocks}
    traced=[dict(by_code[r["code"]],block_note=notes.get(r["code"],"")) for r in valid]
    return dict(items=picks,failed_count=len(missing),choice=reason+detail,market_regime=trend,
                blocks=_dual_notes(audit)+blocks,observed=traced,scan_audit=audit)


def scan(ctx, cash, session):
    db = ctx.db
    key = "paper:choice:" + str(session)
    def skip(reason):
        prior = db.read_state(key)
        db.save_state(key, dict(last=prior.get("last"), batch=prior.get("batch"), mode=prior.get("mode"), reason=reason, selected=""))
        return dict(items=[], choice=reason, failed_count=1)
    try:
        bench = market.fetch_klines(db, "510300", period="1d", limit=120, force_refresh=True)
        trend = market_trend(bench["bars"])
        if not trend or market.evaluate_quote_freshness(bench)["state"] != "live":
            return skip("基准缺价、延迟或样本不足，暂停新增")
        groups = {}
        times=[]
        for k in (STOCK, ETF):
            r = screen_recommendations(ctx, style=k, limit=12, max_budget=cash,
                                       paper_only=True, paper_regime=trend)
            if r["failed_count"] or r.get("unverified"):
                return skip(LABELS[k]+"行情缺失或过期，暂停新增 · "+ "、".join(r.get("missing", [])))
            times.extend((i["code"],i.get("market_time")) for i in r["items"])
            groups[k] = [i for i in r["items"] if not db.get_position(i["code"])]
        if (market.evaluate_quote_freshness(bench)["state"] != "live"
                or any(market.evaluate_quote_freshness(x)["state"] != "live"
                       for rows in groups.values() for x in rows)):
            return skip("两组报价或基准已失效，暂停新增")
        prior=db.read_state(key)
        batch=profiles.fingerprint([bench["market_time"],sorted(times)])
        if prior.get("batch")==batch and (trend["mode"]!="defense" or prior.get("mode")=="defense"):
            return dict(items=[],choice="同一报价批次，不重复确认或买入",failed_count=0)
        choice = choose(trend["mode"], groups, prior)
        choice["batch"]=batch
        choice.update(mode=trend["mode"], time=bench["market_time"])
        db.save_state(key, choice)
        rows = groups.get(choice["selected"], [])
        if trend["mode"] == "defense":
            rows = [r for r in rows if r["code"] in DEFENSIVE]
        return dict(items=rows, choice=choice["reason"]+" · 基准 "+choice["time"],
                    market_regime=trend, failed_count=0)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError):
        return skip("基准或候选获取失败，暂停新增")


def replay(book, days, capital, cfg, watch=(), *, expanded=False, dual=False):
    """历史仅使用各收盘时已出现的技术信号。统一在下一交易日开盘撮合。"""
    if "510300" not in book or not any(not m["is_etf"] for m in book.values()):
        raise ValueError("两类样本或基准不足，待积累")
    dates = [b["time"] for b in book["510300"]["bars"]]
    warm = len(dates) - days
    if warm < 64 or any(not profiles.valid_window(m["bars"]) or
                        [b["time"] for b in m["bars"]] != dates for m in book.values()):
        raise ValueError("样本不齐或预热不足，待积累")
    kinds = [AUTO, STOCK, ETF] + (["watchlist"] if watch else [])
    extras={"short":"短线动量","mid":"中线波段","sequoia":"放量","cash":"现金对照"} if expanded else {}
    kinds.extend(extras)
    if dual:
        kinds.extend(DUAL)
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
            for strategy in extras:
                if strategy!="cash" and m.get("core",True):
                    feature=_score_candidate(a,strategy,None,m,regime)
                    if feature["action"]=="BUY" and not feature["hard_veto"]:
                        signals[strategy].setdefault(day,{})[code]=feature["score"]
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
        if dual:
            for k in DUAL:
                signals[k][day] = {x["code"]: x["score"] + (100 if k=="stock_first" and kind==STOCK else 0)
                                   for kind in (STOCK, ETF) for x in pools[kind]
                                   if regime["mode"]!="defense" or x["code"] in DEFENSIVE}
    rows = []
    for k in kinds:
        r = run_portfolio_backtest(book, initial_cash=capital, risk_cfg=cfg, warmup_bars=warm,
                                   # 与主模拟一致，开仓次数仅使用全局配置，不叠加通用回测的四只上限。
                                   max_positions=0, max_pos_pct=cfg["max_single_pos_pct"], slippage_bps=5,
                                   benchmark_bars=book["510300"]["bars"], audit=True,
                                   daily_scores=signals[k], daily_caps=caps)
        curve=r["equity_curve"]
        monthly={}
        for point in curve:
            monthly[point["date"][:7]]=point["equity"]
        last=capital
        for month,value in monthly.items():
            monthly[month]=round((value/last-1)*100,3) if last else None
            last=value
        fills = [e for e in r["execution_audit"] if e["side"]=="BUY" and e["outcome"]=="fill"]
        stocks = sum(not book[e["code"]]["is_etf"] for e in fills)
        rows.append(dict(key=k,stock_entries=stocks,etf_entries=len(fills)-stocks,label=extras.get(k) or LABELS.get(k),monthly=monthly,
                         empty_days=sum(not x["position_count"] for x in curve),
                         unfilled=max(0,r["signal_count"]-r["entry_filled_count"]),**{f:r[f] for f in (
            "turnover_pct","drawdown_date","entry_filled_count","signal_count","ledger",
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
    return dict(replay(book, days, capital, cfg, watch_codes,expanded=True,dual=True), excluded=sorted(pool.keys()-book.keys()))
