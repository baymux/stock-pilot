from __future__ import annotations

"""盘中/手动维护观察名单：融合核心池与趋势题材主线龙头，可选 AI 复核（不按资金门槛过滤，不自动下单）。"""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
from typing import Any

from . import calendar_cn as cal, llm, market
from .chanlun import analyze_chanlun
from .config import (
    CORE_ETF_POOL,
    DEFAULT_WATCHLIST,
    calc_min_lot_cost,
    is_etf_code,
    normalize_code,
)
from .indicators import compute_indicators
from .recommender import _score_candidate, market_trend
from .strategy import evaluate_stock

POOL = {x["code"]: x for x in CORE_ETF_POOL + DEFAULT_WATCHLIST}
JOB = "watch_auto"
_NON_CORE_PREFIXES = ("趋势题材",)


def _record_run(db: Any, state: str, note: str, actions: list[dict[str, Any]] | None = None) -> None:
    with db.transaction(immediate=True):
        history = (db.read_state("runs:" + JOB) or {}).get("rows", [])
        item: dict[str, Any] = {
            "at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            "state": state,
            "note": str(note or "")[:300],
        }
        if actions:
            item["actions"] = [
                {k: str(a.get(k, ""))[:180] for k in ("code", "name", "event", "detail")}
                for a in actions[:40]
            ]
        db.save_state("runs:" + JOB, {"rows": [item] + history[:29]})


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return default if not math.isfinite(f) else f
    except (TypeError, ValueError):
        return default



