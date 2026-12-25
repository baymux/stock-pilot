"""回测换手按买入、卖出时的实际入账金额累计，交易展示精度不能改变结果。"""
import unittest

from backend.backtest import run_portfolio_backtest
from test_workspace_v31 import sample


class TurnoverPrecisionTests(unittest.TestCase):
    def test_round_trips_and_open_positions(self):
        bars = sample()
        for code, etf in (("600011", False), ("510300", True)):
            with self.subTest(code=code):
                book = {code: dict(code=code, name=code, bars=bars, is_etf=etf)}
                params = dict(initial_cash=20000, warmup_bars=65, slippage_bps=5,
                              daily_caps={bar["time"]: 1 for bar in bars}, max_pos_pct=0.2,
                              daily_scores={bar["time"]: {code: 80} for bar in bars})
                result = run_portfolio_backtest(book, audit=True, **params)
                fills = [x for x in result["execution_audit"] if x["outcome"] == "fill"]
                self.assertEqual({x["side"] for x in fills}, {"BUY", "SELL"})
                self.assertTrue(result["ledger"][-1][3])
                amount = sum(round(x["qty"] * x["price"], 2) for x in fills)
                expected = round(amount * 100 / params["initial_cash"], 2)
                self.assertEqual(result["turnover_pct"], expected)
                normal = run_portfolio_backtest(book, **params)
                self.assertEqual(normal["turnover_pct"], expected)
