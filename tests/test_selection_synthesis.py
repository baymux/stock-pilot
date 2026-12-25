"""综合研判的隔离验收。复用禁止外连的选股夹具，仅使用内存中的模型响应。"""
import json
import unittest
from unittest.mock import patch

from backend import selection_pool as pool, selection_synthesis as synth
import test_selection_prompts as base


def answer(code):
    return dict(code=code, score=86.5, verdict="buy", reason="回踩均线",
                trigger="放量站稳前高", risk="放量破位")


def response(rows):
    return dict(ok=True, content=json.dumps(dict(results=rows), ensure_ascii=False))


class Synthesis(unittest.TestCase):
    start = base.SelectionPrompts.start
    quote = base.SelectionPrompts.quote
    position = base.SelectionPrompts.position
    screening = base.SelectionPrompts.screening
    data = base.SelectionPrompts.data
    api = base.SelectionPrompts.api
    execute = base.SelectionPrompts.execute

    def setUp(self):
        base.SelectionPrompts.setUp(self)
        self.inputs = []
        self.model.side_effect = self.gateway
        self.configure()

    def configure(self, **changes):
        cfg = dict(pool.DEFAULT, ai=True, synthesis_enabled=True)
        pool.configure(self.db, {**cfg, **changes})

    def universe(self, size):
        data = self.data()
        etf, stock = data["items"][:2]
        data["items"] = [etf] + [dict(stock, name=str(600000+i), code=str(600000+i)) for i in range(size-1)]
        for r in data["items"]:
            r.update(same_clock=dict(self.clock, code=r["code"], trade_date=r["last_bar_date"],
                                     hm=r["market_time"][11:16]), source="离线日线样本")
        self.feed.side_effect = None
        self.feed.return_value = data
        return data

    def gateway(self, db, key, content, **kwargs):
        payload = json.loads(content)
        if key == "selection":
            return dict(ok=True, content=json.dumps({k:["样本待核", [], "量能不足"] for k in payload}))
        self.inputs.append((key,payload,kwargs))
        return response([answer(r["code"]) for r in payload["candidates"]])

    def test_existing_ai_true_does_not_opt_in_even_on_manual_run(self):
        old = dict(enabled=True,ai=True,times=["10:00"],groups=["trend"])
        self.db.save_state(pool.CONFIG,old)
        self.assertFalse(self.api()["config"]["synthesis_enabled"])
        self.assertIn("volume.confirmed", self.api()["synthesis_prompt"])
        self.assertIn("analysis.flow.confirmed", self.api()["synthesis_prompt"])
        self.model.assert_not_called()
        self.assertFalse(self.api(dict(old,synthesis_enabled=1))["ok"])
        d = self.execute()
        self.assertEqual(d["run"]["synthesis"]["status"], "disabled")
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.inputs, [])
        self.assertTrue(self.api(dict(old,synthesis_enabled=True))["ok"])
        self.assertTrue(self.api(old)["config"]["synthesis_enabled"])
        self.configure(ai=False)
        self.assertEqual(self.execute()["run"]["synthesis"]["status"],"disabled")
        self.assertEqual(self.model.call_count,1)

    def test_full_union_not_top_five_multiple_hits_legacy_and_history(self):
        self.universe(23)
        d = self.execute()
        run = d["run"]
        item = base.keyed(run["prompts"])["trend"]
        self.assertEqual(len(item["candidates"]), 5)
        self.assertEqual(len(item["eligible_codes"]), 23)
        self.assertEqual(item["codes"], [])
        state = run["synthesis"]
        self.assertEqual((state["status"],state["total"],state["batches"]),("ok",23,3))
        self.assertEqual(len(state["results"]), 23)
        self.assertEqual(self.model.call_count,4)
        self.assertEqual([len(p["candidates"]) for _,p,_ in self.inputs], [10,10,3])
        submitted = []
        for key,payload,kw in self.inputs:
            self.assertEqual(key, "selection_synthesis")
            self.assertEqual(payload["market"],run["mode"])
            self.assertIn("trend",payload["prompts"])
            self.assertIn("guide",payload["prompts"]["trend"])
            self.assertEqual(payload["prompts"]["trend"]["source"],"model")
            self.assertEqual(kw["system_override"],state["prompt"])
            self.assertLessEqual(kw["max_tokens"],1800)
            self.assertLessEqual(kw["timeout_limit"],150)
            self.assertNotIn("account",str(payload))
            self.assertNotIn("api_key",str(payload))
            for r in payload["candidates"]:
                self.assertIn("trend",r["hits"])
                self.assertIn("pullback",r["hits"])
                self.assertIn("risks",r)
                submitted.append(r["code"])
        self.assertCountEqual(submitted, item["eligible_codes"])
        self.assertEqual(d["past"][0]["synthesis"],state)
        self.assertEqual(self.db.reviews("selection",1)[0]["payload"]["synthesis"],state)
        legacy = dict(run)
        del legacy["prompts"],legacy["synthesis"]
        self.db.save_state(pool.LATEST,legacy)
        old = self.api()["run"]
        self.assertNotIn("synthesis",old)
        self.assertEqual(len(base.keyed(old["prompts"])["trend"]["eligible_codes"]),23)
        self.assertNotIn("prompts",self.db.read_state(pool.LATEST))
        self.assertFalse(self.db.list_orders())

    def test_only_eligible_hits_and_only_pick_groups(self):
        data = self.universe(9)
        for row, change in zip(data["items"][1:], [dict(action="SELL"),dict(action="FORBID"),
                dict(hard_veto=True),dict(quote_freshness=dict(state="historical")),
                dict(market_time="2026-12-23 10:15:00"),dict(last_bar_date="2026-12-22"),
                dict(suspended=True),dict(indicators={})]):
            row.update(change)
        self.configure(groups=["trend","structure"])
        d = self.execute()
        self.assertEqual([x["code"] for x in d["run"]["synthesis"]["results"]], ["510300"])
        self.assertEqual(base.keyed(d["run"]["prompts"])["structure"]["eligible_codes"],[])
        self.configure(groups=["structure"])
        self.assertEqual(self.execute()["run"]["synthesis"]["status"],"empty")
        self.assertEqual(len(self.inputs),1)

    def test_analysis_provenance_market_clock_and_buy_evidence(self):
        data = self.universe(5)
        stamp = pool.stamp(self.now)
        data["items"][0].update(news_source="快讯样本", news_at="2026-12-23 09:45:00")
        data["items"][1]["same_clock"] = None
        data["items"][2]["same_clock"]["code"] = "999999"
        data["items"][3]["same_clock"]["ratio"] = .95
        self.configure(groups=["trend","flow","theme","news","structure"])
        self.db.save_state("advice:latest", dict(at=stamp,day=stamp[:10],valid_until=stamp,rows=[
            dict(code="510300",name="基金样本",at=stamp,quote_at="2026-12-23 10:19:59",flow=2000,count=11),
            dict(code="600003",name="股票样本",at=stamp,blocks=["存在看弱意见"])]))
        d = self.execute()
        payload = self.inputs[0][1]["candidates"][0]
        self.assertEqual(payload["quote_source"],"离线日线样本")
        self.assertEqual(payload["volume"]["at"],stamp[:16])
        self.assertEqual(payload["analysis"]["news"]["at"],"2026-12-23 09:45:00")
        self.assertEqual(payload["analysis"]["news"]["source"],"快讯样本")
        self.assertEqual(payload["analysis"]["flow"]["signal_quote_at"],"2026-12-23 10:19:59")
        self.assertEqual(payload["analysis"]["theme"]["at"],stamp)
        self.assertEqual(payload["analysis"]["structure"]["at"],stamp)
        state = d["run"]["synthesis"]
        self.assertEqual([r["code"] for r in state["results"]],["510300"])
        self.assertEqual(len(state["missing"]),4)
        self.assertIn("75",state["prompt"])

    def test_buy_requires_threshold_and_trigger_without_fabricating_verdict(self):
        self.universe(3)
        self.model.side_effect = [dict(ok=True,content="{}"),response([
            dict(answer("510300"),score=74.9),dict(answer("600000"),trigger="待定"),
            dict(answer("600001"),score=77,verdict="watch")])]
        state = self.execute()["run"]["synthesis"]
        self.assertEqual(len(state["missing"]),2)
        self.assertEqual([r["verdict"] for r in state["results"]],["watch"])

    def test_all_groups_open_hit_cannot_bypass_clock_code_day_or_minute(self):
        data = self.universe(5)
        for r, change in zip(data["items"][1:], [dict(code="999999"),dict(trade_date="2026-12-22"),
                                                  dict(hm="10:19"),dict(version="estimate")]):
            r["same_clock"].update(change)
        d = self.execute()
        self.assertEqual(len(d["config"]["groups"]),12)
        self.assertTrue(all("open" in r["hits"] for r in d["run"]["rows"]))
        self.assertTrue(all("open" in r["hits"] for r in self.inputs[0][1]["candidates"]))
        self.assertEqual([r["code"] for r in d["run"]["synthesis"]["results"]],["510300"])
        self.assertEqual(len(d["run"]["synthesis"]["missing"]),4)

    def test_only_fresh_exact_non_observation_flow_can_replace_volume(self):
        data = self.universe(8)
        at = pool.stamp(self.now)
        signals = []
        for r, change in zip(data["items"], [{}, {}, dict(review_only=True),dict(code="123456"),
                          dict(source_time="2026-12-23 10:16:59"),dict(kind="minute"),
                          dict(alignment="相邻时点量价额核对"),dict(net=999)]):
            r["same_clock"]["code"] = "999999"
            flow = dict(code=r["code"],source="新浪财经",source_time="2026-12-23 10:19:55",
                        unit="元",kind="tiers",alignment="量价额匹配",review_only=False,net=2000)
            flow.update(change)
            signals.append(dict(code=r["code"],name=r["name"],at=at,quote_at=at,flow=2000,flow_evidence=flow))
        self.db.save_state("advice:latest",dict(at=at,day=at[:10],valid_until=at,rows=signals))
        d = self.execute()
        self.assertTrue(all("flow" in r["hits"] and "open" in r["hits"] for r in d["run"]["rows"]))
        self.assertEqual([r["code"] for r in d["run"]["synthesis"]["results"]],["600000"])
        self.assertEqual(len(d["run"]["synthesis"]["missing"]),7)

    def test_duplicate_cross_batch_invalid_score_and_text_are_rejected(self):
        self.universe(12)
        def invalid(db,key,content,**kw):
            if key == "selection":
                return self.gateway(db,key,content,**kw)
            codes = [r["code"] for r in json.loads(content)["candidates"]]
            if len(codes)==2:
                return response([answer("510300"), answer(codes[0])])
            rows = [answer(c) for c in codes]
            rows[1]["score"] = True
            rows[2]["score"] = 100.01
            rows[3]["score"] = float("nan")
            rows[4]["verdict"] = "BUY"
            rows[5]["trigger"] = ""
            rows[6]["risk"] = "马上下单"
            rows[7]["reason"] = "另看 999999"
            rows[8]["qty"] = 300
            return response(rows + [answer(codes[9]), answer("999999")])
        self.model.side_effect = invalid
        state = self.execute()["run"]["synthesis"]
        self.assertEqual(state["status"], "partial")
        self.assertEqual(len(state["results"]),2)
        self.assertEqual(len(state["missing"]),10)
        self.assertEqual(len({x["code"] for x in state["results"]+state["missing"]}),12)
        self.assertIn("重复",str(state["missing"]))
        self.assertIn("漏答",str(state["missing"]))
        self.assertNotIn("999999",str(state))
        self.assertNotIn("马上下单",str(state))

    def test_budget_deadline_and_failure_keep_per_code_reasons(self):
        self.universe(21)
        with patch.object(synth,"MAX_BATCHES",1):
            state = self.execute()["run"]["synthesis"]
            self.assertEqual((state["batches"],len(state["missing"])),(1,11))
            self.assertTrue(all("上限" in m["reason"] for m in state["missing"]))
        with patch.object(synth,"SECONDS",0):
            state = self.execute()["run"]["synthesis"]
            self.assertEqual((state["status"],state["batches"]),("failed",0))
            self.assertTrue(all("时间" in m["reason"] for m in state["missing"]))
        self.model.side_effect = [dict(ok=True,content="{}"), TimeoutError("PRIVATE_RESPONSE")]
        state = self.execute()["run"]["synthesis"]
        self.assertEqual((len(state["missing"]),state["batches"]),(21,1))
        self.assertNotIn("PRIVATE_RESPONSE",str(state))
        self.assertFalse(state["results"])

    def test_truncated_batch_not_treated_as_partial_json_success(self):
        self.model.side_effect = [dict(ok=True,content="{}"),
                                  dict(response([answer("510300")]),finish_reason="length")]
        state = self.execute()["run"]["synthesis"]
        self.assertEqual(state["status"],"failed")
        self.assertIn("截断",state["missing"][0]["reason"])
        self.assertEqual(state["results"],[])

    def test_claim_held_but_no_db_transaction_or_second_ledger_update(self):
        self.universe(14)
        seen = []
        before = self.db.get_real_account()
        def inspect(db,key,content,**kw):
            if key=="selection_synthesis":
                d = self.api()
                seen.append((db._conn.in_transaction,d["running"],d["run"]["synthesis"]["status"],
                             d["books"], pool.claim(db,self.now,False)))
            return self.gateway(db,key,content,**kw)
        self.model.side_effect = inspect
        d = self.execute(manual=False)
        self.assertEqual(len(seen),2)
        for tx,running,status,books,task in seen:
            self.assertEqual((tx,running,status,task),(False, True,"running",None))
            self.assertEqual(books,d["books"])
        self.assertFalse(d["running"])
        self.assertEqual(before,self.db.get_real_account())
        self.assertFalse(self.db.list_orders())

    def test_switch_off_while_waiting_no_more_calls_no_late_recommendations(self):
        self.universe(14)
        def cancel(db,key,content,**kw):
            if key=="selection_synthesis":
                self.configure(synthesis_enabled=False)
            return self.gateway(db,key,content,**kw)
        self.model.side_effect = cancel
        d = self.execute()
        self.assertEqual(len(self.inputs),1)
        self.assertFalse(d["running"])
        self.assertFalse(d["run"]["synthesis"]["results"])
        self.assertEqual(d["run"]["synthesis"]["status"],"failed")
        self.assertEqual(d["run"]["synthesis"],d["past"][0]["synthesis"])
