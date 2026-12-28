"""自动自选仅写入观察名单和调度状态，所有测试使用临时数据库。"""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend import auto_watch as aw, schedules
from backend.db import Database


class AutoWatchTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'watch.db'
        self.db = Database(self.path)
        self.addCleanup(lambda: self.db.close())
        for item in self.db.list_watchlist():
            self.db.remove_watchlist(item['code'], automatic=True)
        self.now = datetime(2026, 12, 24, 10, 0)
        clock = patch.object(aw.cal, 'now_cn', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        schedules.save(self.db, {'watch_auto_enabled': True})

    def apply(self, scores, risks=(), advance=True):
        if advance:
            self.now += timedelta(minutes=10)
        rows = {c: dict(code=c, name=c, etf=c.startswith('5'), score=s,
                        stamp=str(self.now), blocked=c in risks) for c, s in scores.items()}
        with self.db.transaction(immediate=True):
            aw._apply(self.db, rows, self.db.get_risk_config(), str(self.now.date()))

    def codes(self):
        return {w['code'] for w in self.db.list_watchlist()}

    def test_rank_cap_entry_and_no_trading(self):
        schedules.save(self.db, {'watch_auto_limit': 2})
        self.db.add_watchlist('600519', '手动', False)
        self.apply({'600519': 20, '510300': 90, '600036': 80, '601318': 70,
                    '510500': 99, '600000': 69}, risks=['510500'])
        self.assertEqual(self.codes(), {'600519', '510300', '600036'})
        self.assertEqual(len(aw.summary(self.db)['latest']['actions']), 2)
        self.assertFalse(self.db.list_orders() or self.db.list_positions() or self.db.list_holdings())
        self.assertFalse(self.db.get_risk_config()['auto_pilot_enabled'])

    def test_exit_requires_two_distinct_weak_quotes_and_survives_restart(self):
        self.apply({'510300': 70})
        self.apply({'510300': 59})
        self.apply({'510300': 59}, advance=False)
        self.db.close()
        self.db = Database(self.path)
        self.assertEqual(self.codes(), {'510300'})
        self.apply({'510300': 58})
        self.assertEqual(aw.summary(self.db)['latest']['actions'][0]['event'], '移除')
        self.db.close()
        self.db = Database(self.path)
        self.assertFalse(self.codes())

    def test_missing_or_recovered_quote_breaks_weak_streak(self):
        self.apply({'510300': 80})
        self.apply({'510300': 59})
        self.apply({})
        self.apply({'510300': 55})
        self.apply({'510300': 60})
        self.apply({'510300': 95}, risks=['510300'])
        self.assertIn('510300', self.codes())
        self.apply({'510300': 95}, risks=['510300'])
        self.assertFalse(self.codes())

    def test_manual_pin_and_removal(self):
        rows = {'510300': 86, '600036': 88}
        self.apply(rows)
        self.db.add_watchlist('510300', '固定', True)
        self.db.remove_watchlist('600036')
        self.apply({'510300': 0, '600036': 99})
        self.apply({'510300': 0, '600036': 99})
        self.assertEqual(self.codes(), {'510300'})
        self.assertFalse(aw.summary(self.db)['managed'])
        self.now += timedelta(days=1)
        self.apply(rows)
        self.assertEqual(self.codes(), set(rows))

    def test_active_plan_and_both_books_protected(self):
        self.apply({'510300': 70, '600036': 88, '601318': 92})
        self.db.save_operation_plan(dict(code='510300', plan_date=str(self.now.date()), current_price=4, buy_low=3, buy_high=5))
        self.db.upsert_position(dict(code='600036', name='样本', is_etf=False, qty=100, avg_cost=9,
                                     bought_date='2026-12-23'))
        self.db.create_or_add_holding(code='601318', name='样本', is_etf=False, qty=100, price=2)
        for _ in range(2):
            self.apply({'510300': 0, '600036': 0, '601318': 0})
        self.assertEqual(self.codes(), {'510300', '600036', '601318'})

    def test_bad_rules_rollback_and_stopped_or_closed_skips(self):
        for params in [dict(watch_auto_enter=40), dict(watch_auto_limit=True),
                       dict(watch_auto_interval_sec=299), dict(watch_auto_exit=70)]:
            with self.assertRaises(ValueError):
                schedules.save(self.db, dict(params, watch_auto_enabled=False))
        self.assertTrue(aw.summary(self.db)['enabled'])
        self.assertFalse(schedules.claim(self.db, aw.JOB, self.now.replace(hour=12)))
        self.db.save_risk_config({'emergency_stop': True})
        self.assertFalse(schedules.claim(self.db, aw.JOB, self.now))

    def test_atomic_changes_and_history(self):
        with patch.object(schedules, 'finish', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.apply({'510300': 99})
        self.assertFalse(self.codes() or aw.summary(self.db)['managed'])

    def test_schedule_skips_when_feed_unavailable(self):
        self.apply({'600036': 95})
        with patch.object(aw, '_load', return_value=None):
            schedules.local_tick(SimpleNamespace(db=self.db), aw.JOB)
        self.assertEqual(aw.summary(self.db)['latest']['state'], 'failed')
        self.assertEqual(self.codes(), {'600036'})

    def test_pause_during_scan_invalidates_pending_changes(self):
        sample = dict(code='510300', bars=[])
        def pause(*args):
            schedules.save(self.db, dict(watch_auto_enabled=False))
            return dict(code='510300', name='样本', stamp=str(self.now), etf=True, score=90, blocked=False)
        with patch.object(aw, 'POOL', {'510300': {}}), patch.object(aw, '_load', return_value=sample), \
                patch.object(aw, 'market_trend', return_value={'mode': 'normal'}), \
                patch.object(aw.market, 'evaluate_quote_freshness', return_value={'state': 'live'}), \
                patch.object(aw, '_score', side_effect=pause):
            self.assertEqual(schedules.local_tick(SimpleNamespace(db=self.db), aw.JOB), '')
        self.assertFalse(self.codes())

    def test_scheduler_adds_and_removes_without_browser(self):
        def score(*args):
            return dict(code="510300", name="样本", stamp=str(self.now), etf=True,
                        score=84 if self.now.minute == 0 else 42, blocked=False)
        with patch.object(aw, 'POOL', {'510300': {}}), patch.object(aw, '_load', return_value={'bars': []}), \
                patch.object(aw, 'market_trend', return_value={'mode': 'normal'}), \
                patch.object(aw.market, 'evaluate_quote_freshness', return_value={'state': 'live'}), \
                patch.object(aw, '_score', side_effect=score):
            for minute, expected in [(0, 1), (10, 1), (11, 1), (20, 0)]:
                self.now = self.now.replace(minute=minute)
                self.assertEqual(schedules.local_tick(SimpleNamespace(db=self.db), aw.JOB), '')
                self.assertEqual(len(self.codes()), expected)
        runs = self.db.read_state("runs:watch_auto")["rows"]
        self.assertEqual(len(runs), 3)
        self.assertEqual([a['event'] for r in reversed(runs) for a in r.get("actions", [])], ['加入', '移除'])
        self.assertEqual(self.db.list_orders(), [])

    def test_scan_relaxes_partial_core_pool_threshold(self):
        pool_5 = {c: dict(code=c, name=c, is_etf=False) for c in ('510300', '600036', '601318', '601398', '601288')}
        def fake_load(_db, code):
            if code == '601288':
                return None  # 1/5 missing -> 80% valid should still proceed
            return dict(code=code, name=code, is_etf=(code == '510300'), bars=[])
        def fake_score(m, _regime, _cfg, meta=None):
            return dict(
                code=m['code'], name=m['code'], etf=m['is_etf'],
                score=82.0 if m['code'] == '601398' else 55.0,
                blocked=False, stamp=str(self.now), price=5.5, lot_cost=555.0,
                sources=(meta or {}).get('sources', ['核心池']),
            )
        with patch.object(aw, 'POOL', pool_5), \
                patch.object(aw, '_load', side_effect=fake_load), \
                patch.object(aw, 'market_trend', return_value={'mode': 'normal'}), \
                patch.object(aw.market, 'evaluate_quote_freshness', return_value={'state': 'live'}), \
                patch.object(aw, '_score', side_effect=fake_score), \
                patch.object(aw, '_ai_review_candidates', return_value=None):
            aw.scan(self.db, manual=False)
        latest = aw.summary(self.db)['latest']
        self.assertEqual(latest['state'], 'ok')
        self.assertIn('601398', self.codes())
        self.assertNotIn('601288', self.codes())

    def test_affordable_filter_skips_expensive_lot(self):
        self.now += timedelta(minutes=10)
        rows = {
            '600519': dict(code='600519', name='贵州茅台', etf=False, score=95.0, blocked=False,
                           stamp=str(self.now), price=1500.0, lot_cost=150005.0, sources=['核心池']),
            '601398': dict(code='601398', name='工商银行', etf=False, score=76.0, blocked=False,
                           stamp=str(self.now), price=6.2, lot_cost=625.0, sources=['核心池']),
            '512800': dict(code='512800', name='银行ETF', etf=True, score=74.0, blocked=False,
                           stamp=str(self.now), price=0.92, lot_cost=92.01, sources=['核心池']),
        }
        with self.db.transaction(immediate=True):
            aw._apply(self.db, rows, self.db.get_risk_config(), str(self.now.date()), budget_cap=3000.0)
        self.assertEqual(self.codes(), {'601398', '512800'})
        self.assertIn('预算≤¥3000(筛掉1)', aw.summary(self.db)['latest']['note'])

    def test_ai_review_drops_vetoed_and_records_reason(self):
        self.now += timedelta(minutes=10)
        rows = {
            '601398': dict(code='601398', name='工商银行', etf=False, score=85.0, blocked=False,
                           stamp=str(self.now), price=6.2, lot_cost=625.0, sources=['核心池']),
            '300059': dict(code='300059', name='东方财富', etf=False, score=66.0, blocked=False,
                           stamp=str(self.now), price=22.0, lot_cost=2205.0, sources=['统一选股池', 'AI推荐记录']),
        }
        self.db.upsert_llm_model({
            'id': 'm_test', 'alias': 'TestLLM', 'provider': 'openai',
            'model': 'gpt-test', 'api_key': 'sk-test', 'base_url': 'https://example.com', 'make_default': True,
        })
        fake_reply = {
            'ok': True, 'model_alias': 'TestLLM',
            'content': '{"market_view":"震荡偏防守","decisions":[{"code":"601398","action":"drop","confidence":82,"reason":"短期高位回调"},{"code":"300059","action":"keep","confidence":88,"reason":"多源共振放量"}]}',
        }
        with patch.object(aw.llm, 'call_llm', return_value=fake_reply):
            ai_res = aw._ai_review_candidates(self.db, rows, {}, self.db.get_risk_config(), 3000.0, {'mode': 'normal'})
        self.assertIsNotNone(ai_res)
        with self.db.transaction(immediate=True):
            aw._apply(self.db, rows, self.db.get_risk_config(), str(self.now.date()), ai_reviews=ai_res, budget_cap=3000.0)
        self.assertEqual(self.codes(), {'300059'})
        mgd = aw.summary(self.db)['managed']['300059']
        self.assertEqual(mgd['ai_reason'], '多源共振放量')
        self.assertEqual(mgd['ai_confidence'], 88)
        self.assertEqual(aw.summary(self.db)['last_ai_view'], '震荡偏防守')

    def test_collect_candidates_and_sync_pipeline_picks(self):
        from backend import pipeline, selection_pool
        self.db.save_state(selection_pool.LATEST, {'rows': [
            {'code': '002212', 'name': '天融信', 'is_etf': False, 'blocked': False, 'reason': '资金流入'},
        ]})
        self.db.save_prompt_stock_picks([{
            'job_id': 'j1', 'prompt_key': 'p1', 'prompt_label': '板块主线', 'prompt_category': '板块主线',
            'prompt_style': 'short', 'code': '002212', 'name': '天融信',
            'recommended_at': '2026-12-24 10:00:00', 'snapshot_at': '2026-12-24 10:00:00',
            'rec_price': 8.5, 'basis': '龙头承接', 'conclusion': '', 'risks': [], 'model_name': 'm1',
        }])
        self.db.save_state(pipeline.PIPELINE_JOBS, {'rows': [{
            'id': 'p1', 'status': 'ok', 'stages': [
                {}, {}, {'data': {'kept': [{'code': '002212', 'name': '天融信', 'price': 8.5, 'reason': '三层共振'}]}}, {}
            ],
        }]})
        cands, _core = aw._collect_candidates(self.db, self.db.get_risk_config())
        self.assertIn('002212', cands)
        self.assertIn('统一选股池', cands['002212']['sources'])
        self.assertIn('AI推荐记录', cands['002212']['sources'])
        self.assertIn('一键投研留精', cands['002212']['sources'])

        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 3000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 2000 WHERE id = 1")
        added = aw.sync_pipeline_picks(self.db, [
            {'code': '600519', 'name': '贵州茅台', 'price': 1500.0, 'reason': '太贵跳过'},
            {'code': '002212', 'name': '天融信', 'price': 8.5, 'reason': '预算内留精'},
        ])
        self.assertEqual([x['code'] for x in added], ['002212'])
        self.assertIn('002212', self.codes())
        self.assertNotIn('600519', self.codes())

    def test_manual_scan_works_when_market_closed(self):
        with patch.object(aw, 'POOL', {'510300': {'code': '510300', 'name': '沪深300ETF', 'is_etf': True}}), \
                patch.object(aw, '_load', return_value={'code': '510300', 'name': '沪深300ETF', 'is_etf': True, 'bars': []}), \
                patch.object(aw, 'market_trend', return_value={'mode': 'normal'}), \
                patch.object(aw.market, 'evaluate_quote_freshness', return_value={'state': 'closed'}), \
                patch.object(aw, '_score', return_value=dict(
                    code='510300', name='沪深300ETF', etf=True, score=78.0,
                    blocked=False, stamp=str(self.now), price=3.9, lot_cost=390.1, sources=['核心池'],
                )), \
                patch.object(aw, '_ai_review_candidates', return_value=None):
            aw.scan(self.db, manual=True)
        self.assertEqual(aw.summary(self.db)['latest']['state'], 'ok')
        self.assertIn('510300', self.codes())
