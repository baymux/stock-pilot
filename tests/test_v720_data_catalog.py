# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v7.2 数据目录与接口清单专项测试（含防漂移校验与脱敏校验，全离线）。"""

import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
import urllib.request

from backend import data_catalog
from backend.db import Database
from backend.server import create_server

ROOT = Path(__file__).resolve().parent.parent


class TestV720DataCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "catalog_test.db")

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_catalog_structure_and_required_fields(self) -> None:
        res = data_catalog.build_data_catalog(self.db)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["categories"]), 6)
        self.assertGreaterEqual(len(res["items"]), 20)
        self.assertEqual(res["summary"]["scheduled_jobs"], 0)
        self.assertEqual(res["summary"]["total_items"], len(res["items"]))
        self.assertGreater(res["summary"]["total_local_apis"], 30)

        valid_cats = {c["key"] for c in res["categories"]}
        seen_ids: set[str] = set()
        required = (
            "id", "category", "name", "desc", "modules", "local_apis",
            "primary_source", "fallback_sources", "upstream_urls",
            "update_trigger", "update_freq", "storage", "auth_mode",
            "auth_label", "runtime_status", "runtime_label",
        )
        for it in res["items"]:
            for k in required:
                self.assertIn(k, it, f"Missing '{k}' in {it.get('id')}")
            self.assertNotIn(it["id"], seen_ids)
            seen_ids.add(it["id"])
            self.assertIn(it["category"], valid_cats)
            self.assertTrue(it["local_apis"])

    def test_all_catalog_local_apis_exist_in_server(self) -> None:
        """防漂移测试：数据目录列出的每一条本地 /api 路径必须在 backend/server.py 真实存在。"""
        srv_txt = (ROOT / "backend/server.py").read_text(encoding="utf-8")
        exact_paths = set(re.findall(r'path == "(/api/[^"]+)"', srv_txt))
        for tup in re.findall(r'path in \(([^)]+)\)', srv_txt):
            exact_paths.update(re.findall(r'"(/api/[^"]+)"', tup))
        regex_patterns = [re.compile(pat) for pat in re.findall(r're\.fullmatch\(r"(/api/[^"]+)"', srv_txt)]

        for it in data_catalog.CATALOG_ITEMS:
            for api in it["local_apis"]:
                p = api["path"].replace("<code>", "600519").replace("<id>", "1")
                matched = p in exact_paths or any(rx.fullmatch(p) for rx in regex_patterns)
                self.assertTrue(matched, f"Catalog API {api['method']} {api['path']} (item={it['id']}) not found in server.py")

    def test_catalog_masks_secrets_and_reflects_configured_status(self) -> None:
        self.db.upsert_llm_model(
            {
                "id": "m_cat",
                "alias": "测试模型",
                "provider": "openai",
                "model": "gpt-cat-test",
                "api_key": "sk-SECRET-CATALOG-KEY",
                "base_url": "https://example.com/v1",
                "make_default": True,
            }
        )
        self.db.save_datasource_config(
            {
                "tushare_token": "ts-SECRET-CATALOG-TOKEN",
                "tavily_api_key": "tv-SECRET-CATALOG-KEY",
                "bocha_api_key": "bc-SECRET-CATALOG-KEY",
            }
        )
        res = data_catalog.build_data_catalog(self.db)
        raw = json.dumps(res, ensure_ascii=False)
        for secret in ("sk-SECRET-CATALOG-KEY", "ts-SECRET-CATALOG-TOKEN", "tv-SECRET-CATALOG-KEY", "bc-SECRET-CATALOG-KEY"):
            self.assertNotIn(secret, raw)

        self.assertTrue(res["summary"]["has_tushare"])
        self.assertTrue(res["summary"]["has_tavily"])
        self.assertTrue(res["summary"]["has_bocha"])
        self.assertEqual(res["summary"]["llm_models_count"], 1)

        by_id = {x["id"]: x for x in res["items"]}
        self.assertEqual(by_id["llm_ai_service"]["runtime_status"], "configured")
        self.assertEqual(by_id["web_search_optional"]["runtime_status"], "configured")

    def test_http_endpoint_and_frontend_anchors(self) -> None:
        srv = create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data/catalog", timeout=5) as r:
                self.assertEqual(r.status, 200)
                body = json.loads(r.read().decode("utf-8"))
            self.assertTrue(body["ok"])
            self.assertIn("summary", body)
            self.assertIn("categories", body)
            self.assertIn("items", body)
            self.assertIn("capabilities", body)
            self.assertIn("db_stats", body)
        finally:
            srv.shutdown()
            srv.server_close()

        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="data"', html)
        self.assertIn('id="tab-data"', html)
        self.assertIn('/data_catalog.js', html)


if __name__ == "__main__":
    unittest.main()