def _collect_candidates(db, cfg: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """合并核心池与趋势题材主线龙头候选。"""
    core_codes = set(POOL.keys())
    candidates: dict[str, dict[str, Any]] = {}
    for c, meta in POOL.items():
        candidates[c] = {
            **meta,
            "code": c,
            "name": str(meta.get("name") or c),
            "is_etf": bool(meta.get("is_etf")),
            "sources": ["核心池"],
            "intel_notes": [],
        }

    if not cfg.get("watch_auto_from_selection", True):
        return candidates, core_codes

    extras: dict[str, dict[str, Any]] = {}

    def _add_extra(code: str, name: str, source_tag: str, note: str = "", *, is_etf: bool | None = None) -> None:
        c = normalize_code(str(code or ""))
        if not c or len(c) != 6 or not c.isdigit():
            return
        etf_flag = is_etf_code(c) if is_etf is None else bool(is_etf)
        target = candidates.get(c) or extras.get(c)
        if target is None:
            target = {
                "code": c,
                "name": str(name or c).strip() or c,
                "is_etf": etf_flag,
                "sources": [],
                "intel_notes": [],
            }
            extras[c] = target
        if source_tag and source_tag not in target["sources"]:
            target["sources"].append(source_tag)
        cleaned_note = str(note or "").strip()[:90]
        if cleaned_note and cleaned_note not in target["intel_notes"]:
            target["intel_notes"].append(cleaned_note)

    pruned_map = {}


    try:
        from . import theme_radar
        tsig = theme_radar.get_pipeline_theme_signals(db, limit=5) or {}
        for ld in (tsig.get("leaders") or []):
            c = normalize_code(str(ld.get("code") or ""))
            if not c or c in pruned_map:
                continue
            tname = str(ld.get("theme") or "主线").strip()
            _add_extra(c, str(ld.get("name") or c), f"趋势题材:{tname}", f"主线「{tname}」核心龙头")
    except Exception:
        pass


    # 额外扩展最多 30 只，优先多源共振标的
    ranked_extras = sorted(
        extras.values(),
        key=lambda x: (-len(x["sources"]), x["code"]),
    )[:30]
    for item in ranked_extras:
        candidates[item["code"]] = item

    # 将 intel_notes 折叠为字符串，保留完整 sources
    for item in candidates.values():
        notes = item.pop("intel_notes", []) or []
        item["intel_note"] = "；".join(notes[:2])
    return candidates, core_codes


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
        m["same_clock"] = verified_clock(db, code, m["market_time"])
        return m
    except (RuntimeError, ValueError, TypeError, KeyError, OSError):
        return None


def _score(m, regime, cfg, meta: dict[str, Any] | None = None):
    bars = m["bars"]
    code = m["code"]
    ind = compute_indicators(bars)
    ind["intraday_volume"] = True
    ind["vol_ratio"][-1] = (m.get("same_clock") or {}).get("ratio")
    dec = evaluate_stock(bars, ind, analyze_chanlun(bars, ind), risk_cfg=cfg, is_etf=m["is_etf"])
    analysis = dict(m, indicators=ind, decision=dec)
    base = "etf_rotation" if m["is_etf"] else "ashare_steady"
    item_meta = meta if isinstance(meta, dict) else (POOL.get(code) or {"code": code, "name": m["name"], "is_etf": m["is_etf"]})
    parts = [_score_candidate(analysis, style, None, item_meta, regime)
             for style in (base, "sequoia", "short", "mid")]
    base_score = sum(p["score"] for p in parts) / len(parts)
    sources = list(item_meta.get("sources") or ["核心池"])
    bonus = min(6.0, max(0, len(sources) - 1) * 2.0)
    score = round(min(99.0, base_score + bonus), 1)
    blocked = bool(parts[0]["hard_veto"])

    price = round(_safe_float(bars[-1].get("close")), 3)
    prev_close = _safe_float(bars[-2].get("close")) if len(bars) >= 2 else price
    close_5d = _safe_float(bars[-6].get("close")) if len(bars) >= 6 else prev_close
    pct_day = round(((price - prev_close) / prev_close * 100.0), 2) if prev_close > 0 else 0.0
    pct_5d = round(((price - close_5d) / close_5d * 100.0), 2) if close_5d > 0 else 0.0
    lot_cost = round(_safe_float(calc_min_lot_cost(price, bool(m["is_etf"]), cfg)), 2) if price > 0 else 0.0

    return dict(
        code=code,
        name=m["name"],
        etf=m["is_etf"],
        score=score,
        blocked=blocked,
        stamp=m["market_time"],
        source=m.get("source"),
        adjust=m.get("adjust"),
        price=price,
        pct_day=pct_day,
        pct_5d=pct_5d,
        lot_cost=lot_cost,
        sources=sources,
        intel_note=str(item_meta.get("intel_note") or ""),
        headline=str(dec.get("headline") or ""),
    )


def _has_non_core_source(sources: list[str] | tuple[str, ...] | None) -> bool:
    for s in sources or ():
        txt = str(s or "")
        if any(txt.startswith(pref) for pref in _NON_CORE_PREFIXES):
            return True
    return False


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.S)
    candidates = [fenced.group(1)] if fenced else []
    lbrace = txt.find("{")
    rbrace = txt.rfind("}")
    if lbrace != -1 and rbrace > lbrace:
        candidates.append(txt[lbrace:rbrace + 1])
    candidates.append(txt)
    for snippet in candidates:
        try:
            obj = json.loads(snippet)
            if isinstance(obj, dict):
                return obj
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return None


