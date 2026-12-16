"""本机 Chromium + Playwright，纯模拟数据，不出站。python -m tests.check_panel_interactions"""
from pathlib import Path
from shutil import which
import sys
from urllib.parse import urlsplit

from tests.test_ops import NOW_MS, ROWS, snap
from tests.test_panel import config
from tests.test_panel_reuse import handler
from xhsearch import board, ops_desk, ops_view, panel_view, people


def fixture():
    # 15 个项目：D-233 U4 之后 0–12 项的选项组不注入 .pick-tools，长组才走折叠 / 搜索 / 只看已选。
    h = handler(n_projects=15)
    _, _, fetched, ov = h._strategy_board()
    h._view = h._cached_view = lambda: (ov, "", fetched)
    h._alerts = lambda: ("", [])
    h.deps.keeping = h.deps.resolutions = None
    labels = ["DEMO_phase1"] + [f"DEMO{i}_phase1" for i in range(1, 10)]
    codes = [name.split("_")[0] for name in labels]
    html = {
        "ops": ops_view.page(notes=snap(ROWS[:-1]), manual=None, labels=labels, now_ms=NOW_MS,
                             desk={c: ops_desk.DeskStatus(ok=True) for c in codes},
                             desk_codes=[ops_desk.DeskCode(c) for c in codes], ai_on=True),
        "strategy": h._strategy_page(),
        "monitor": panel_view.overview_page(overview=ov, error="", fetched_at=fetched, config=config(),
                                            csrf="sample", resolvable=True),
    }
    now = int(fetched * 1000)
    settings = h.deps.settings
    result = board.build(ov, settings, now_ms=now)
    html["board"] = panel_view.board_page(query=result.query, board=result, problems=[], error="", fetched_at=fetched)
    for route, mod, render in (("data", board, panel_view.data_page), ("people", people, panel_view.people_page)):
        query = mod.Query()
        html[route] = render(query=query, problems=[], found=mod.search(ov, settings, query, now_ms=now),
                             error="", fetched_at=fetched)
    return html, h._overview_payload()


