"""仅记录本机监控进程的采样覆盖。缺失时段不推算，代码变化另起一组。"""

from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from . import calendar_cn as cal

SLOTS = ("pre", "am", "lunch", "pm", "close")


def build_id():
    root = Path(__file__).resolve().parents[1]
    digest = sha256()
    for path in sorted((root / "backend").glob("*.py")):
        digest.update(path.name.encode())
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:16]


BUILD = build_id()


def slot(t):
    t = t.astimezone(cal.CN_TZ) if t.tzinfo else t.replace(tzinfo=cal.CN_TZ)
    if not cal.is_calendar_known(t.date()):
        return "unknown"
    if not cal.is_trading_day(t.date()):
        return "holiday"
    hhmm = t.hour * 100 + t.minute
    if 800 <= hhmm < 930:
        return "pre"
    if 930 <= hhmm < 1130:
        return "am"
    if 1130 <= hhmm < 1300:
        return "lunch"
    if 1300 <= hhmm < 1500:
        return "pm"
    if 1500 <= hhmm:
        return "close"
    return "outside"


def sample_key(day):
    return f"observation:{BUILD}:{day}"


def record(db, now, state):
    name = slot(now)
    if name not in SLOTS:
        return
    key = sample_key(state["market_date"])
    data = db.read_state(key)
    evidence = data.get(name, {})
    fault = bool(state.get("fault") or state.get("quantity_mismatch"))
    if not evidence or (fault and not evidence.get("fault")):
        data[name] = {
            "first": evidence.get("first", state["market_time"]),
            "fault": fault,
        }
        db.save_state(key, data)


def coverage(db, now):
    day = now.astimezone(cal.CN_TZ).date() if now.tzinfo else now.date()
    days = []
    cursor = day
    while len(days) < 20 and cal.is_calendar_known(cursor):
        if cal.is_trading_day(cursor):
            samples = db.read_state(sample_key(cursor))
            missing = [s for s in SLOTS if s not in samples]
            days.append(
                {
                    "date": str(cursor),
                    "missing": missing,
                    "fault": any(v.get("fault") for v in samples.values()),
                }
            )
        cursor -= timedelta(days=1)
    consecutive = 0
    for row in days:
        if row["missing"]:
            # 当天尚未收盘时，展示上一个完整交易日为止的连续记录。
            if row["date"] == str(day) and slot(now) != "close":
                continue
            break
        consecutive += 1
    return {"build": BUILD, "days": days, "consecutive": consecutive, "target": 20}
