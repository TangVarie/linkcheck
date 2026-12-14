"""运营面板 E2 单测：同权限/项目/输入版本在途读取合并、上传世代与多实例版本防旧卡回写、版本关联诚实展示、慢读超时释放且不占满 2 个上传槽。

全部离线，零第三方依赖（仅 Python 标准库 + node 跑真实 _OPS_SCRIPT），代号与项目名均为合成样例。
"""

import concurrent.futures as cf
import json
import shutil
import subprocess
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.test_ops import FakeFeed, FakeWorkspace, LABELS, NOW_MS, ROWS, b64, page, snap
from tests.test_ops_drafts import StatefulNotesTable, TestOpsDraftPreservationScript
from tests.test_strategy import FrozenDatetime, NOW
from xhsearch import ops, ops_desk, ops_view, panel, panel_view, summary, transport
from xhsearch.config import Settings

URL = "https://desk.example.cn"
TOKEN_A = "a" * 40
TOKEN_B = "b" * 40


def _resp(http_status: int = 200, **payload):
    return transport.Response(http_status, "application/json", json.dumps(payload, ensure_ascii=False))


class TestSameAuthCoalescingAndIsolation(unittest.TestCase):
    def test_eight_projects_four_same_auth_users_cold_open_coalesces_36_to_9(self):
        orig_dt = panel.datetime
        panel.datetime = FrozenDatetime
        self.addCleanup(setattr, panel, "datetime", orig_dt)

        settings = Settings()
        projects = [
            summary.build_snapshot(
                label=f"DEMO{j}_phase1", app_token="bascnEXAMPLE", table_id=f"tbl{j}",
                settings=settings, now=NOW, records=[], truncate=False,
            )
            for j in range(8)
        ]
        overview = summary.Overview(projects=projects, generated_at=NOW)
        cache = NS(view=lambda: (overview, "", NOW.timestamp()), snapshot=lambda: (overview, "", NOW.timestamp()))
        cfg = panel.PanelConfig(password="example", secret=b"x" * 32, registry_target="demo", read_only=False)
        calls = []
        calls_lock = threading.Lock()

        def send(method, url, *_a, **_k):
            with calls_lock:
                calls.append(url)
            time.sleep(0.015)
            return _resp(200, codes=[{"code": f"DEMO{j}", "projects": [f"DEMO{j}_示例"]} for j in range(8)], projects=[])

        desk = ops_desk.Desk(URL, TOKEN_A, send=send, log=lambda *_: None)
        feed = FakeFeed(snap([]))
        ops_svc = ops.Ops(feed, lambda: None, desk, log=lambda *_: None)

        def make_handler():
            h = panel.PanelHandler.__new__(panel.PanelHandler)
            h.headers = {}
            h.path = "/ops"
            h._session_token = lambda: "example"
            h.log_message = lambda *_: None
            h.server = NS(deps=panel._Deps(
                cfg, cache, settings=settings, render_page=panel_view.overview_page,
                resolutions=NS(snapshot=lambda: {}, enabled=True, _version=1),
                manual=feed, ops=ops_svc,
            ))
            return h

        barrier = threading.Barrier(4, timeout=5)

        def open_ops(_idx):
            h = make_handler()
            barrier.wait()
            return h._ops_page()

        with cf.ThreadPoolExecutor(max_workers=4) as pool:
            pages = list(pool.map(open_ops, range(4)))

        self.assertEqual(len(pages), 4)
        self.assertTrue(all("DEMO7" in html for html in pages))
        self.assertEqual(len(set(calls)), 9)
        self.assertLessEqual(len(calls), 9, f"8 项目 4 同权限并发冷开应 <=9 次请求，实测 {len(calls)}")
        self.assertEqual(len(calls), 9)

        # 缓存热态下再次打开：0 次额外出站请求
        make_handler()._ops_page()
        self.assertEqual(len(calls), 9)

    def test_codes_accepts_nested_versions_and_reuses_equivalent_cache_key(self):
        send = mock.Mock(return_value=_resp(200, codes=[{"code": "DEMO", "projects": ["DEMO_示例"]}]))
        desk = ops_desk.Desk(URL, TOKEN_A, send=send, log=lambda *_: None)
        self.assertTrue(desk.codes(input_version={"project": [4]}))
        self.assertTrue(desk.codes(input_version={"project": [4]}))
        self.assertTrue(desk.codes(input_version=[5]))
        self.assertEqual(send.call_count, 2)

    def test_eight_simultaneous_same_code_reads_send_single_outbound_get(self):
        calls = []
        entered = threading.Event()
        release = threading.Event()

        def send(method, url, *_a, **_k):
            calls.append(url)
            entered.set()
            release.wait(timeout=2.0)
            return _resp(200, in_brief=True, projects=[{"name": "DEMO_示例", "card": {"status": "ready", "version": 2}}])

        desk = ops_desk.Desk(URL, TOKEN_A, send=send, log=lambda *_: None)
        with cf.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(desk.status, "DEMO") for _ in range(8)]
            self.assertTrue(entered.wait(timeout=2.0))
            time.sleep(0.03)
            release.set()
            results = [f.result() for f in futs]

        self.assertEqual(len(calls), 1)
        self.assertTrue(all(r.ok and r.projects[0].card.version == 2 for r in results))

    def test_strict_isolation_across_auth_subject_token_and_input_version(self):
        seen = []
        lock = threading.Lock()

        def send(method, url, headers, *_a, **_k):
            auth = headers.get("Authorization", "")
            with lock:
                idx = len(seen) + 1
                seen.append((url, auth))
            return _resp(200, projects=[{"name": "DEMO_示例", "card": {"status": "ready", "version": idx}}])

        desk = ops_desk.Desk(URL, TOKEN_A, send=send, log=lambda *_: None)
        # 不同 auth_subject 绝不共享在途或缓存
        res_a = desk.status("DEMO", auth_subject="team_alpha")
        res_b = desk.status("DEMO", auth_subject="team_beta")
        self.assertNotEqual(res_a.projects[0].card.version, res_b.projects[0].card.version)
        self.assertEqual(len(seen), 2)

        # 不同 bearer token 绝不共享
        res_tok_b = desk.status("DEMO", token=TOKEN_B)
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[-1][1], f"Bearer {TOKEN_B}")
        self.assertNotEqual(res_a.projects[0].card.version, res_tok_b.projects[0].card.version)

        # 同授权但请求更高的 input_version 时，绝不复用低版本缓存
        res_v5 = desk.status("DEMO", auth_subject="team_alpha", input_version=4)
        self.assertEqual(len(seen), 4)
        self.assertEqual(res_v5.projects[0].card.version, 4)

        # 单独某一个非默认 auth_subject 的 401 不污染默认主体的 denied 状态
        fail_desk = ops_desk.Desk(
            URL, TOKEN_A,
            send=lambda m, u, h, *a, **k: _resp(401, detail="bad") if h.get("Authorization") == f"Bearer {TOKEN_B}" else _resp(200, projects=[]),
            log=lambda *_: None,
        )
        self.assertEqual(fail_desk.status("DEMO", token=TOKEN_B).http, 401)
        self.assertFalse(fail_desk.denied)
        self.assertTrue(fail_desk.is_denied(auth_subject="") is False)


