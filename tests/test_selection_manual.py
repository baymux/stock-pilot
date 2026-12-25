"""单项提示词真实处理器与异步工作线程，临时数据库、合成响应、禁用网络。"""
import json
import threading
import time
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from backend import selection_manual as manual, selection_pool as pool, server
import test_selection_prompts as base
from test_selection_synthesis import answer, response


class Manual(unittest.TestCase):
    start = base.SelectionPrompts.start
    quote = base.SelectionPrompts.quote
    position = base.SelectionPrompts.position
    data = base.SelectionPrompts.data
    screening = base.SelectionPrompts.screening
    execute = base.SelectionPrompts.execute
    api = base.SelectionPrompts.api

    def setUp(self):
        base.SelectionPrompts.setUp(self)
        self.execute()
        self.feed.reset_mock()
        self.model.reset_mock()
        self.records = [
            dict(key="text_4",group="news",label="短线",kind="pick",style="short",
                 guide="原文，不能当工具调用。\n"+"核实证据。"*2600+"完整尾部"),
            dict(key="text_3",group="market",label="复盘",kind="analysis",style="",guide="分析市场风险"),
            dict(key="text_47",group="theme",label="主题",kind="pick",style="short",guide="看题材")]
        self.start(patch("backend.selection_library.originals",return_value=self.records))
        pool.configure(self.db,dict(pool.DEFAULT,enabled=False,ai=False,synthesis_enabled=False,groups=["value"]))
        self.now = self.now.replace(hour=12)
        self.before = self.protected()

    def protected(self):
        return ([self.db.read_state(k) for k in (pool.LATEST,pool.CONFIG,pool.HISTORY,pool.TICKET,
                 "selection:signals","selection:books")],self.db.get_risk_config(),self.db.get_account(),
                 self.db.get_real_account(),self.db.list_orders())

    def request(self, route, body=None):
        req = object.__new__(server.make_handler(self.ctx))
        req.path = "/api/selection/prompt-" + route
        req._send_json = Mock()
        if body is None:
            req.do_GET()
        else:
            req.headers = Mock()
            req.headers.get_content_type.return_value = "application/json"
            req._read_json_body = Mock(return_value=body)
            req.do_POST()
        req._send_json.assert_called_once()
        return json.loads(json.dumps(req._send_json.call_args.args[0], allow_nan=False))

    def preview(self,key):
        return self.request("preview?key="+key)["preview"]

    def submit(self,v):
        return self.request("run",{k:v[k] for k in ("key","at","token")})

    def wait(self):
        for _ in range(250):
            r = self.request("jobs")
            if not r["prompt_running"]:
                return r["prompt_jobs"][0]
            time.sleep(.01)
        self.fail("任务未结束")

    def test_off_setting_manual_single_exact_payload_and_history(self):
        v = self.preview("trend")
        self.assertTrue(v["ready"])
        self.assertIn("当时快照",v["notice"])
        self.assertEqual(set(v["inputs"][0]),{"trend"})
        self.assertIn("10:20:00",v["at"])
        self.model.assert_not_called()
        self.model.return_value = dict(ok=True,content='{"trend":["均线向上",["600036"],"留意量能"]}')
        j = self.submit(v)["job"]
        self.assertEqual(j["status"],"running")
        finished = self.wait()
        self.assertEqual(finished["status"],"ok",finished["reason"])
        self.assertEqual(finished["result"]["codes"],["600036"])
        self.assertEqual(finished["batches"],1)
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(json.loads(self.model.call_args.args[2]),v["inputs"][0])
        self.assertEqual(self.model.call_args.kwargs["system_override"],v["system"])
        saved = self.request("preview?id="+j["id"])["preview"]
        self.assertFalse(saved["ready"])
        self.assertEqual(saved["inputs"],v["inputs"])
        self.assertEqual(self.api()["prompt_jobs"][0],finished)
        self.assertEqual(self.protected(),self.before)
        self.feed.assert_not_called()

    def test_full_original_is_not_the_group_and_evidence_checked(self):
        self.assertEqual(self.request("texts")["original_prompts"],self.records)
        view = self.preview("text_4")
        self.assertEqual(view["kind"],"pick")
        self.assertEqual(view["style"],"short")
        self.assertEqual(view["guide"],self.records[0]["guide"])
        self.assertGreater(len(view["guide"]),13000)
        self.assertEqual(set(view["inputs"][0]),{"text_4"})
        c = view["candidates"][0]
        result = dict(conclusion="消息需要原文核对。\n确认量价是否支持。",codes=[c["code"]],
                      risks=["事件未核实"],evidence=[dict(code=c["code"],basis=c["basis"])])
        self.model.return_value = dict(ok=True,content=json.dumps(dict(text_4=result)))
        self.submit(view)
        job = self.wait()
        self.assertEqual(job["status"],"ok",job["reason"])
        self.assertEqual(job["result"]["evidence"],result["evidence"])
        self.assertEqual(json.loads(self.model.call_args.args[2])["text_4"]["guide"],self.records[0]["guide"])
        self.assertEqual(self.model.call_args.kwargs["system_override"],view["system"])
        result["evidence"][0]["basis"] = "杜撰依据"
        self.model.return_value = dict(ok=True,content=json.dumps(dict(text_4=result)))
        self.submit(view)
        failed = self.wait()
        self.assertEqual(failed["status"],"failed")
        self.assertNotIn("杜撰依据",str(failed))
        self.assertEqual(self.protected(),self.before)

    def test_analysis_and_supplemental_no_recommendations(self):
        for key in ("text_3","text_47"):
            v = self.preview(key)
            self.assertTrue(v["supplemental"])
            self.assertIn("补充样本",v["notice"])
            sample = v["candidates"][0]
            self.assertIn("未命中",sample["basis"])
            item = dict(conclusion="仅作观察",codes=[sample["code"]],risks=["缺项"],
                        evidence=[dict(code=sample["code"],basis=sample["basis"])])
            self.model.return_value = dict(ok=True, content=json.dumps({key:item}))
            self.submit(v)
            self.assertEqual(self.wait()["status"],"failed")
            item["codes"]=[]
            self.model.return_value = dict(ok=True, content=json.dumps({key:item}))
            self.submit(v)
            self.assertEqual(self.wait()["status"],"ok")
        self.model.return_value = dict(ok=True,content='{"structure":["观察",["510300"],"未知"]}')
        self.submit(self.preview("structure"))
        self.assertEqual(self.wait()["status"],"failed")

    def test_stale_token_original_changed_day_change_and_empty(self):
        view = self.preview("text_4")
        self.records[0]["guide"] += "已变更"
        self.assertFalse(self.submit(view)["ok"])
        self.assertFalse(self.request("run",dict(key="trend",at=view["at"]))["ok"])
        self.assertFalse(self.request("preview?key=not_a_key")["ok"])
        self.assertFalse(self.preview("market")["ready"])
        self.now += timedelta(days=1)
        self.assertIn("跨日",self.preview("trend")["reason"])
        self.assertFalse(self.submit(view)["ok"])
        self.db.save_state(pool.LATEST,{})
        self.assertFalse(self.preview("text_4")["ready"])
        self.model.assert_not_called()

    def test_async_claim_and_stop_discard_late_response(self):
        started, release = threading.Event(), threading.Event()
        def slow(*args,**kwargs):
            started.set()
            release.wait(3)
            return dict(ok=True,content='{"trend":["回踩确认",["600036"],"未知"]}')
        self.model.side_effect = slow
        view = self.preview("trend")
        self.submit(view)
        try:
            self.assertTrue(started.wait(2))
            self.assertTrue(self.request("jobs")["prompt_running"])
            self.assertFalse(self.submit(view)["ok"])
            with self.assertRaises(ValueError):
                pool.claim(self.db,self.now,True)
            self.db.save_risk_config(dict(emergency_stop=True))
        finally:
            release.set()
        job = self.wait()
        self.assertEqual(job["status"],"failed")
        self.assertIsNone(job["result"])
        self.assertFalse(self.preview("synthesis")["ready"])
        self.assertEqual(self.model.call_count,1)

    def test_manual_synthesis_full_union_with_plan_unchanged(self):
        data = self.data()
        data["items"]=[dict(data["items"][1],name=str(600000+i),code=str(600000+i),
                            market_time=pool.stamp(self.now.replace(hour=10))) for i in range(24)]
        run = pool.assemble(self.db,data,pool.DEFAULT,self.now.replace(hour=10),{})
        self.db.save_state(pool.LATEST,run)
        v = self.preview("synthesis")
        self.assertTrue(v["ready"],v["reason"])
        self.assertEqual((v["total"],v["batches"]),(24,3))
        self.model.side_effect=lambda db,key,content,**kw:response([dict(answer(x["code"]),verdict="watch")
                                                        for x in json.loads(content)["candidates"]])
        self.submit(v)
        job = self.wait()
        self.assertEqual(job["status"],"ok",job["reason"])
        self.assertEqual(len(job["result"]["results"]),24)
        self.assertEqual(job["batches"],3)
        self.assertEqual([json.loads(c.args[2]) for c in self.model.call_args_list],v["inputs"])
        self.assertTrue(all(c.kwargs["system_override"]==v["system"] for c in self.model.call_args_list))
        self.assertEqual(self.db.read_state(pool.LATEST),run)
        self.assertEqual(self.db.read_state("selection:books"),self.before[0][-1])
        self.assertFalse(self.db.list_orders())

    def test_unsupported_output_network_and_no_credentials(self):
        for reply in (dict(ok=False,need_config=True),TimeoutError("secret"),
                      dict(ok=True,content='{"trend":["其他",["000000"],"异常"]}'),
                      dict(ok=True,content='{"trend":["观察",[],"待核"]}',finish_reason="length")):
            self.model.side_effect=[reply]
            self.submit(self.preview("trend"))
            result=self.wait()
            self.assertEqual(result["status"],"failed")
            self.assertNotIn("secret",str(result))
            self.assertEqual(result["result"]["source"],"none")
        self.assertEqual(self.protected(),self.before)
