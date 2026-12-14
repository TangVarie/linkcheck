"""同一应用的两轮取数。保留字段和每页的真实解析路径，只替换 HTTP。"""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

import cli
from xhsearch import feishu, transport
from tests.test_feishu import ok


class TestWorkspaceReads(unittest.TestCase):
    def test_two_cycles(self):
        targets = [SimpleNamespace(label=f"P{i}", table_id=f"tbl{i}", app_token=f"base{i}",
                                   route="wiki" if i == 0 else "base") for i in range(10)]
        calls = []

        def fake(method, url, headers, *args, **kwargs):
            if "/auth/" in url:
                calls.append("auth")
                return transport.Response(200, "application/json", '{"code":0,"tenant_access_token":"fake"}')
            self.assertEqual(headers["Authorization"], "Bearer fake")
            if "/fields?" in url:
                calls.append("fields")
                return ok({"items": [{"field_name":"标题","type":1}], "has_more":False})
            calls.append("search")
            offset = int(parse_qs(urlparse(url).query).get("page_token", ["0"])[0])
            items = [{"record_id": f"rec{i}"} for i in range(offset, min(offset+200, 620))]
            return ok({"items":items, "total":620, "has_more":offset < 600, "page_token":str(offset+200)})

        results = []
        with mock.patch.object(transport, "request_with_retry", fake):
            for shared in (False, True):
                calls.clear()
                reads = []
                for _ in range(2):
                    tables = (cli._bitables(targets, "app", "secret") if shared else
                              [(t.label, feishu.Bitable("app", "secret", t.app_token, t.table_id, route=t.route))
                               for t in targets])
                    for label, t in tables:
                        fields = t.fields_meta()
                        self.assertIn("标题", fields)
                        rows = t.search(["标题"])
                        self.assertEqual(len(rows), 620)
                        reads.append((label, t.route, t.table_id, fields, rows))
                self.assertEqual((len(calls), calls.count("fields"), calls.count("search")),
                                 (102 if shared else 120, 20, 80))
                results.append(reads)
        self.assertEqual(*results)

    def test_parallel_renewal_and_app_isolation(self):
        def auth(url, headers, data, **kwargs):
            value = json.loads(data)["app_secret"]
            return transport.Response(200, "application/json", json.dumps({"tenant_access_token":value}))
        with mock.patch.object(transport, "post_with_retry", side_effect=auth) as request:
            first, other = feishu.Workspace("app", "old"), feishu.Workspace("app", "new")
            tables = [first.table("base", str(i)) for i in range(10)]
            with ThreadPoolExecutor(5) as pool:
                self.assertEqual(list(pool.map(lambda t: t.token(), tables)), ["old"]*10)
                first._auth._token = feishu._Token("expired", 0)
                self.assertEqual(list(pool.map(lambda t: t.token(), tables)), ["old"]*10)
            self.assertEqual(other.table("base", "0").token(), "new")
            self.assertEqual(request.call_count, 3)