class TestStaleCardWritebackBlocking(unittest.TestCase):
    def test_pre_upload_inflight_read_never_overwrites_cache_across_t3_to_t60(self):
        """精确复现 aw_ops.py.txt 时序：t=0 旧读在途，t=1 上传入队，t=2 旧读返回 v1，t=3/59/60 均必须看到 v2。"""
        reads = []
        started = threading.Event()
        release = threading.Event()

        def race(method, *_a, **_k):
            if method == "POST":
                return _resp(200, status="queued")
            reads.append(1)
            old = len(reads) == 1
            if old:
                started.set()
                assert release.wait(4)
            return _resp(
                200,
                projects=[{
                    "name": "demo",
                    "card": {"status": "ready" if old else "pending", "version": 1 if old else 2},
                }],
            )

        clock = [0.0]
        desk = ops_desk.Desk(URL, TOKEN_A, send=race, log=lambda *_: None, clock=lambda: clock[0])
        with cf.ThreadPoolExecutor(max_workers=2) as pool:
            earlier = pool.submit(desk.status, "DEMO")
            self.assertTrue(started.wait(4))
            follower = pool.submit(desk.status, "DEMO")
            time.sleep(0.02)
            clock[0] = 1.0
            sub = desk.submit("DEMO", "方向", "2026-12-13", "", "test.txt", b"test")
            self.assertEqual(sub.outcome, "queued")
            clock[0] = 2.0
            release.set()
            old_leader = earlier.result()
            old_follower = follower.result()
            self.assertTrue(old_leader.stale and not old_leader.ok, "过期世代的旧读回包必须被标为 stale 拦下")
            self.assertTrue(old_follower.stale and not old_follower.ok, "合并跟随者同样不得拿到上传前的旧版 v1")

            for t in (3.0, 59.0, 60.0):
                clock[0] = t
                cur = desk.status("DEMO")
                self.assertTrue(cur.ok)
                self.assertEqual(cur.projects[0].card.version, 2, f"t={t}s 绝不能回退到旧版 v1")
        self.assertEqual(len(reads), 2, "t=3 新读一次并缓存 60s，t=59/t=60 命中新版缓存")

    def test_multi_instance_server_version_regression_is_blocked_without_poisoning_cache(self):
        clock = [10.0]
        replies = [
            # 第 1 次（实例 A）：已观测到版本 3
            _resp(200, projects=[{
                "name": "DEMO_示例",
                "card": {"status": "ready", "version": 3},
                "history": [{"version": 3, "status": "ready", "at": "2026-12-13T10:00:00+08:00"}],
            }]),
            # 第 2 次（61s 后命中滞后实例 B）：回退到版本 2 且无 open → 必须拦下且不写缓存
            _resp(200, projects=[{
                "name": "DEMO_示例",
                "card": {"status": "ready", "version": 2},
                "history": [{"version": 2, "status": "ready", "at": "2026-12-12T10:00:00+08:00"}],
            }]),
            # 第 3 次（紧接着无需等 60s，再次请求命中正常实例 A）：拿到版本 3 + 新版 v4 整理中
            _resp(200, projects=[{
                "name": "DEMO_示例",
                "card": {"status": "ready", "version": 3, "open": "pending"},
                "history": [
                    {"version": 4, "status": "pending", "at": "2026-12-13T10:05:00+08:00"},
                    {"version": 3, "status": "ready", "at": "2026-12-13T10:00:00+08:00"},
                ],
            }]),
        ]
        desk = ops_desk.Desk(URL, TOKEN_A, send=lambda *_a, **_k: replies.pop(0), log=lambda *_: None, clock=lambda: clock[0])
        first = desk.status("DEMO")
        self.assertEqual(first.projects[0].card.version, 3)

        clock[0] = 75.0
        lagging = desk.status("DEMO")
        self.assertFalse(lagging.ok)
        self.assertTrue(lagging.stale, "多实例返回低版本 v2 < v3 必须拦下")

        clock[0] = 76.0
        recovered = desk.status("DEMO")
        self.assertTrue(recovered.ok, "被拦下的旧回包未写入缓存，下一秒即可正常恢复到新版")
        self.assertEqual(recovered.projects[0].card.open, "pending")


