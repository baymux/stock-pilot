"""手工成交登记。行情复核不持有写锁，锁内再次检查版本并一次性记账。"""
from datetime import datetime
import uuid

from . import market, profiles
from .config import calc_fee, is_etf_code, normalize_code


def _time(body, now):
    day = body.get("bought_date") or str(body.get("filled_at") or "")[:10] or now.date().isoformat()
    raw = body.get("filled_at") or (day + now.strftime(" %H:%M:%S"))
    try:
        stamp = datetime.fromisoformat(raw)
        if stamp > now or stamp.date().isoformat() != day:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("成交日期或时间无效，请核对实际成交时间") from None
    return stamp.strftime("%Y-%m-%d %H:%M:%S")


def _approval(ctx, body, code, qty, price, stamp, recheck):
    pid = int(body.get("plan_id") or 0)
    saved = ctx.db.get_operation_plan_by_id(pid)
    if (not saved or saved["status"] != "active" or saved["code"] != code or
            saved["plan_date"] != stamp[:10] or body.get("account_type", "real") != "real"):
        raise ValueError("计划已结束或与本次登记不符，请核对日期、代码和账户")
    original = saved["creation_snapshot"]
    if (original.get("revision") != int(body.get("revision") or pid) or
            any(body.get(k) and body[k] != original.get(k) for k in ("style", "profile", "decision_id"))):
        raise ValueError("计划版本或偏好已变化，请重新确认")
    progress = ctx.db.plan_progress(pid)
    if qty + progress["qty"] > saved["suggested_qty"] or price > original["price"] or price < saved["buy_low"]:
        raise ValueError("超出原计划剩余股数或价格范围，可另行补录实际成交")
    current = recheck(ctx, [saved])[0]
    dc = current["decision_contract"]
    if not dc["allow_new_buy"] or qty > dc["allowed_qty"] or price > dc["price"]:
        raise ValueError(dc["blocked_reason"] or "超出当前许可，请重新核对计划")
    return saved, current


