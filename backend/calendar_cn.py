# -*- coding: utf-8 -*-
from __future__ import annotations

"""A 股交易日历与市场时区模块（v1.3）。

特点：
  - 统一使用北京时间（Asia/Shanghai, UTC+8）判断交易阶段。
  - 内置 2025–2027 年 A 股法定节假日休市集合；超出已知年份时返回 calendar_known=False，
    保守判定为不可自动推进/解锁。
"""

from datetime import date, datetime, timedelta, timezone
from typing import Any

CN_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

# 中国大陆 A 股法定节假日休市日期（不含常规周末，仅工作日休市日）
CN_HOLIDAYS: dict[int, set[str]] = {
    2025: {
        "2025-01-01",
        "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-03", "2025-02-04",
        "2025-04-04",
        "2025-05-01", "2025-05-02", "2025-05-05",
        "2025-06-02",
        "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-06", "2025-10-07", "2025-10-08",
    },
    2026: {
        "2026-01-01", "2026-01-02",
        "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-23",
        "2026-04-06",
        "2026-05-01", "2026-05-04", "2026-05-05",
        "2026-06-19",
        "2026-09-25",
        "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    },
    2027: {
        "2027-01-01",
        "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
        "2027-04-05",
        "2027-05-03", "2027-05-04", "2027-05-05",
        "2027-06-09",
        "2027-09-15",
        "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
    },
}


def now_cn() -> datetime:
    return datetime.now(CN_TZ)


def _to_cn_dt(dt: datetime | None) -> datetime:
    if dt is None:
        return now_cn()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=CN_TZ)
    return dt.astimezone(CN_TZ)


def is_calendar_known(d: date) -> bool:
    return d.year in CN_HOLIDAYS


def is_trading_day(d: date) -> bool:
    """判断某自然日是否为 A 股交易日（未知年份保守返回 False）。"""
    if not is_calendar_known(d):
        return False
    if d.weekday() >= 5:
        return False
    return d.strftime("%Y-%m-%d") not in CN_HOLIDAYS[d.year]


def next_trading_day(d: date) -> date | None:
    """向后寻找下一个 A 股交易日；若进入未知年份返回 None（不盲目推进）。"""
    cur = d + timedelta(days=1)
    for _ in range(30):
        if not is_calendar_known(cur):
            return None
        if is_trading_day(cur):
            return cur
        cur += timedelta(days=1)
    return None


def get_trading_phase(dt: datetime | None = None) -> dict[str, Any]:
    """返回当前北京时间的 A 股交易阶段与日历状态。"""
    cn_dt = _to_cn_dt(dt)
    d = cn_dt.date()
    known = is_calendar_known(d)
    trading_day = is_trading_day(d)
    nxt = next_trading_day(d) if known else None
    hm = cn_dt.hour * 100 + cn_dt.minute

    if not known:
        phase = "calendar_unknown"
        label = f"日历未知（{d.year} 年未收录，保守暂停自动推进）"
        in_session = False
    elif not trading_day:
        phase = "non_trading_day"
        label = "休市日（周末或法定节假日）"
        in_session = False
    else:
        # 尾盘 14:30 为本地复核窗口。集合竞价不使用连续竞价的成交信号。
        for end, phase, label in (
            (915, "pre_open", "盘前准备"),
            (925, "opening", "开盘集合竞价"),
            (930, "pre_trade", "等待连续竞价"),
            (1130, "morning", "早盘"),
            (1300, "lunch", "午间休市"),
            (1430, "afternoon", "午后"),
            (1457, "late", "尾盘"),
            (1500, "closing", "收盘集合竞价"),
            (2400, "closed", "已收盘"),
        ):
            if hm < end:
                break
        in_session = phase in ("morning", "afternoon", "late")

    return {
        "timezone": "Asia/Shanghai",
        "market_time": cn_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "market_date": d.strftime("%Y-%m-%d"),
        "calendar_known": known,
        "is_trading_day": trading_day,
        "phase": phase,
        "phase_label": label,
        "in_trading_session": in_session,
        "next_trading_day": nxt.strftime("%Y-%m-%d") if nxt else None,
    }


