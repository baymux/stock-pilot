"""盘中自动维护观察名单。只使用公开日线，不调用交易、推荐落库或模型服务。"""
from concurrent.futures import ThreadPoolExecutor
import math

from . import calendar_cn as cal, market, schedules
from .chanlun import analyze_chanlun
from .config import CORE_ETF_POOL, DEFAULT_WATCHLIST, LOW_PRICE_BLUECHIP_POOL
from .indicators import compute_indicators
from .recommender import _score_candidate, market_trend
from .strategy import evaluate_stock

POOL = {x["code"]: x for x in CORE_ETF_POOL + LOW_PRICE_BLUECHIP_POOL + DEFAULT_WATCHLIST}
JOB = "watch_auto"


def _load(db, code):
    try:
        m = market.fetch_klines(db, code, "1d", limit=240, force_refresh=True, allow_tushare=False)
        bars = m["bars"]
        if (m["code"] != code or m.get("suspended") or m.get("adjust") != "qfq"
                or len(bars) < 62 or not float(bars[-1].get("volume") or 0) > 0
                or not m.get("market_time")
                or not all(math.isfinite(float(b["close"])) and b["close"] > 0 for b in bars)):
            return None
        from .tape import verified_clock
        m["same_clock"]=verified_clock(db,code,m["market_time"])
        return m
    except (RuntimeError, ValueError, TypeError, KeyError, OSError):
        return None


def _score(m, regime, cfg):
    bars = m["bars"]
    ind = compute_indicators(bars)
    ind["intraday_volume"]=True
    ind["vol_ratio"][-1]=(m.get("same_clock") or {}).get("ratio")
    dec = evaluate_stock(bars, ind, analyze_chanlun(bars, ind), risk_cfg=cfg, is_etf=m["is_etf"])
    analysis = dict(m, indicators=ind, decision=dec)
    base = "etf_rotation" if m["is_etf"] else "ashare_steady"
    parts = [_score_candidate(analysis, style, None, POOL[m["code"]], regime)
             for style in (base, "sequoia", "short", "mid")]
    score = round(sum(p["score"] for p in parts) / len(parts), 1)
    blocked = parts[0]["hard_veto"] or dec["action"] in ("SELL", "FORBID")
    return dict(code=m["code"], name=m["name"], etf=m["is_etf"], score=score,
                blocked=blocked, stamp=m["market_time"],source=m.get("source"),adjust=m.get("adjust"))


def scan(db):
    ticket = db.read_state("timer:" + JOB)
    cfg = db.get_risk_config()
    with ThreadPoolExecutor(max_workers=5) as pool:
        batch = dict(zip(POOL, pool.map(lambda c: _load(db, c), POOL)))
    now = cal.now_cn()
    good = {c: m for c, m in batch.items()
            if m and market.evaluate_quote_freshness(m, now_dt=now)["state"] == "live"}
    regime = market_trend(good["510300"]["bars"]) if "510300" in good else None
    if not regime or len(good) < len(batch) * 0.8:
        schedules.finish(db, JOB, "failed", f"基准缺失或有效行情不足八成（{len(good)}/{len(batch)}），保留自选")
        return
    rows = {c: _score(m, regime, cfg) for c, m in good.items()}
    with db.transaction(immediate=True):
        now = cal.now_cn()
        cfg = db.get_risk_config()
        if (not ticket or ticket != db.read_state("timer:" + JOB)
                or schedules.policy(cfg, JOB, now)["state"] != "waiting"
                or any(market.evaluate_quote_freshness(m, now_dt=now)["state"] != "live" for m in good.values())):
            schedules.finish(db, JOB, "failed", "设置、交易时段或行情时效已变化，本轮不调整")
            return
        if cfg.get("watch_auto_ranked"):
            rank_batch(db,rows,cfg,str(now.date()),max(r["stamp"] for r in rows.values()),len(rows)==len(batch))
        elif len(rows)==len(batch):
            _apply(db, rows, cfg, str(now.date()))
        else:
            schedules.finish(db,JOB,"partial","行情不完整，暂停增减")