def _ai_review_candidates(
    db,
    rows: dict[str, dict[str, Any]],
    managed: dict[str, Any],
    cfg: dict[str, Any],
    budget_cap: float,
    regime: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """调用大模型对多源候选清单做综合复核，异常或未配置模型时静默降级返回 None。"""
    if not cfg.get("watch_auto_ai", True):
        return None
    try:
        llm_cfg = db.get_llm_config() or {}
        models = [m for m in (llm_cfg.get("models") or []) if isinstance(m, dict) and str(m.get("model") or "").strip()]
        if not models and not str(llm_cfg.get("api_key") or "").strip():
            return None
    except Exception:
        return None

    affordable_only = bool(cfg.get("watch_auto_affordable_only", False))
    eligible = [
        r for r in rows.values()
        if not r.get("blocked")
        and (not affordable_only or budget_cap <= 0 or float(r.get("lot_cost") or 0.0) <= budget_cap)
    ]
    eligible.sort(key=lambda r: (-float(r.get("score") or 0.0), -len(r.get("sources") or []), r["code"]))
    shortlist = eligible[:12]

    # 附带最多 6 只当前已自动管理的标的，方便 AI 一并评估是否继续保留
    seen_codes = {r["code"] for r in shortlist}
    managed_extra = [
        rows[c] for c in managed
        if c in rows and c not in seen_codes
    ][:6]
    review_pool = shortlist + managed_extra
    if not review_pool:
        return None

    theme_line = "暂无"
    try:
        from . import theme_radar
        tsig = theme_radar.get_pipeline_theme_signals(db, limit=5) or {}
        if tsig.get("focus_names"):
            theme_line = "、".join(str(x) for x in tsig["focus_names"][:5])
    except Exception:
        pass

    macro_line = ""
    try:
        from . import buyer_intel
        mp = buyer_intel.fetch_market_macro_pulse(db, force_refresh=False) or {}
        em = mp.get("emotion") or {}
        mg = mp.get("margin") or {}
        bits = []
        if em.get("emotion_label"):
            bits.append(f"情绪：{em['emotion_label']}")
        yp = em.get("yesterday_premium") or {}
        if yp.get("ok") and yp.get("avg_premium_pct") is not None:
            bits.append(f"昨涨停溢价 {float(yp['avg_premium_pct']):+.2f}%")
        if mg.get("ok") and mg.get("trend_5d_yi") is not None:
            bits.append(f"两融5日 {float(mg['trend_5d_yi']):+.1f}亿")
        macro_line = "｜".join(bits)
    except Exception:
        macro_line = ""

    lines = []
    for r in review_pool:
        kind = "ETF" if r.get("etf") else "A股"
        src_txt = "/".join(str(s) for s in (r.get("sources") or ["核心池"]))
        in_mgd = "已自动管理" if r["code"] in managed else "新候选"
        note = str(r.get("intel_note") or r.get("headline") or "").strip()[:70]
        lines.append(
            f"- {r['code']} {r['name']}（{kind}·{in_mgd}）现价¥{r.get('price', 0):.3f} "
            f"1手约¥{r.get('lot_cost', 0):.0f} 规则分{r.get('score', 0)} "
            f"当日{r.get('pct_day', 0):+.2f}% 5日{r.get('pct_5d', 0):+.2f}% "
            f"来源[{src_txt}] {note}"
        )

    tl_line = "暂无"
    try:
        from . import hot_center
        tl_ctx = hot_center.get_upcoming_timeline_context(days_ahead=7, limit=5) or {}
        if tl_ctx.get("events"):
            tl_line = "；".join(
                f"[{str(e.get('date') or '')[5:]}] {e.get('title', '')}"
                for e in tl_ctx["events"][:4]
            )
    except Exception:
        tl_line = "暂无"

    reg_mode = str((regime or {}).get("mode") or "neutral")
    budget_txt = f"¥{budget_cap:.0f}" if budget_cap > 0 else "不限"
    prompt = (
        f"## 市场与资金上下文\n"
        f"- 大盘环境：{reg_mode}\n"
        f"- 热门主线：{theme_line}\n"
        f"- 近期重大催化（7日内）：{tl_line}\n"
        f"- 情绪与两融：{macro_line or '以规则信号为准'}\n"
        
        f"## 候选清单（{len(review_pool)} 只）\n"
        + "\n".join(lines)
        + "\n\n请综合趋势位置、多源共振与趋势风险，请纯粹依据股票基本面与趋势质量评估是否适合观察（不考虑个人资金上限）。"
    )
    sys_prompt = (
        "你是A股自选池研究总监。只输出一个合法 JSON 对象，不要附加任何解释或多余文字。"
        "格式：{\"market_view\":\"30字以内大盘与风格定调\",\"decisions\":[{\"code\":\"6位代码\",\"action\":\"keep或drop\",\"confidence\":0到100整数,\"reason\":\"28字以内中文理由\"}]}。"
        "严禁编造不在候选清单里的代码，不要给出绝对收益承诺。"
    )
    try:
        rep = llm.call_llm(
            db,
            "watch_auto_review",
            prompt,
            system_override=sys_prompt,
            max_tokens=1600,
            timeout_limit=35,
        )
    except Exception:
        return None
    if not isinstance(rep, dict) or not rep.get("ok"):
        return None
    parsed = _parse_json_object(str(rep.get("content") or ""))
    if not parsed:
        return None
    raw_decs = parsed.get("decisions") or []
    decisions: dict[str, dict[str, Any]] = {}
    valid_codes = {r["code"] for r in review_pool}
    for d in raw_decs:
        if not isinstance(d, dict):
            continue
        c = normalize_code(str(d.get("code") or ""))
        if c not in valid_codes:
            continue
        act = str(d.get("action") or "").strip().lower()
        if act not in ("keep", "drop"):
            continue
        conf = int(max(0, min(100, _safe_float(d.get("confidence"), 70.0))))
        decisions[c] = {
            "action": act,
            "confidence": conf,
            "reason": str(d.get("reason") or "").strip()[:60],
        }
    return {
        "model": str(rep.get("model_alias") or rep.get("model") or ""),
        "market_view": str(parsed.get("market_view") or "").strip()[:80],
        "decisions": decisions,
        "at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
    }


def scan(db, *, manual: bool = False):
    if not manual:
        return
    cfg = db.get_risk_config()
    candidates, core_codes = _collect_candidates(db, cfg)
    # 兼容测试中直接 patch.object(aw, "POOL", {...}) 缩减池子的情况
    if len(POOL) < len(CORE_ETF_POOL) and not cfg.get("watch_auto_from_selection", True):
        pass
    allowed_fresh = ("live", "closed") if manual else ("live",)

    with ThreadPoolExecutor(max_workers=5) as pool:
        batch = dict(zip(candidates, pool.map(lambda c: _load(db, c), candidates)))
    now = cal.now_cn()
    good = {
        c: m for c, m in batch.items()
        if m and market.evaluate_quote_freshness(m, now_dt=now)["state"] in allowed_fresh
    }
    core_in_batch = [c for c in candidates if c in core_codes]
    core_good = [c for c in core_in_batch if c in good]
    regime = None
    if "510300" in good:
        regime = market_trend(good["510300"]["bars"])
    elif manual and good:
        first_m = next(iter(good.values()))
        regime = market_trend(first_m["bars"])

    if not regime or not core_in_batch or len(core_good) < len(core_in_batch) * 0.8:
        _record_run(
            db,
            "failed",
            f"基准缺失或核心池有效行情不足八成（{len(core_good)}/{len(core_in_batch)}），保留自选",
        )
        return

    rows = {c: _score(m, regime, cfg, candidates.get(c)) for c, m in good.items()}
    budget_cap = 0.0
    state_snapshot = db.read_state("watch:auto") or {}
    # AI 复核放到写事务外，避免网络调用阻塞 SQLite 锁
    ai_reviews = _ai_review_candidates(
        db,
        rows,
        state_snapshot.get("managed", {}) or {},
        cfg,
        budget_cap,
        regime,
    )

    with db.transaction(immediate=True):
        now = cal.now_cn()
        cfg = db.get_risk_config()
        if cfg.get("watch_auto_ranked"):
            rank_batch(
                db,
                rows,
                cfg,
                str(now.date()),
                max(r["stamp"] for r in rows.values()),
                len(core_good) >= len(core_in_batch) * 0.8,
            )
        else:
            _apply(
                db,
                rows,
                cfg,
                str(now.date()),
                ai_reviews=ai_reviews,
                budget_cap=budget_cap,
                pool_size=len(candidates),
            )


def _apply(
    db,
    rows,
    cfg,
    day,
    *,
    ai_reviews: dict[str, Any] | None = None,
    budget_cap: float | None = None,
    pool_size: int | None = None,
):
    # 和手动增删串行。扫描期间发生的固定、移除、建仓或保存计划在此处重新读取。
    watch = {x["code"] for x in db.list_watchlist()}
    state = db.read_state("watch:auto") or {}
    managed = {c: item for c, item in (state.get("managed") or {}).items() if c in watch}
    excluded = {c: d for c, d in (state.get("excluded") or {}).items() if d == day}
    from .execution_book import outstanding
    protected = {x["code"] for x in db.list_holdings() + db.list_positions() + outstanding(db)}
    protected.update(
        p["code"] for p in db.list_operation_plans(status="active", limit=-1)
        if p["plan_date"] >= day
    )
    enter, leave = cfg["watch_auto_enter"], cfg["watch_auto_exit"]
    affordable_only = bool(cfg.get("watch_auto_affordable_only", False))
    ai_decs = (ai_reviews or {}).get("decisions") or {}

    actions = []
    removed = 0
    budget_skipped = 0
    ai_rejected = 0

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
            actions.append(dict(
                code=c,
                name=r["name"],
                event="移除",
                detail=f"连续两轮转弱，本轮{reason}（{r['score']} 分）",
            ))

    for r in sorted(rows.values(), key=lambda item: (-item["score"], -len(item.get("sources") or []), item["code"])):
        if len(managed) >= cfg["watch_auto_limit"]:
            break
        c = r["code"]
        if c in watch or c in excluded or r["blocked"]:
            continue
        lot_cost = _safe_float(r.get("lot_cost"))
        if affordable_only and budget_cap and budget_cap > 0 and lot_cost > 0 and lot_cost > budget_cap:
            budget_skipped += 1
            continue
        ai_d = ai_decs.get(c) or {}
        if ai_d.get("action") == "drop":
            ai_rejected += 1
            continue
        sources = list(r.get("sources") or ["核心池"])
        ai_boost = (
            ai_d.get("action") == "keep"
            and int(ai_d.get("confidence") or 0) >= 70
            and _has_non_core_source(sources)
        )
        eff_enter = max(enter - 8, leave + 2) if ai_boost else enter
        if r["score"] < eff_enter:
            continue

        db.add_watchlist(c, r["name"], r["etf"], automatic=True)
        entry: dict[str, Any] = dict(
            score=r["score"],
            weak=0,
            stamp=r["stamp"],
            sources=sources,
        )
        if r.get("price"):
            entry["price"] = r["price"]
        if lot_cost > 0:
            entry["lot_cost"] = lot_cost
        if ai_d.get("action") == "keep":
            entry["ai_reason"] = str(ai_d.get("reason") or "")
            entry["ai_confidence"] = int(ai_d.get("confidence") or 0)
        managed[c] = entry

        detail_parts = [f"自选分 {r['score']}"]
        if lot_cost > 0:
            detail_parts.append(f"1手约¥{lot_cost:.0f}")
        if sources and sources != ["核心池"]:
            detail_parts.append(f"来源:{'/'.join(sources[:2])}")
        if ai_d.get("action") == "keep":
            detail_parts.append(f"AI认可({ai_d.get('confidence', 0)}%)：{ai_d.get('reason') or '通过复核'}")
        else:
            detail_parts.append(f"达到 {eff_enter} 分且未触发风险拦截")
        actions.append(dict(code=c, name=r["name"], event="加入", detail=" · ".join(detail_parts)))

    new_state: dict[str, Any] = dict(managed=managed, excluded=excluded)
    if budget_cap is not None:
        new_state["last_budget_cap"] = round(float(budget_cap), 2)
    elif "last_budget_cap" in state:
        new_state["last_budget_cap"] = state["last_budget_cap"]

    if ai_reviews:
        new_state["last_ai_model"] = ai_reviews.get("model", "")
        new_state["last_ai_view"] = ai_reviews.get("market_view", "")
        new_state["last_ai_at"] = ai_reviews.get("at", "")
    else:
        for k in ("last_ai_model", "last_ai_view", "last_ai_at"):
            if k in state:
                new_state[k] = state[k]

    db.save_state("watch:auto", new_state)
    total_pool = pool_size if pool_size is not None else len(POOL)
    note_parts = [
        f"行情有效 {len(rows)}/{total_pool}",
        f"加入 {len(actions) - removed}",
        f"移除 {removed}",
        f"自动管理 {len(managed)}",
    ]
    if budget_cap and budget_cap > 0 and affordable_only:
        note_parts.append(f"预算≤¥{budget_cap:.0f}(筛掉{budget_skipped})")
    if ai_reviews:
        note_parts.append(f"AI复核({ai_reviews.get('model') or '已启用'}·驳回{ai_rejected})")
    if len(rows) < total_pool:
        note_parts.append("缺行情标的保持不变")
    _record_run(db, "ok", " · ".join(note_parts), actions)



def summary(db):
    cfg = db.get_risk_config()
    latest = (db.read_state("runs:" + JOB) or {}).get("rows", [])
    state = db.read_state("watch:auto") or {}
    return dict(
        enabled=False,
        state="manual",
        interval=0,
        latest=latest[0] if latest else None,
        managed=state.get("managed", {}),
        budget_cap=0.0,
        ai_enabled=bool(cfg.get("watch_auto_ai", True)),
        affordable_only=False,
        from_selection=bool(cfg.get("watch_auto_from_selection", True)),
        last_ai_view=str(state.get("last_ai_view") or ""),
        last_ai_model=str(state.get("last_ai_model") or ""),
    )


def rank_batch(db, rows, cfg, day, batch, complete=True):
    """同一来源与日期的完整批次才累计。排名分别在股票和 ETF 组内计算。"""
    from .execution_book import outstanding
    with db.transaction(immediate=True):
        data = db.read_state("watch:auto")
        basis = {c: [r.get("source"), r.get("adjust"), bool(r["etf"])] for c, r in rows.items()}
        same = data.get("day") == day and data.get("basis") == basis
        prior = data.get("ranked", {}) if same else {}
        if (not complete or not rows or batch <= data.get("batch", "") or
                any(r["stamp"][:10] != day or r["stamp"] > batch or
                    r["stamp"] < prior.get(c, {}).get("stamp", "") for c, r in rows.items())):
            _record_run(db, "partial", "残缺、重复或倒退批次，暂停增减")
            return
        watch = {x["code"] for x in db.list_watchlist()}
        protect = {h["code"] for h in db.list_holdings() + db.list_positions() + outstanding(db)}
        protect.update(x["code"] for x in db.list_operation_plans(status="active", limit=-1))
        managed = data.setdefault("managed", {})
        ranked = prior
        actions = []
        for etf in (False, True):
            group = sorted([r for r in rows.values() if bool(r["etf"]) == etf], key=lambda r: (-r["score"], r["code"]))
            for rank, r in enumerate(group, 1):
                code = r["code"]
                old = ranked.get(code, {})
                if r["stamp"] <= old.get("stamp", ""):
                    continue
                up = old.get("up", 0) + 1 if rank <= cfg["watch_rank_enter"] and not r["blocked"] else 0
                down = old.get("down", 0) + 1 if rank > cfg["watch_rank_exit"] and code not in protect else 0
                ranked[code] = dict(rank=rank, up=up, down=down, stamp=r["stamp"])
                if (up >= 2 and code not in watch and len(managed) < cfg["watch_auto_limit"]
                        and data.get("excluded", {}).get(code) != day):
                    db.add_watchlist(code, r["name"], etf, automatic=True)
                    managed[code] = dict(score=r["score"], weak=0, stamp=r["stamp"])
                    event = "加入"
                elif down >= 3 and code in managed and code not in protect:
                    db.remove_watchlist(code, automatic=True)
                    del managed[code]
                    event = "移除"
                else:
                    continue
                actions.append(dict(
                    code=code,
                    name=r["name"],
                    event=event,
                    detail=f"分组排名 {old.get('rank', '—')} → {rank}，连续 {up or down} 个完整批次",
                ))
        data.update(ranked=ranked, day=day, batch=batch, basis=basis)
        db.save_state("watch:auto", data)
        _record_run(db, "ok", f"分组排名 · 完整 {len(rows)} 只 · 调整 {len(actions)} 只", actions)