def check(browser, width, dest):
    pages, overview = fixture()
    errors, calls = [], []
    running = False

    def route(r):
        u = urlsplit(r.request.url)
        calls.append(u.path + ("?" + u.query if u.query else ""))
        if u.hostname != "demo.invalid":
            errors.append(r.request.url)
            return r.abort()
        if r.request.method == "POST" and u.path == "/api/ops/upload":
            return r.fulfill(json={
                "ok": True,
                "message": "已交给写作台",
                "receipt": {
                    "code": "DEMO", "record_id": "recUP1", "row_saved": True,
                    "file_stored": True, "desk_outcome": "queued", "desk_delivered": True,
                    "unfinished": [],
                },
                "regions": {"code": "DEMO", "revision": 1},
            })
        if r.request.method != "GET":
            errors.append(r.request.url)
            return r.abort()
        if u.path[1:] in pages:
            return r.fulfill(content_type="text/html; charset=utf-8", body=pages[u.path[1:]])
        if u.path == "/api/trial":
            return r.fulfill(json={"job": {"running": running}, "enabled": False, "hint": "模拟试跑"})
        return r.fulfill(json=overview if u.path == "/api/overview" else {})

    page = browser.new_page(viewport={"width":width, "height":855})
    page.set_default_timeout(3000)
    page.route("**/*", route)
    page.on("pageerror", lambda e: errors.append(str(e)))
    q = page.locator
    for name in pages:
        page.goto("http://demo.invalid/" + name)
        page.wait_for_load_state("networkidle")
        assert page.evaluate("document.documentElement.scrollWidth") <= width, name
        if dest:
            page.screenshot(path=dest / f"{name}{width}.png")
        if name == "ops":
            select = q("#opsProject")
            assert q(".ops-project:visible").count() == 1
            for part in ("node", "metric", "files", "finding", "head"):
                q(f"#opsJump [data-part={part}]").click()
                assert q(f"#opsJump [data-part={part}]").get_attribute("aria-pressed") == "true", errors
            node = q(".ops-project:visible input[name=text][value='']").first
            node.fill("保留草稿")
            upload = q(".ops-project:visible input[type=file]").first
            up_note = q(".ops-project:visible form[data-ops=upload] input[name=note]").first
            upload.set_input_files({"name":"first.txt", "mimeType":"text/plain", "buffer":b"first"})
            up_note.fill("第一份说明")
            page.evaluate("""() => {
                window.__holdUpload = new Promise(r => { window.__releaseUpload = r; });
                const origFetch = window.fetch.bind(window);
                window.fetch = (url, opts) => String(url).includes('/api/ops/upload')
                    ? window.__holdUpload.then(() => origFetch(url, opts))
                    : origFetch(url, opts);
            }""")
            q(".ops-project:visible form[data-ops=upload] button[type=submit]").first.click()
            page.wait_for_function("document.querySelector('.ops-project:not([hidden]) form[data-ops=upload]').dataset.busy === '1'")
            upload.set_input_files({"name":"demo.txt", "mimeType":"text/plain", "buffer":b"demo"})
            up_note.fill("第二份未发说明")
            page.evaluate("window.__releaseUpload()")
            page.wait_for_function("!document.querySelector('.ops-project:not([hidden]) form[data-ops=upload]').dataset.busy")
            assert up_note.input_value() == "第二份未发说明" and upload.input_value().endswith("demo.txt")
            select.select_option(index=1)
            assert "未保存" in q("#opsProject option").first.text_content()
            select.select_option(index=0)
            assert node.input_value() == "保留草稿" and upload.input_value().endswith("demo.txt")
            height = page.evaluate("document.body.scrollHeight")
            select.select_option(value="")
            assert q(".ops-project:visible").count() == 10
            print(width, "ops px", page.evaluate("document.body.scrollHeight"), "->", height)
            page.evaluate("location.hash = 'p-DEMO2'")
            page.wait_for_function("document.querySelector('#opsProject').value === 'DEMO2'")
        elif name == "strategy":
            q("#strategyJump a[href='#s-pin']").click()
            assert q("#s-pin").is_visible()
            q("#strategyJump a[href='#s-period']").click()
            assert q("#s-period").is_visible()
        elif name in ("board", "people", "data"):
            folds = q(".dl-cond:not([open]) summary")
            if folds.count():
                folds.first.click()
            search = q(".pick-tools input").first
            search.fill("demo14")
            search.press("Enter")
            assert q(".dl-picks input[name=t]:visible").count() == 1, name
            q(".dl-picks input[name=t]:visible").check()
            search.fill("demo7")
            assert page.evaluate("new FormData(document.querySelector('.dl-form')).getAll('t')") == ["tbl14"]
            only = q(".pick-tools .pick-only").first
            only.click()                    # 只看已选 + 搜索词 = 交集，且不清搜索词
            assert search.input_value() == "demo7", name
            assert q(".dl-picks input[name=t]:visible").count() == 0, name
            search.fill("")                 # 清词：仍只看已选 → 回到那一项
            assert q(".dl-picks input[name=t]:visible").count() == 1, name
            only.click()                    # 都清空：恢复折叠态（前 12 项 ∪ 已选）
            assert q(".dl-picks input[name=t]:visible").count() == 13, name
            assert page.evaluate("document.documentElement.scrollWidth") <= width, name
        else:
            assert "/api/trial?job=1" in calls and "/api/trial" not in calls
            q(".todo-jump a").first.click()
            page.wait_for_function("document.querySelector('#todoList').getBoundingClientRect().top < 100")
            assert q("#todoList").bounding_box()["y"] >= 55
            q("details.monitor-help summary").first.click()
            q(".todo-jump a").last.click()
            assert q("details.monitor-help").evaluate("d => d.open")
            q("#workProject").select_option(index=1)
            q("#reasonFilter").select_option(index=1)
            q("#filter").fill("临时检索")
            q("#workClear").click()
            assert not q("#filter").input_value() and q("#workProject").input_value(), \
                "清空筛选只清关键词 / 问题 / 流量 / 状态，保留当前项目"
            assert q("#reasonFilter").input_value() == "all" and q("#workClear").is_disabled()
            q("#trialFold summary").first.click()
            page.wait_for_function("document.querySelector('#trialStatus').textContent.includes('模拟试跑')")
            assert calls.count("/api/trial") == 1
            running = True
            page.reload()
            page.wait_for_function("document.querySelector('#trialFold').open")
            page.wait_for_load_state("networkidle")
            assert calls.count("/api/trial") == 2
        assert not errors, errors
    page.close()


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if dest:
        dest.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=which("chromium"))
        for width in (390, 1366):
            check(browser, width, dest)
        browser.close()