def register(ctx, body, recheck, holding_id=None, *, reconciled=False):
    db = ctx.db
    pid = int(body.get("plan_id") or 0)
    linked = bool(pid or body.get("from_plan"))
    deviation_pid = int(body.get("deviation_plan_id") or 0)
    if deviation_pid and (linked or body.get("deviation") is not True or not body.get("filled_at")
                          or not str(body.get("note") or "").strip() or body.get("confirmed") is not True):
        raise ValueError("请单独确认偏差成交，并填写成交时间和原因")
    if linked and (not pid or holding_id):
        raise ValueError("请从已确认计划登记")
    key = str(body.get("request_id") or ("plan-" + str(pid) if linked else uuid.uuid4().hex))
    if len(key) > 128:
        raise ValueError("登记编号无效")
    payload = dict(body, holding_id=holding_id)
    prior = db.receipt(key, payload)
    if prior:
        return prior
    stamp = _time(body, market.now_cn().replace(tzinfo=None))
    price = float(body.get("price") or 0)
    qty = int(body.get("qty") or 0)
    if qty <= 0 or qty != float(body["qty"]) or not 0 < price < 1e8 or price != round(price, 4):
        raise ValueError("请填写正整数股数及有效成交价格")
    fee = profiles.budget_limit(body["fee"]) if body.get("fee") not in (None, "") else None
    code = normalize_code(body.get("code", ""))
    if not holding_id and (len(code) != 6 or not code.isdigit()):
        raise ValueError("请输入有效的 6 位股票/ETF 代码")
    account = body.get("account_type") or "real"
    if account not in ("real", "paper"):
        raise ValueError("账户类型无效")
    if linked:
        saved, current = _approval(ctx, body, code, qty, price, stamp, recheck)
    with db.transaction(immediate=True):
        prior = db.receipt(key, payload)
        if prior:
            return prior
        if deviation_pid:
            original_plan = db.get_operation_plan_by_id(deviation_pid)
            if (not original_plan or original_plan["code"] != code or account != "real" or holding_id
                    or original_plan["plan_date"] != stamp[:10]):
                raise ValueError("偏差补录须与原计划的代码、日期和实盘账户一致")
            if not reconciled and original_plan["status"] == "active":
                db.update_operation_plan_status(deviation_pid, "cancelled")
        before = db.get_real_account()
        cfg = db.get_risk_config()
        if linked:
            dc = current["decision_contract"]
            progress = current["progress"]
            original = saved["creation_snapshot"]
            if (db.get_operation_plan_by_id(pid) != saved or db.plan_progress(pid) != progress
                    or before["account_version"] != dc["account_version"]
                    or profiles.fingerprint(cfg) != dc["risk_version"]
                    or market.now_cn().strftime("%Y-%m-%d %H:%M:%S") >= dc["valid_until"]):
                raise ValueError("已有新登记、账户变化或报价到期，请重新核验")
            if dc.get("basket"):
                cache = db.get_kline_cache("manual_screen:" + dc["pool_key"])
                if not cache or cache[0]["id"] != dc["snapshot_id"]:
                    raise ValueError("筛选批次变化，请刷新计划")
            if progress["qty"]:
                holding = db.get_holding(progress["holding_id"])
                if not holding or holding["qty"] != progress["qty"] + original.get("held_qty", 0):
                    raise ValueError("原计划关联持仓已变动，请重新核对")
        if holding_id:
            h = db.get_holding(holding_id)
            if not h or h["bought_date"] > stamp[:10]:
                raise ValueError("持仓或成交日期无效")
            if body.get("action", "").upper() in ("SELL", "TRIM") and qty > db.available_to_sell(h, stamp[:10]):
                raise ValueError("超过该日可卖股数，自记账本按隔日可卖核对")
            result = db.record_holding_trade(holding_id, body.get("action"), qty, price,
                                             str(body.get("reason") or ""), actual_fee=fee, filled_at=stamp)
        else:
            etf = saved["is_etf"] if linked else is_etf_code(code)
            fee = calc_fee(qty*price, "BUY", etf, cfg) if fee is None else fee
            amount = round(qty*price+fee, 2)
            if linked and (amount > dc["max_amount_yuan"] or
                           round(amount+progress["amount"], 2) > original["max_amount_yuan"]):
                raise ValueError("实际费用超出计划含费余额，请按偏差补录")
            if account == "real" and amount > before["cash"]:
                raise ValueError("可用现金不足，请先核对出入金")
            name = saved["name"] if linked else str(body.get("name") or code)
            stop = saved["stop_loss"] if linked else float(body.get("stop_loss") or 0)
            if not stop:
                stop = round(price*(1-cfg.get("default_stop_loss_pct", 3)/100), 3 if etf else 2)
            source = "receipt" if reconciled else "plan" if linked else "deviation" if body.get("deviation") else "manual"
            if source == "deviation" and not str(body.get("note") or "").strip():
                raise ValueError("请在备注填写偏差原因")
            holding = db.create_or_add_holding(code=code, name=name, is_etf=etf, price=price, qty=qty,
                       stop_loss=stop, bought_date=stamp[:10], note=str(body.get("note") or ""),
                       account_type=account, plan_id=pid or deviation_pid or None, actual_fee=fee, filled_at=stamp, source_kind=source)
            result = dict(holding=holding, qty=qty, action="BUY", fee=fee)
            if linked and db.plan_progress(pid)["qty"] == saved["suggested_qty"]:
                db.update_operation_plan_status(pid, "done")
        log = db.list_holding_logs(result["holding"]["id"], 1)[0]
        after = db.get_real_account()
        if after["deposited_capital"] != before["deposited_capital"]:
            raise ValueError("可用现金不足，请先核对出入金")
        db.record_review("fill", log["id"], dict(log=log, before=before, after=after,
                         decision=current["decision_contract"] if linked else original_plan["creation_snapshot"] if deviation_pid else None))
        pnl = result.get("net_pnl")
        result.update(ok=True, request_id=key, log_id=log["id"], message=f"已登记 {qty} 股，费用 {result['fee']:.2f} 元"
                      + (f"，已实现净盈亏 {pnl:+.2f} 元" if pnl is not None else ""))
        return db.receipt(key, payload, result)


def journal(db):
    with db.transaction():
        plans = db.list_operation_plans(limit=100)
        for p in plans:
            p["progress"] = db.plan_progress(p["id"])
        return dict(account=db.get_real_account(), plans=plans, **db.real_journal(),
                    corrections=db.reviews("correction"), activities=db.reviews("account"))
