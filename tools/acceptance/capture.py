"""获取固定研究样本。仅读公共日线，不读取用户的自选、账户或密钥。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend import market
from backend.db import Database

from .study import validate

UNIVERSE = {
    "etf": ("510300", "510500", "159915", "510880"),
    "stock": ("600036", "600000", "601318", "000001", "300059"),
    "index": ("000300", "000905"),
}


def fetch(count):
    book = {}
    db = Database(":memory:")
    try:
        for pool, codes in UNIVERSE.items():
            for code in codes:
                row = (
                    market.fetch_csi_index_klines(db, code, count)
                    if pool == "index"
                    else market._fetch_tencent_daily_klines(code, count)
                )
                if len(row["bars"]) != count:
                    raise ValueError(
                        f"{code} 预期 {count} 根，实际 {len(row['bars'])} 根"
                    )
                book[code] = {
                    "name": row.get("name", code),
                    "bars": row["bars"],
                    "source": row["source"],
                    "adjust": row.get("adjust"),
                    "pool": pool,
                    "is_etf": pool == "etf",
                }
    finally:
        db.close()
    dates = validate(book)
    now = market.now_cn()
    if dates[-1] > now.date().isoformat() or (
        dates[-1] == now.date().isoformat() and now.hour < 15
    ):
        raise ValueError("包含未收盘或未来日期，未生成快照")
    return {"as_of": now.isoformat(), "instruments": book}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--days", type=int, default=500)
    args = parser.parse_args()
    if not 150 <= args.days <= 500:
        parser.error("样本长度需为 150 至 500 个交易日")
    if args.output.exists():
        parser.error("请为新快照选择未使用的文件名")
    content = json.dumps(fetch(args.days), ensure_ascii=False, allow_nan=False)
    with args.output.open("x", encoding="utf-8") as handle:
        handle.write(content)
