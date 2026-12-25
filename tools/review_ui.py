"""只为浏览器验收创建临时实例。无外连、无日常库、无后台任务。"""
import sys
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root / "tests")]
from backend import radar, server, market, tape, schedules, config
from test_radar import RadarTests
from test_go_review import example
from test_workspace_v31 import sample


def serve():
    fixture = RadarTests()
    fixture.setUp()
    db = fixture.db
    try:
        now = fixture.now
        db.adjust_real_account("set", cash=3000, deposited_capital=3000)
        db.add_watchlist("510300", "宽基交易型开放式指数证券投资基金（测试）", True)
        for i in range(50-len(db.list_watchlist())):
            db.add_watchlist(f"6017{i:02d}", f"模拟证券 {i+1}", False)
        db.save_operation_plan(dict(code="600036", name="核对样本", plan_date=fixture.day,
                                    current_price=10, buy_low=9, buy_high=11, suggested_qty=200))
        for k in tape.FIELDS:
            if k not in ("R04","M14","fund","ETF"):
                tape.ingest(db,k,[example(k)])
        tape.ingest(db,"M07",[example("M07",system="分类乙")])
        tape.ingest(db,"M05",[example("M05",code="000300",name="指数乙",
                   points=[dict(hm="09:30",price=1000),dict(hm="09:31",price=1800),dict(hm="09:32",price=1700)])])
        tape.ingest(db,"M08",[example("M08",code="510300",name="样本ETF",net=-55)])
        db.upsert_position(dict(code="510300",name="模拟样本",is_etf=True,qty=100,avg_cost=1.43,bought_date="2026-12-23"))
        def quotes(codes, **kwargs):
            return {code:dict(code=code,name=code,price=1.435 if code=="510300" else 12345.67,
                      pct=round(int(code[-2:])*.1-3,2),source="tencent_quote",market_time=tape.stamp()) for code in codes}
        def bars(db,code,period="1d",**kwargs):
            series=sample()
            if period.endswith("m"):
                for i,p in enumerate(series):
                    p["time"]+=" 10:30"
            return dict(code=code, name="模拟证券",is_etf=config.is_etf_code(code),decimal=2,source="synthetic",
                        period=period,fetched_at=tape.stamp(),bars=series,market_time=tape.stamp(),adjust="qfq")
        with patch.object(server.HoldingMonitor,"start"),patch.object(server.AutoTradeEngine,"start"),\
                patch.object(server,"fetch_tencent_batch_quotes",quotes),patch.object(market,"fetch_tencent_batch_quotes",quotes),\
                patch.object(server,"fetch_klines",bars),patch.object(market,"fetch_klines",bars),\
                patch.object(server,"search_symbols",return_value=[dict(code="600088",name="宁静测试",is_etf=False,market_label="沪")]),\
                patch.object(server,"search_eastmoney_smart_tag",side_effect=TimeoutError("离线")),\
                patch.object(server,"search_iwencai_screener",side_effect=TimeoutError("离线")),\
                patch.object(server,"fetch_stock_news",return_value=[]),\
                patch.object(server,"now_cn",return_value=now),patch.object(market,"now_cn",return_value=now):
            srv=server.create_server(port=int(sys.argv[1]),db=db)
            schedules.local_tick(type("Context",(),{"db":db}),"radar")
            print("isolated ready",srv.server_port,flush=True)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
    finally:
        fixture.doCleanups()


if __name__=="__main__":
    serve()
