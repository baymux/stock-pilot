"""同花顺公开资金榜首屏。未披露行情日期时只保留采集日，不进入执行链。"""
import html
import re
import urllib.request
from email.utils import parsedate_to_datetime
from . import calendar_cn as cal


def amount(s):
    s=s.strip()
    for unit,multiple in (("亿",100000000),("万",10000),("元",1)):
        if s.endswith(unit):
            return round(float(s[:-1])*multiple,2)
    return float(s)


def sample(topic):
    path={"M08":"ggzjl","M09":"hyzjl","M10":"gnzjl"}[topic]
    req=urllib.request.Request("https://data.10jqka.com.cn/funds/"+path+"/",headers={"User-Agent":"Mozilla/5.0"})
    with urllib.request.urlopen(req,timeout=6) as resp:
        source_at=parsedate_to_datetime(resp.headers["Date"]).astimezone(cal.CN_TZ)
        text=resp.read(500000).decode("gb18030")
    at=source_at.strftime("%Y-%m-%d %H:%M:%S")
    now=cal.now_cn()
    if source_at.date()!=now.date() or at>now.strftime("%Y-%m-%d %H:%M:%S"):
        raise ValueError("资金榜响应日期过期或超前")
    text=re.sub(r"<!--.*?-->","",text,flags=re.S)
    pages=re.search(r'page_info">1/(\d+)',text)
    head=text.split("<tbody>")[0]
    if not pages or ("净额(元)" if topic=="M08" else "净额(亿)") not in head:
        raise ValueError("资金榜单位或页码不可核验")
    rows=[]
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>",text.split("<tbody>")[1].split("</tbody>")[0],re.S):
        values=[html.unescape(re.sub("<[^>]+>","",v)).strip() for v in re.findall(r"<td\b[^>]*>(.*?)</td>",tr,re.S)]
        if len(values)<9:
            continue
        if topic=="M08":
            code,name=values[1:3]
            fields=values[6:9]
        else:
            m=re.search(r"/code/(\d{6})/",tr)
            if not m:
                continue
            code,name=m[1],values[1]
            fields=[v+"亿" for v in values[4:7]]
        try:
            incoming,outgoing,net=map(amount,fields)
        except ValueError:
            continue
        if not re.fullmatch(r"\d{6}",code) or abs(incoming-outgoing-net)>1600000:
            continue
        rows.append(dict(code=code,name=name,at=at,source="同花顺资金榜 · 首页样本",unit="元",
            incoming=incoming,outgoing=outgoing,net=net,partial=True,precision="网页响应时间，未披露行情时刻",
            total=0,pages=int(pages[1])))
    if not rows:
        raise ValueError("资金榜没有可核验记录")
    return rows
