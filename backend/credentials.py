"""仅记录连通性检查和真实请求的分类结果，不保存外部报文或凭据片段。"""
import re
from .calendar_cn import now_cn
from .profiles import fingerprint

SOURCES = {
    "tushare": ("tushare_token", "Tushare"),
    "bocha": ("bocha_api_key", "博查"),
    "tavily": ("tavily_api_key", "Tavily"),
    "x_bearer_token": ("x_bearer_token", "X 官方 API"),
    "weibo_cookie": ("weibo_cookie", "微博"),
    "iwencai_cookie": ("iwencai_cookie", "同花顺问财"),
    "eastmoney_qgqp_bid": ("eastmoney_qgqp_bid", "东财问句"),
    "notify": ("notify_webhook_url", "通知渠道"),
}
LABELS = dict(ok="可用", unknown="尚未验证", auth="鉴权失败，请更新凭据", quota="余额或额度不足",
              limited="请求限流，稍后再试", network="网络异常", permission="权限不足",
              error="服务异常，未确认可用")


def model_key(model):
    return [model.get(k, "") for k in ("api_key", "provider", "base_url", "model")]


def classify(error, status=0):
    text = str(error).lower()
    if any(k in text for k in ("insufficient_quota", "balance", "额度", "积分", "余额", "credit", "quota exceeded")) or status == 402:
        return "quota"
    if status == 429 or re.search(r"\b429\b|rate.limit|频率|限流|每分钟", text):
        return "limited"
    if status == 401 or re.search(r"\b401\b|invalid.api.key|unauthorized|invalid.token|token.{0,6}(无效|不对|错误|过期)|密钥错误", text):
        return "auth"
    if status == 403 or re.search(r"\b403\b|权限不足|无权", text):
        return "permission"
    if (not status and isinstance(error, OSError)) or re.search("timed out|timeout|连接失败|网络异常|超时", text):
        return "network"
    return "error"


def inventory(db):
    sources = db.get_datasource_config()
    for sid, (field, name) in SOURCES.items():
        if sources.get(field):
            yield sid, name, sources[field]
    for m in db.get_llm_config().get("models", []):
        if m.get("api_key") or m.get("provider") == "ollama":
            yield "model:"+m["id"], m.get("alias") or m["model"], model_key(m)


def record(db, sid, key, state):
    from .db import Database
    if not key or not isinstance(db, Database):
        return
    with db.transaction():
        if any(k == sid and v == key for k, _, v in inventory(db)):
            previous=db.read_state("health:"+sid)
            if previous.get("mark")!=fingerprint(key) or previous.get("state")!=state:
                db.record_review("credential_event",sid,dict(state=state,at=now_cn().strftime("%Y-%m-%d %H:%M:%S")))
            db.save_state("health:"+sid, dict(mark=fingerprint(key), state=state,
                          at=now_cn().strftime("%Y-%m-%d %H:%M:%S")))


def statuses(db):
    rows = []
    for sid, name, key in inventory(db):
        saved = db.read_state("health:"+sid)
        if saved.get("mark") != fingerprint(key):
            saved = {}
        state = saved.get("state", "unknown")
        rows.append(dict(id=sid, name=name, state=state, label=LABELS[state], at=saved.get("at")))
    return rows