class TestAutowriterVersionCorrelation(unittest.TestCase):
    def test_correlate_upload_distinguishes_organizing_ready_failed_duplicate_and_uncertain(self):
        # 1) autowriter 真实形态：v3 ready + 本次入队 v4 pending → organizing（绝不误称本文件已整理完成）
        st_organizing = ops_desk.parse_status({
            "in_brief": True,
            "projects": [{
                "name": "DEMO_示例",
                "card": {"status": "ready", "version": 3, "open": "pending"},
                "history": [
                    {"version": 4, "status": "pending", "at": "2026-12-13T10:00:00+08:00"},
                    {"version": 3, "status": "ready", "at": "2026-12-12T10:00:00+08:00"},
                ],
            }],
        })
        c1 = ops_desk.correlate_upload((("DEMO_示例", "queued", 4),), st_organizing)
        self.assertTrue(c1["correlated"])
        self.assertFalse(c1["this_file_ready"])
        self.assertEqual(c1["projects"][0]["state"], "organizing")

        # 2) v4 整理完成变为 ready → this_file_ready=True
        st_ready = ops_desk.parse_status({
            "in_brief": True,
            "projects": [{
                "name": "DEMO_示例",
                "card": {"status": "ready", "version": 4},
                "history": [{"version": 4, "status": "ready", "at": "2026-12-13T10:03:00+08:00"}],
            }],
        })
        c2 = ops_desk.correlate_upload((("DEMO_示例", "queued", 4),), st_ready)
        self.assertTrue(c2["correlated"] and c2["this_file_ready"])
        self.assertEqual(c2["projects"][0]["state"], "ready")

        # 3) 上传回执未带版本号（旧实例或关联不明）→ project_latest，绝不声称 this_file_ready
        c_uncertain = ops_desk.correlate_upload((("DEMO_示例", "queued", None),), st_ready)
        self.assertFalse(c_uncertain["correlated"])
        self.assertFalse(c_uncertain["this_file_ready"])
        self.assertEqual(c_uncertain["mode"], "project_latest")

        c_empty = ops_desk.correlate_upload((), st_ready)
        self.assertFalse(c_empty["correlated"] or c_empty["this_file_ready"])
        self.assertEqual(c_empty["mode"], "project_latest")

        # 4) duplicate 文件复用既有版本 → 不冒充本次新整理刚完成
        c_dup = ops_desk.correlate_upload((("DEMO_示例", "duplicate", 4),), st_ready)
        self.assertFalse(c_dup["this_file_ready"])
        self.assertEqual(c_dup["projects"][0]["state"], "duplicate_existing")

    def test_ops_upload_renders_honest_project_latest_notice_when_version_uncorrelated(self):
        table = StatefulNotesTable()
        feed = FakeFeed(snap(table.all_rows()))
        feed.notes_reload = lambda *, files=False: setattr(feed, "snapshot", snap(table.all_rows()))

        def send(method, url, *_a, **_k):
            if method == "POST":
                # 模拟未返回项目版本号的 queued 回包
                return _resp(200, status="queued", message="已交给后台：1 个写作台项目，几分钟后整理好", projects=[])
            if "/ops/codes" in url:
                return _resp(200, codes=[{"code": "DEMO", "projects": ["DEMO_示例"]}])
            return _resp(200, in_brief=True, projects=[{
                "name": "DEMO_示例",
                "card": {"status": "ready", "version": 2, "at": "2026-12-12T10:00:00+08:00"},
            }])

        desk = ops_desk.Desk(URL, TOKEN_A, send=send, log=lambda *_: None)
        svc = ops.Ops(feed, lambda: FakeWorkspace(table), desk, log=lambda *_: None)
        out = svc.act(
            "upload",
            {
                "kind": "方向", "code": "DEMO", "day": "2026-12-13", "note": "新方向",
                "filename": "dir.md", "content_b64": b64(b"# dir"),
            },
            labels=LABELS, closed=[], now_ms=NOW_MS, partial=True,
        )
        vc = out["receipt"]["version_correlation"]
        self.assertFalse(vc["correlated"])
        self.assertFalse(vc["this_file_ready"])
        self.assertEqual(vc["mode"], "project_latest")
        self.assertIn(ops_view.CARD_UNCORRELATED, out["regions"]["head"])