def _apply(db, rows, cfg, day):
    # 和手动增删串行。扫描期间发生的固定、移除、建仓或保存计划在此处重新读取。
    watch = {x["code"] for x in db.list_watchlist()}
    state = db.read_state("watch:auto")
    managed = {c: item for c, item in state.get("managed", {}).items() if c in watch}
    excluded = {c: d for c, d in state.get("excluded", {}).items() if d == day}
    from .execution_book import outstanding
    protected = {x["code"] for x in db.list_holdings() + db.list_positions() + outstanding(db)}
    protected.update(p["code"] for p in db.list_operation_plans(status="active", limit=-1)
                     if p["plan_date"] >= day)
    enter, leave = cfg["watch_auto_enter"], cfg["watch_auto_exit"]
    actions = []
    removed = 0
    for c, old in list(managed.items()):
        r = rows.get(c)
        if not r:
            old["weak"] = 0
            continue
        if c in protected:
            old.update(score=r["score"], stamp=r["stamp"], weak=0)
            continue
        if r["stamp"] <= old["stamp"]:
            continue
        weak = old["weak"] + 1 if r["blocked"] or r["score"] < leave else 0
        old.update(score=r["score"], stamp=r["stamp"], weak=weak)
        if weak >= 2:
            db.remove_watchlist(c, automatic=True)
            del managed[c]
            removed += 1
            reason = "风险信号" if r["blocked"] else f"低于 {leave} 分"
            actions.append(dict(code=c, name=r["name"], event="移除",
                                detail=f"连续两轮转弱，本轮{reason}（{r['score']} 分）"))
    for r in sorted(rows.values(), key=lambda item: (-item["score"], item["code"])):
        if len(managed) >= cfg["watch_auto_limit"] or r["score"] < enter:
            break
        c = r["code"]
        if c in watch or c in excluded or r["blocked"]:
            continue
        db.add_watchlist(c, r["name"], r["etf"], automatic=True)
        managed[c] = dict(score=r["score"], weak=0, stamp=r["stamp"])
        actions.append(dict(code=c, name=r["name"], event="加入",
                            detail=f"自选分 {r['score']}，达到 {enter} 分且未触发风险拦截"))
    db.save_state("watch:auto", dict(managed=managed, excluded=excluded))
    note = f"行情有效 {len(rows)}/{len(POOL)} · 加入 {len(actions)-removed} · 移除 {removed} · 自动管理 {len(managed)}"
    if len(rows) != len(POOL):
        note += "（缺行情的标的保持不变）"
    schedules.finish(db, JOB, "ok", note, actions)


def summary(db):
    cfg = db.get_risk_config()
    job = schedules.policy(cfg, JOB, cal.now_cn())
    latest = db.read_state("runs:" + JOB).get("rows", [])
    return dict(enabled=job["enabled"], state=job["state"], interval=job["interval"],
                latest=latest[0] if latest else None, managed=db.read_state("watch:auto").get("managed", {}))


def rank_batch(db, rows, cfg, day, batch, complete=True):
    """同一来源与日期的完整批次才累计。排名分别在股票和 ETF 组内计算。"""
    from .execution_book import outstanding
    with db.transaction(immediate=True):
        data=db.read_state("watch:auto")
        basis={c:[r.get("source"),r.get("adjust"),bool(r["etf"])] for c,r in rows.items()}
        same=data.get("day")==day and data.get("basis")==basis
        prior=data.get("ranked",{}) if same else {}
        if (not complete or not rows or batch<=data.get("batch","") or
                any(r["stamp"][:10]!=day or r["stamp"]>batch or
                    r["stamp"]<prior.get(c,{}).get("stamp","") for c,r in rows.items())):
            schedules.finish(db,JOB,"partial","残缺、重复或倒退批次，暂停增减")
            return
        watch={x["code"] for x in db.list_watchlist()}
        protect={h["code"] for h in db.list_holdings()+db.list_positions()+outstanding(db)}
        protect.update(x["code"] for x in db.list_operation_plans(status="active",limit=-1))
        managed=data.setdefault("managed",{})
        ranked=prior
        actions=[]
        for etf in (False,True):
            group=sorted([r for r in rows.values() if bool(r["etf"])==etf],key=lambda r:(-r["score"],r["code"]))
            for rank,r in enumerate(group,1):
                code=r["code"]
                old=ranked.get(code,{})
                if r["stamp"]<=old.get("stamp",""):
                    continue
                up=old.get("up",0)+1 if rank<=cfg["watch_rank_enter"] and not r["blocked"] else 0
                down=old.get("down",0)+1 if rank>cfg["watch_rank_exit"] and code not in protect else 0
                ranked[code]=dict(rank=rank,up=up,down=down,stamp=r["stamp"])
                if (up>=2 and code not in watch and len(managed)<cfg["watch_auto_limit"]
                        and data.get("excluded",{}).get(code)!=day):
                    db.add_watchlist(code,r["name"],etf,automatic=True)
                    managed[code]=dict(score=r["score"],weak=0,stamp=r["stamp"])
                    event="加入"
                elif down>=3 and code in managed and code not in protect:
                    db.remove_watchlist(code,automatic=True)
                    del managed[code]
                    event="移除"
                else:
                    continue
                actions.append(dict(code=code,name=r["name"],event=event,
                    detail=f"分组排名 {old.get('rank','—')} → {rank}，连续 {up or down} 个完整批次"))
        data.update(ranked=ranked,day=day,batch=batch,basis=basis)
        db.save_state("watch:auto",data)
        schedules.finish(db,JOB,"ok",f"分组排名 · 完整 {len(rows)} 只 · 调整 {len(actions)} 只",actions)
