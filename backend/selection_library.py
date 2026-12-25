"""本机提示词库。仅离线导入已归类的两列工作簿，服务不访问桌面或执行表格内容。"""
import json
import os
from pathlib import Path
import re
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile

from .config import DATA_DIR
from .pool_rules import DUPLICATES, GROUPS

PATH = DATA_DIR / "selection_library.json"
CATEGORIES = {n: group for group, _, numbers, _ in GROUPS for n in numbers if n not in DUPLICATES}
STYLES = {
    "pullback": (8, 9, 15, 28, 49),
    "short": (2, 4, 11, 22, 25, 31, 35, 36, 41, 47, 51),
    "mid": (18, 27, 39, 42),
    "long": (1, 32),
    "etf": (24,),
    "balanced": (5, 6, 12, 38, 46),
}
STYLE = {n: k for k, numbers in STYLES.items() for n in numbers}
TITLES = {2: "一周短线选股", 36: "短线量价与风险监测", 47: "板块资金与六维选股"}


def clean(text):
    """保留正文和分段，移除外发要求，不执行任何嵌入式指令。"""
    text = text.replace("最后将结果通过钉钉发送给我", "").replace("并发送钉钉", "")
    return "\n".join(line for line in text.splitlines()
                     if not re.search(r"钉钉|dingtalk|发送(?:到|至)飞书", line, re.I)).strip()


def parse_workbook(path):
    with ZipFile(path) as archive:
        def xml(name):
            if archive.getinfo(name).file_size > 4_000_000:
                raise ValueError("工作表过大")
            return ElementTree.fromstring(archive.read(name))
        strings = ["".join(node.itertext()) for node in xml("xl/sharedStrings.xml")]
        rows = {}
        for row in xml("xl/worksheets/sheet1.xml").findall(".//{*}row"):
            cells = {c.get("r")[0]: strings[int(c.findtext("{*}v"))]
                     for c in row if c.get("t") == "s" and c.get("r")[0] in "AB"}
            if cells.get("B"):
                rows[int(row.get("r"))] = (cells.get("A", "").strip(), clean(cells["B"]))
    if (set(rows) != set(CATEGORIES) | set(DUPLICATES)
            or any(rows[i][1] != rows[j][1] for i, j in DUPLICATES.items())
            or any(not title or not body for title, body in rows.values())):
        raise ValueError("表格与已分类的 53 条提示词不匹配，请检查两列正文和顺序")
    return {str(n): rows[n] for n in sorted(CATEGORIES)}


def originals():
    if not PATH.exists():
        return []
    rows = json.loads(PATH.read_text(encoding="utf-8"))
    result = []
    for n in sorted(CATEGORIES):
        title, text = rows[str(n)]
        result.append(dict(key=f"text_{n}", label=TITLES.get(n, title), title=title,
                           guide=text, group=CATEGORIES[n], kind="pick" if n in STYLE else "analysis",
                           style=STYLE.get(n, "")))
    return result


def install(path):
    rows = parse_workbook(path)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=PATH.parent, delete=False) as tmp:
        json.dump(rows, tmp, ensure_ascii=False)
    os.replace(tmp.name, PATH)
    return len(rows)


if __name__ == "__main__":
    import sys
    print("已导入提示词", install(Path(sys.argv[1])))