def is_cn_trading_time(dt: datetime | None = None) -> bool:
    """判断当前是否处于 A 股连续竞价交易时段（不含集合竞价、午休与非交易日）。"""
    return bool(get_trading_phase(dt)["in_trading_session"])


def market_open(t: datetime) -> bool:
    return is_trading_day(t.date()) and (
        "09:30" <= t.strftime("%H:%M") < "11:30"
        or "13:00" <= t.strftime("%H:%M") < "14:57"
    )


def radar_open(t: datetime) -> bool:
    return market_open(t) or (
        is_trading_day(t.date()) and "14:57" <= t.strftime("%H:%M") < "15:00"
    )


def fetch_szse_month_calendar(year: int, month: int, timeout: int = 8) -> dict[str, Any]:
    """只读校验深交所官方月历（含缺行、重日、非法/缺失 jybz 完整性校验；缺月绝不推断）。"""
    import calendar
    import json
    import urllib.request

    y_i = int(year)
    m_i = int(month)
    ym = f"{y_i:04d}-{m_i:02d}"
    expected_days = calendar.monthrange(y_i, m_i)[1]
    url = f"https://www.szse.cn/api/report/exchange/onepersistenthour/monthList?month={ym}"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.szse.cn/"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            return {
                "ok": False,
                "month": ym,
                "open_days": 0,
                "total_days": 0,
                "expected_days": expected_days,
                "diff": [],
                "issues": ["深交所返回空月历"],
                "error": "深交所尚未返回该月日历；不能推断全月休市或全月照常交易。",
            }
        diffs: list[dict[str, Any]] = []
        issues: list[str] = []
        seen_dates: set[str] = set()
        open_cnt = 0
        for r in rows:
            if not isinstance(r, dict):
                issues.append("存在非对象记录")
                continue
            jyrq = str(r.get("jyrq") or "")[:10]
            jybz_raw = r.get("jybz")
            jybz = "" if jybz_raw is None else str(jybz_raw).strip()
            if not jyrq or not jyrq.startswith(ym):
                issues.append(f"非法或跨月日期：{jyrq or '空'}")
                continue
            if jyrq in seen_dates:
                issues.append(f"重复日期：{jyrq}")
                continue
            try:
                d = datetime.strptime(jyrq, "%Y-%m-%d").date()
            except Exception:
                issues.append(f"日期格式错误：{jyrq}")
                continue
            if jybz not in ("0", "1"):
                issues.append(f"日期 {jyrq} 缺少有效交易标志 jybz={jybz!r}")
                continue
            seen_dates.add(jyrq)
            remote_open = (jybz == "1")
            if remote_open:
                open_cnt += 1
            if is_calendar_known(d):
                local_open = is_trading_day(d)
                if local_open != remote_open:
                    diffs.append({"date": jyrq, "szse_open": remote_open, "local_open": local_open})
        if len(seen_dates) != expected_days:
            missing_n = max(0, expected_days - len(seen_dates))
            issues.append(f"月历天数不完整：有效去重 {len(seen_dates)} 天 / 应有 {expected_days} 天（缺 {missing_n} 天）")
        if issues:
            return {
                "ok": False,
                "month": ym,
                "total_days": len(seen_dates),
                "expected_days": expected_days,
                "open_days": open_cnt,
                "diff": diffs,
                "issues": issues[:10],
                "error": f"深交所月历完整性校验未通过：{'；'.join(issues[:3])}",
            }
        return {
            "ok": True,
            "month": ym,
            "total_days": len(seen_dates),
            "expected_days": expected_days,
            "open_days": open_cnt,
            "diff": diffs,
            "issues": [],
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "month": ym,
            "open_days": 0,
            "total_days": 0,
            "expected_days": expected_days,
            "diff": [],
            "issues": [str(exc)],
            "error": f"深交所月历校验失败：{exc}",
        }