class TestTimeoutWaiterReleaseAndTwoSlotProtection(unittest.TestCase):
    def test_slow_reads_release_waiters_on_timeout_and_never_starve_2_server_slots_for_upload(self):
        """模拟 autowriter _OPS_LIMITER = CapacityLimiter(2)：慢读卡住时等待者按超时释放，且第 2 槽始终留给上传秒过。"""
        server_slots = threading.BoundedSemaphore(2)
        first_get_entered = threading.Event()
        release_hung_get = threading.Event()
        get_count = [0]
        post_count = [0]
        healthy = [False]
        cnt_lock = threading.Lock()

        def two_slot_server(method, url, *_a, **_k):
            acquired = server_slots.acquire(timeout=0.25)
            if not acquired:
                raise AssertionError("写作台 2 个并发槽被慢读占满，上传被饿死！")
            try:
                if method == "POST":
                    with cnt_lock:
                        post_count[0] += 1
                    return _resp(200, status="queued", projects=[{"name": "DEMO0_示例", "result": "queued", "version": 2}])
                with cnt_lock:
                    get_count[0] += 1
                    is_hung = not healthy[0]
                if is_hung:
                    first_get_entered.set()
                    release_hung_get.wait(timeout=2.0)
                    return _resp(200, projects=[{"name": "DEMO0_示例", "card": {"status": "ready", "version": 1}}])
                return _resp(200, projects=[{"name": "DEMO0_示例", "card": {"status": "pending", "version": 2}}])
            finally:
                server_slots.release()

        desk = ops_desk.Desk(URL, TOKEN_A, send=two_slot_server, log=lambda *_: None, wait_timeout=0.12)
        waiters_released = threading.Event()
        completed_count = [0]

        def run_read(code: str):
            try:
                return desk.status(code)
            finally:
                with cnt_lock:
                    completed_count[0] += 1
                    if completed_count[0] >= 15:
                        waiters_released.set()

        with cf.ThreadPoolExecutor(max_workers=18) as pool:
            t_reads_start = time.monotonic()
            # 16 个并发状态读取横跨 8 个项目同时涌入
            read_futs = [pool.submit(run_read, f"DEMO{i % 8}") for i in range(16)]
            self.assertTrue(first_get_entered.wait(timeout=1.0))

            # 此时第 1 个慢读正占着服务端 1 个槽；发起上传必须立即走第 2 个槽完成，绝不被饿死
            t0 = time.monotonic()
            sub = desk.submit("DEMO0", "方向", "2026-12-13", "说明", "doc.md", b"# doc")
            upload_elapsed = time.monotonic() - t0
            self.assertEqual(sub.outcome, "queued")
            self.assertLess(upload_elapsed, 0.10, f"上传不应等待慢读，实测耗时 {upload_elapsed:.3f}s")

            # 其余 15 个等待读取应在 wait_timeout (~0.12s) 内全部释放返回，不连环重发占槽
            self.assertTrue(waiters_released.wait(timeout=0.35), "15 个等待者未在超时窗口内及时释放")
            self.assertLess(time.monotonic() - t_reads_start, 0.35)
            self.assertEqual(get_count[0], 1, "超时释放等待者不得追发踩踏 GET")

            # 放行卡住的旧读，随后切回健康状态验证槽位完整恢复且看到新版 v2
            healthy[0] = True
            release_hung_get.set()
            for f in read_futs:
                f.result(timeout=1.0)

        fresh = desk.status("DEMO0")
        self.assertTrue(fresh.ok)
        self.assertEqual(fresh.projects[0].card.version, 2)
        self.assertEqual(post_count[0], 1)


