"""实盘条件单只生成核对参数。分时预案不含下单股数，也不写入成交账本。"""
from datetime import date

from . import market, profiles
from .autotrade import build_ths_condition_cards
from .calendar_cn import get_trading_phase, next_trading_day
from .plans import review_plan

# 截止时刻、场景和核对项。集合竞价缺少虚拟匹配数据，只能作准备。
WINDOWS = (
    ("opening", "集合竞价", "09:15–09:25", "09:25", "核对竞价参考价、匹配量和跳空幅度。等待连续竞价报价，不沿用昨收量能。"),
    ("morning", "早盘", "09:30–11:30", "11:30", "开盘满 5 分钟后核对前五日同刻量、价格区间和可用现金。线性估算仅供参考。"),
    ("afternoon", "午后", "13:00–14:30", "14:30", "等午后新报价，重新核对剩余现金与未成交委托。量速不计午休。"),
    ("late", "尾盘", "14:30–14:57", "14:57", "检查当日累计量、剩余额度及重复委托。进入收盘竞价前重新核对。"),
    ("closing", "收盘竞价", "14:57–15:00", "15:00", "仅查看预案，核对收盘匹配结果和当日成交，连续竞价参数已失效。"),
    ("overnight", "隔夜单", "下一交易日", "", "先核对收盘价、未成交委托和次日可用资金。夜市委托时间和适用品种以券商为准，次日重验。"),
)


def windows(cal):
    phase = cal["phase"]
    focus = {"pre_open": "opening", "pre_trade": "morning", "lunch": "afternoon"}.get(phase, phase)
    if phase in ("non_trading_day", "closed", "calendar_unknown"):
        focus = "overnight"
    result = []
    for key, title, span, end, hint in WINDOWS:
        today = cal["is_trading_day"] and cal["market_time"][11:16] < end
        if key == "overnight":
            today = cal["is_trading_day"] and phase == "pre_open"
        target = cal["market_date"] if today else cal["next_trading_day"]
        result.append(dict(key=key, title=title, span=span, hint=hint, date=target,
                           selected=key == focus, live=cal["in_trading_session"] and key == phase))
    return result


def drafts(screen, cal):
    if not cal["calendar_known"]:
        return []
    cp = screen["capital_plan"]
    rows = []
    for h in cp["existing_holdings_actions"]:
        rows.append(dict(code=h["code"], name=h["name"], label="持仓复核",
                         note=h["one_line_action"], detail="核对券商可卖数量及已有委托"))
    # 允许前一个交易日收盘数据用于跨日准备，绝不从旧报价生成买入许可。
    for item in screen["items"]:
        q = item.get("quote_freshness") or {}
        day = q.get("price_date")
        if (item.get("hard_veto") or item.get("suspended") or item.get("action") in ("SELL", "FORBID")
                or not day or q.get("state") not in ("live", "closed", "historical")
                or not item.get("buy_low") or not item.get("buy_high")):
            continue
        if day != cal["market_date"]:
            following = next_trading_day(date.fromisoformat(day))
            if not following or following.isoformat() < cal["market_date"]:
                continue
        check = item.get("profile_check") or {}
        note = item["decision_contract"].get("blocked_reason") or "到时重新核验价格、数量及费用"
        if check.get("volume_pace"):
            note = f"估算量速 {check['volume_pace']['ratio']:.2f} 倍 · " + note
        rows.append(dict(code=item["code"], name=item["name"], label="观察区间", note=note,
                         detail=(f"{day} 参考 ¥{item['buy_low']}–{item['buy_high']} · 一手含费约 ¥{item['lot_cost']:.2f}"
                                 f" · 止损参考 ¥{item['stop_loss']} · 目标参考 ¥{item['target_price']}")))
        if len(rows) >= len(cp["existing_holdings_actions"]) + 3:
            break
    return rows


