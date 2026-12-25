"""独立临时库与合成模型响应，不使用真实密钥、模型、持仓或市场连接。"""
import json
import unittest
from copy import deepcopy
from datetime import timedelta
from unittest.mock import Mock, patch

from backend import llm, selection_pool as pool, selection_prompts as prompts, server
import test_selection_pool as base


def keyed(items):
    return {p["key"]: p for p in items}


class SelectionPrompts(unittest.TestCase):
    start = base.Selection.start
    quote = base.Selection.quote
    position = base.Selection.position
    screening = base.Selection.screening

    def setUp(self):
        base.Selection.setUp(self)
        self.call_llm = llm.call_llm
        self.model = self.start(patch.object(llm, "call_llm"))
        self.feed = self.start(patch.object(pool, "screen_recommendations", side_effect=self.data))

    def data(self, *a, **kw):
        data = self.screening()
        for i, row in enumerate(data["items"]):
            row.update(indicators=dict(ma5=10, ma10=10, ma20=10, ma60=9), pe_ttm=18,
                       chan_buy=True, ma_volume=True, news_positive=True, news_summary="公告待核",
                       component_scores=dict(short=80-i, mid=75, long=70+i, etf_rotation=72))
        return data

    def api(self, body=None):
        req = object.__new__(server.make_handler(self.ctx))
        req.path = "/api/selection" + ("/settings" if body is not None else "")
        req._send_json = Mock()
        if body is not None:
            req.headers = Mock()
            req.headers.get_content_type.return_value = "application/json"
            req._read_json_body = Mock(return_value=body)
            req.do_POST()
        else:
            req.do_GET()
        req._send_json.assert_called_once()
        return json.loads(json.dumps(req._send_json.call_args.args[0], allow_nan=False))

    def execute(self, manual=True):
        pool.execute(self.ctx, *pool.claim(self.db, self.now, manual))
        return self.api()

    def test_settings_old_payload_preserves_new_styles_and_validates_kind(self):
        old = dict(enabled=True, ai=False, times=["10:45"], groups=["value", "flow"])
        self.db.save_state(pool.CONFIG, old)
        d = self.api()
        self.assertEqual(len(d["prompts"]), 12)
        self.assertEqual(set(d["styles"]), {"pullback","short","mid","long","etf","balanced"})
        self.assertEqual(keyed(d["prompts"])["flow"]["kind"], "analysis")
        self.assertEqual(keyed(d["prompts"])["value"]["style"], "long")
        self.assertTrue(self.api(dict(old, prompt_styles={"value":"short"}))["ok"])
        self.assertEqual(self.api(old)["config"]["prompt_styles"]["value"], "short")
        for invalid in ({"value":"x"}, {"flow":"long"}, [], {"value":[]}, {"extra":"short"}):
            self.assertFalse(self.api(dict(old, prompt_styles=invalid))["ok"])
        self.assertEqual(self.api()["config"]["prompt_styles"]["value"], "short")

    def test_per_prompt_rules_and_history_no_model(self):
        a = self.execute()
        pa = keyed(a["run"]["prompts"])
        self.assertEqual(pa["value"]["codes"], ["600050", "600036"])
        self.assertIn("PE", pa["value"]["candidates"][0]["basis"])
        self.assertEqual(pa["structure"]["codes"], [])
        self.assertEqual(pa["structure"]["source"], "rules")
        self.assertTrue(pa["structure"]["candidates"])
        self.assertEqual(pa["market"]["status"], "no_data")
        pool.configure(self.db, dict(pool.DEFAULT, prompt_styles={"value":"short"}))
        b = self.execute()
        self.assertEqual(keyed(b["run"]["prompts"])["value"]["codes"], ["600036","600050"])
        self.assertEqual(b["run"]["rows"], a["run"]["rows"])
        self.assertEqual(b["past"][1]["prompts"], a["run"]["prompts"])
        self.assertIn("手动", b["books"]["books"]["stock"]["last"]["reason"])
        self.model.assert_not_called()

    def test_etf_style_excludes_stocks_stale_and_blocked_in_both_paths(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True, groups=["trend"], prompt_styles={"trend":"etf"}))
        data = self.data()
        for i, change in enumerate([dict(action="SELL"),dict(action="FORBID"),dict(hard_veto=True),
                                    dict(last_bar_date="2026-12-22", quote_freshness=dict(state="historical")),
                                    dict(market_time=str(self.now - timedelta(seconds=300)))]):
            data["items"].append(dict(data["items"][0], code=str(510310+i), **change))
        self.feed.side_effect = None
        self.feed.return_value = data
        self.model.return_value = dict(ok=True,content='{"trend":["回踩待确认",["600036"],"量能待核"]}')
        d = self.execute()
        item = keyed(d["run"]["prompts"])["trend"]
        self.assertEqual([r["code"] for r in item["candidates"]], ["510300"])
        self.assertEqual(item["model_inputs"], ["510300"])
        self.assertEqual(item["source"], "rules")
        self.assertEqual(item["status"], "invalid")
        self.assertNotIn("600036", self.model.call_args.args[2])
        self.assertEqual(keyed(d["run"]["prompts"])["speed"]["status"], "disabled")
        self.assertNotIn("summary", d["run"])

    def test_one_call_valid_and_invalid_keys_do_not_mix_and_no_execution(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True))
        self.model.return_value = dict(ok=True, content=json.dumps({
            "value": ["盈利待核", ["600050"], "注意估值"],
            "trend": ["样本不明", ["999999"], "不在池中"],
            "structure": ["形态待核", ["600036"], "分析不能选股"],
            "news": ["公告待核", [], "消息不明"],
            "etf": ["非本组样本", ["600036"], "跨组"],
            "speed": ["建议买入 600036", [], "违规"],
            "pullback": {"conclusion":"回踩待核", "codes":[], "risks":["支撑失效"]}}))
        before = self.db.get_real_account(), self.db.get_account()
        d = self.execute()
        self.assertEqual(self.model.call_count, 1)
        self.assertLessEqual(self.model.call_args.kwargs["max_tokens"], 950)
        request = json.loads(self.model.call_args.args[2])
        self.assertNotIn("account", str(request))
        self.assertNotIn("name", str(request))
        p = keyed(d["run"]["prompts"])
        for k in ("trend", "structure", "etf", "speed", "open"):
            self.assertEqual((p[k]["source"],p[k]["status"]), ("rules","invalid"))
        for k in ("value","news","pullback"):
            self.assertEqual(p[k]["source"], "model")
            self.assertTrue(p[k]["at"])
        self.assertEqual(p["value"]["codes"], ["600050"])
        self.assertEqual(p["structure"]["codes"], [])
        self.assertEqual(p["news"]["codes"], [])
        self.assertNotIn("999999", str(d))
        self.assertNotIn("建议买入", d["run"]["summary"])
        self.assertEqual(d["past"][0]["prompts"], d["run"]["prompts"])
        self.assertFalse(self.db.list_orders())
        self.assertEqual(before, (self.db.get_real_account(), self.db.get_account()))

    def test_truncation_duplicates_and_failures_never_look_like_model_success(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True, groups=["value"]))
        valid = '{"value":["盈利待核",["600036"],"注意估值"]}'
        for reply, status in [
                (dict(ok=True, content=valid, finish_reason="length"), "invalid"),
                (dict(ok=True, content=valid, truncated_reasoning=True), "invalid"),
                (dict(ok=True, content=valid[:-1]+','+valid[1:]), "invalid"),
                (dict(ok=True, content='整轮看好'), "invalid"),
                (dict(ok=True, content=''), "invalid"),
                (dict(ok=False, need_config=True), "unavailable"),
                (dict(ok=False, error="secret-sample"), "failed"),
                (TimeoutError("secret-sample"), "failed")]:
            with self.subTest(status=status):
                self.model.reset_mock()
                self.model.side_effect = [reply]
                d = self.execute()
                item = keyed(d["run"]["prompts"])["value"]
                self.assertEqual((item["status"], item["source"]), (status, "rules"))
                self.assertNotIn("secret-sample", str(d))
                self.assertEqual(self.model.call_count, 1)
                self.assertLess(self.model.call_args.kwargs["max_tokens"], 950)

    def test_legacy_view_read_only_preserves_whole_summary(self):
        old = pool.assemble(self.db, self.data(), pool.DEFAULT, self.now)
        old["summary"] = "旧整轮摘要"
        self.db.save_state(pool.LATEST, old)
        self.db.save_state("selection:books", dict(session=self.db.get_account()["session_id"],
                           books=dict(stock=dict(count=0, orders=[])), at=old["at"]))
        self.now += timedelta(days=1)
        d = self.api()
        self.assertTrue(d["run"]["legacy"])
        self.assertTrue(keyed(d["run"]["prompts"])["value"]["candidates"])
        self.assertTrue(all(p["legacy"] and not p["codes"] and not p["conclusion"] for p in d["run"]["prompts"]))
        self.assertEqual(self.db.read_state(pool.LATEST), old)
        self.assertTrue(d["books"]["books"]["stock"]["last"]["legacy"])
        self.assertNotIn("last",self.db.read_state("selection:books")["books"]["stock"])
        self.db.save_state("selection:books", {})
        self.assertEqual(self.execute()["legacy_review"]["summary"], "旧整轮摘要")
        self.model.assert_not_called()

    def test_adapter_reports_finish_reason_without_accepting_partial_reply(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True, groups=["value"]))
        self.db.save_llm_config(dict(model="test-model", provider="ollama", base_url="http://localhost/v1"))
        self.model.side_effect = self.call_llm
        reply = dict(choices=[dict(finish_reason="length", message=dict(
            content='{"value":["盈利待核",["600036"],"注意估值"]}'))])
        with patch("urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = json.dumps(reply).encode()
            item = keyed(self.execute()["run"]["prompts"])["value"]
            self.assertEqual(send.call_count, 1)
        self.assertEqual(item["status"], "invalid")
        self.assertIn("截断", item["reason"])
        self.assertEqual(item["source"], "rules")

    def test_no_eligible_candidates_no_request_or_unverified_recommendation(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True, groups=["market","flow"]))
        d = self.execute()
        self.model.assert_not_called()
        self.assertTrue(all(not item["codes"] for item in d["run"]["prompts"]))
        self.assertIn("收盘", keyed(d["run"]["prompts"])["market"]["reason"])
        self.assertNotIn("summary",d["run"])

    def test_config_change_before_model_keeps_last_run_and_skips_call(self):
        prior = self.execute()["run"]
        pool.configure(self.db,dict(pool.DEFAULT, ai=True))
        task = pool.claim(self.db, self.now, True)
        pool.configure(self.db,dict(pool.DEFAULT, ai=False))
        pool.execute(self.ctx,*task)
        self.model.assert_not_called()
        self.assertEqual(self.api()["run"],prior)
        self.assertIn("未发布",self.api()["past"][0]["status"])

    def test_model_cannot_affect_shadow_books_and_reasons_are_observed(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True))
        self.model.return_value = dict(ok=True,content='{"value":["没有入选",[],"估值待核"]}')
        d = self.execute(manual=False)
        self.assertEqual(keyed(d["run"]["prompts"])["value"]["codes"], [])
        self.assertGreater(d["books"]["books"]["stock"]["last"]["filled"],0)
        self.assertFalse(self.db.list_orders())
        self.now = self.now.replace(hour=10, minute=45)
        second = self.execute(manual=False)
        self.assertIn("已有持仓", second["books"]["books"]["stock"]["last"]["reason"])
        self.assertEqual(second["books"]["books"]["stock"]["last"]["filled"], 0)
        self.assertNotIn("prompts",second["books"])

    def test_missing_clock_and_failed_screen(self):
        data = deepcopy(self.data())
        for row in data["items"]:
            row["same_clock"] = None
        self.feed.side_effect = None
        self.feed.return_value = data
        d = self.execute(manual=False)
        self.assertIn("缺少同刻量比", d["books"]["books"]["stock"]["last"]["reason"])
        self.feed.side_effect = TimeoutError("secret")
        failed = self.execute()
        self.assertEqual(failed["run"], d["run"])
        self.assertEqual(keyed(failed["past"][0]["prompts"])["trend"]["status"], "failed")
        self.assertNotIn("secret", str(failed))

    def test_twelve_compact_results_and_two_asset_budget(self):
        pool.configure(self.db, dict(pool.DEFAULT, ai=True))
        run = pool.assemble(self.db, self.data(), pool.DEFAULT, self.now)
        run["rows"] = [dict(run["rows"][0], code=str(500000+i), etf=bool(i%2),
                           hits={k:"验证样本" for k in pool.DEFAULT["groups"]}) for i in range(24)]
        original = deepcopy(run["rows"])
        self.model.return_value = dict(ok=True,content=json.dumps({
            k:["资料仍需复核", [], "样本不足"] for k in pool.DEFAULT["groups"]}))
        prompts.review(self.db, run, pool.settings(self.db), True)
        self.assertEqual(run["rows"], original)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.model.call_args.kwargs["max_tokens"], 950)
        self.assertEqual(sum(p["source"]=="model" for p in run["prompts"]), 12)
        sent = {c for item in run["prompts"] for c in item["model_inputs"]}
        for etf in (True,False):
            self.assertLessEqual(sum(int(c)%2==etf for c in sent), 5)
