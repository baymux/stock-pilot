"""持久化筛选差异、持仓风险周期与独立投递记录。"""
from __future__ import annotations

import time
from datetime import datetime


def record_pool(db, key, label, items, batch):
    changes = {"entered": [], "exited": [], "initialized": False, "batch": batch}
    valid = {x["code"]: x for x in items if x["quote_freshness"]["state"] == "live"}
    if not valid:
        return changes
    with db.transaction(immediate=True):
        old = db.get_pool_baseline(key)
        state = db.read_state("signals:" + key)
        if state.get("batch", 0) >= batch:
            return changes
        previous = state.get("codes", {})
        cold = old is None
        changes["initialized"] = cold
        members = dict(old or {})
        # 有效范围只包括本轮实际完成判断的代码。兼容旧版仅存成员名的基线。
        changes["unobserved"] = sorted(set(members) - set(valid))
        for code, row in sorted(valid.items()):
            qf = row.get("quote_freshness", {})
            prior = previous.get(code, {})
            if qf.get("quote_time", "") < prior.get("quote_time", ""):
                continue
            name = row.get("name", members.get(code, code))
            action = "FORBID" if row.get("hard_veto") else row.get("action", "OUT")
            member = action in ("BUY", "WAIT")
            was_member = code in members
            snapshot = {"name": name, "action": action, "quote_time": qf.get("quote_time", ""),
                        "strategy": key, "batch": batch, "version": 2, "reasons": row.get("reasons", [])}
            previous[code] = snapshot
            if member:
                members[code] = name
            else:
                members.pop(code, None)
            if cold:
                continue
            events = []
            if member != was_member:
                changes["entered" if member else "exited"].append({"code": code, "name": name})
                events.append(("POOL_ENTER", "进入观察池") if member else ("POOL_EXIT", "移出观察池"))
            if action in ("BUY", "SELL") and prior.get("action") != action:
                events.append((action + "_SIGNAL", "买点信号，待资金核验" if action == "BUY" else "卖出信号"))
            for kind, title in events:
                db.add_alert_event(event_type=kind, source_kind="screener", code=code, name=name,
                                   rule_name=label, quote_time=snapshot["quote_time"], title=title,
                                   price=row.get("last_price"), ref_price=row.get("stop_loss"),
                                   detail=" · ".join(snapshot["reasons"]), meta=snapshot)
        db.save_pool_baseline(key, members)
        db.save_state("signals:" + key, {"codes": previous, "batch": batch})
    return changes


def record_risks(db, alerts, checked, failed, now, channel, only_new):
    """只在有新证据时解除风险。提交事件和短时投递占用后再执行网络请求。"""
    current = {a["key"] for a in alerts}
    due = []
    with db.transaction(immediate=True):
        cycles = db.read_state("holding_cycles")
        latest = db.read_state("holding_evidence")
        ignored = set()
        for identity, item in checked.items():
            stamp = item.get("quote_freshness", {}).get("quote_time", "")
            if stamp < latest.get(identity, "") or ("quote_freshness" in item and not stamp):
                ignored.add(identity)
            else:
                latest[identity] = stamp
        db.save_state("holding_evidence", latest)
        failed = set(failed) | ignored
        for key, cycle in cycles.items():
            if not cycle["active"] or key in current or cycle["holding"] in failed:
                continue
            evidence = checked.get(cycle["holding"], {})
            cycle.update(active=False, recovered_at=now)
            db.add_alert_event(event_type="RECOVERED", code=cycle["code"], name=cycle["name"],
                               source_kind=cycle["source"], title="风险解除" if evidence else "持仓已结束",
                               state="recovered", price=evidence.get("last_price"),
                               quote_time=evidence.get("quote_freshness", {}).get("quote_time", ""),
                               meta={"trigger_id": cycle["id"]})
        for a in alerts:
            if a["holding"] in ignored:
                continue
            key = a["key"]
            cycle = cycles.get(key, {})
            if not cycle.get("active"):
                event_id = db.add_alert_event(
                    event_type="RE_TRIGGER" if cycle else a["event_type"], code=a["code"], name=a["name"],
                    source_kind=a["db_source_kind"], rule_name=a["rule_name"], severity=a["severity"],
                    price=a["price"], ref_price=a["ref_price"], peak_price=a["peak_price"],
                    quote_time=a["quote_time"], title=a["badge"], detail=a["headline"],
                    meta={"original_event_type": a["event_type"], "previous_id": cycle.get("id"),
                          "holding": a["holding"], "rule_version": 1})
                cycle = cycles[key] = dict(id=event_id, active=True, holding=a["holding"],
                                           code=a["code"], name=a["name"], source=a["db_source_kind"])
            cycle["checked_at"] = now
            a["event_id"] = cycle["id"]
            if channel and db.claim_delivery(cycle["id"], channel, time.time(), only_new):
                due.append(a)
        db.save_state("holding_cycles", cycles)
    return due