@unittest.skipUnless(shutil.which("node"), "没装 node")
class TestFrontendStaleCardDomGuard(unittest.TestCase):
    def run_dom(self, steps, replies, *, html_text=None):
        helper = TestOpsDraftPreservationScript()
        return helper.run_dom(steps, replies, html_text=html_text)
    def test_frontend_blocks_older_card_version_from_overwriting_newer_project_head(self):
        statuses = {
            "DEMO": ops_desk.DeskStatus(ok=True, projects=(
                ops_desk.DeskProject("DEMO_示例项目", ops_desk.Card(status="ready", version=2)),
            )),
        }
        initial_html = page(desk=statuses)
        steps = """
        var demoBox = qa("[data-code]").filter(function(b){ return b.getAttribute("data-code") === "DEMO"; })[0];
        var upForm = q("form[data-ops=upload]", demoBox);
        q("[name=note]", upForm).value = "上传第三版";
        q("[name=paste]", upForm).value = "新资料正文";
        upForm.fire("submit");
        await tick(); await tick();
        report.versAfterUpload = demoBox.getAttribute("data-desk-versions");

        // 模拟一条乱序晚到的旧局部回包（携带 desk_versions=1 试图把背景卡盖回第 1 版），而文件表更新正常生效
        var delBtn = qa("button[data-ops-delete]", demoBox)[0];
        delBtn.fire("click");
        await tick(); await tick();
        report.versAfterStale = demoBox.getAttribute("data-desk-versions");
        report.boxText = demoBox.innerHTML || demoBox.textContent;
        report.filesHtml = q("[data-ops-rows=files]", demoBox).innerHTML;
        """
        replies = [
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "message": "已交给写作台",
                    "receipt": {
                        "code": "DEMO", "record_id": "recUP3", "row_saved": True,
                        "file_stored": True, "desk_outcome": "queued", "desk_delivered": True,
                        "unfinished": [],
                    },
                    "regions": {
                        "code": "DEMO",
                        "desk_versions": {"DEMO_示例项目": 3},
                        "head": "<p class=mn-line>写作台：DEMO</p><div class=mn-line>背景卡 · <b>DEMO_示例项目</b>：整理好了（第 3 版）</div>",
                        "rows": {"files": "<table><tr><td>新资料</td></tr></table>"},
                    },
                },
            },
            {
                "ok": True,
                "j": {
                    "ok": True,
                    "message": "删了",
                    "receipt": {"code": "DEMO", "deleted": True, "unfinished": []},
                    "regions": {
                        "code": "DEMO",
                        "desk_versions": {"DEMO_示例项目": 1},
                        "head": "<p class=mn-line>写作台：DEMO</p><div class=mn-line>背景卡 · <b>DEMO_示例项目</b>：整理好了（第 1 版）</div>",
                        "rows": {"files": "<table><tr><td>已删旧行后的列表</td></tr></table>"},
                    },
                },
            },
        ]
        got = self.run_dom(steps, replies, html_text=initial_html)
        self.assertEqual(json.loads(got["versAfterUpload"]), {"DEMO_示例项目": 3})
        self.assertEqual(json.loads(got["versAfterStale"]), {"DEMO_示例项目": 3}, "前端版本水位绝不回退")
        self.assertIn("已删旧行后的列表", got["filesHtml"], "文件列表的正常局部刷新照常生效")


if __name__ == "__main__":
    unittest.main()