def build(ctx, screen):
    db = ctx.db
    cards = build_ths_condition_cards(ctx, screen=screen)
    cal = get_trading_phase(market.now_cn())
    cfg = db.get_risk_config()
    version = db.get_real_account()["account_version"]
    ready = []
    from .execution_book import outstanding
    frozen = {o["code"] for o in outstanding(db)}
    reminders = []
    for card in cards:
        q = card.get("quote_freshness") or {}
        deadline = market.quote_deadline(q)
        if not cal["in_trading_session"] or not card.get("qty") or deadline <= cal["market_time"]:
            continue
        if cfg.get("emergency_stop") or card["code"] in frozen:
            continue
        if card["kind"] != "BUY_LIMIT":
            # 数量仅供对照，互斥方案和未知券商能力不可复制为等价委托。
            card["local_only"]=True
            card["summary"]="仅本地提醒 · 与同持仓其他退出方案互斥，券商条件能力未核实"
            card["copy_text"]=""
            reminders.append(card["code"])
        if card["kind"] == "BUY_LIMIT":
            dc = card["decision_contract"]
            if (cfg.get("emergency_stop") or not dc["allow_new_buy"] or dc["account_version"] != version
                    or dc["risk_version"] != profiles.fingerprint(cfg)):
                continue
        card["valid_until"] = deadline
        card["copy_text"] = f"{cal['phase_label']} · 仅供核对，未下单\n" + card["copy_text"]
        if card.get("local_only"):
            card["copy_text"]=""
        card["key"] = profiles.fingerprint([cal["phase"], card["id"], card["copy_text"], version,
                                            cfg, q["quote_time"], screen["profile"]])
        ready.append(card)
    return dict(calendar=cal, windows=windows(cal), drafts=drafts(screen, cal), ths_cards=ready,
                recent=[r["payload"] for r in db.reviews("condition_check", 5)])


def verify(ctx, screen, desk, key):
    db = ctx.db
    card = next((c for c in desk["ths_cards"] if c["key"] == key), None)
    if card and card.get("local_only"):
        raise ValueError("退出方案互斥，券商复合条件能力未核实，仅作本地提醒")
    if not card:
        raise ValueError("行情、时段、持仓或额度已变化，请核对更新后的条件单")
    record = dict(time=desk["calendar"]["market_time"], phase=desk["calendar"]["phase_label"],
                  name=card["name"], code=card["code"], badge=card["badge"], text=card["copy_text"])
    plan = None
    if card["kind"] == "BUY_LIMIT":
        # 复用单票核验和成交登记，不让自动清单覆盖用户已保存的同日计划。
        regime = screen["market_regime"]
        plan = review_plan(ctx, card["code"], dict(regime, max_pos_pct=regime["market_cap"]),
                           profile=screen["profile"], style=screen["style"], asset_type=screen["asset_type"],
                           budget=screen["usable_budget"])
        dc = plan["decision_contract"]
        if not dc["allow_new_buy"] or dc["decision_id"] != card["decision_contract"]["decision_id"]:
            raise ValueError(dc["blocked_reason"] or "单票核验与资金分配已变化，请重新核对")
    with db.transaction(immediate=True):
        cal = get_trading_phase(market.now_cn())
        if (cal["market_time"] >= card["valid_until"] or cal["phase"] != desk["calendar"]["phase"]
                or not cal["in_trading_session"]):
            raise ValueError("参考已过期，请等待新报价")
        if plan:
            if (dc["account_version"] != db.get_real_account()["account_version"]
                    or dc["risk_version"] != profiles.fingerprint(db.get_risk_config())):
                raise ValueError("账户或风控已变化，请重新核对")
            prior = db.get_active_plan_for_code(card["code"])
            if not prior or prior["plan_date"] != plan["plan_date"]:
                record["plan_id"] = db.save_operation_plan(plan)["id"]
            elif (prior.get("creation_snapshot") or {}).get("decision_id") == dc["decision_id"]:
                record["plan_id"] = prior["id"]
            else:
                record["kept_prior"] = True
        db.record_review("condition_check", key, record)
    return record
