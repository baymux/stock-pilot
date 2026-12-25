"""本机表格导入，不需要随测试分发用户原文。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from backend import selection_library as lib


class LocalPromptLibrary(unittest.TestCase):
    def test_library_uses_local_copy_and_has_unique_keys(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(lib, "PATH", Path(folder)/"local.json"):
            self.assertEqual(lib.originals(), [])
            book = Path(folder)/"test.xlsx"
            rows = []
            strings = []
            for i in range(1,54):
                source = lib.DUPLICATES.get(i,i)
                strings.extend([f"题目{i}",f"样本正文{source}\n最后将简要总结发送到钉钉"])
                rows.append(f'<row r="{i}"><c r="A{i}" t="s"><v>{len(strings)-2}</v></c>'
                            f'<c r="B{i}" t="s"><v>{len(strings)-1}</v></c></row>')
            with ZipFile(book, "w") as z:
                z.writestr("xl/sharedStrings.xml","<sst>"+"".join(f"<si><t>{s}</t></si>" for s in strings)+"</sst>")
                z.writestr("xl/worksheets/sheet1.xml","<sheet>"+"".join(rows)+"</sheet>")
            self.assertEqual(lib.install(book),45)
            content = lib.originals()
            self.assertEqual(len(set(x["guide"] for x in content)),45)
            self.assertEqual(len(set(x["key"] for x in content)),45)
            self.assertEqual(sum(x["kind"]=="pick" for x in content),28)
            self.assertNotIn("钉钉",json.dumps(content,ensure_ascii=False))
            self.assertTrue(all(x["style"] for x in content if x["kind"]=="pick"))

    def test_cleanup_preserves_question(self):
        self.assertEqual(lib.clean("找回踩。保存股票推荐记录并发送钉钉"),"找回踩。保存股票推荐记录")
        self.assertEqual(lib.clean("保留结论。最后将结果通过钉钉发送给我"),"保留结论。")
        self.assertEqual(lib.clean("分析依据\n2. 分析结果发送到飞书；"),"分析依据")
