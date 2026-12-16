"""同一份快照，按页复用分帖。python -m tests.test_panel_reuse 可离线计时。"""
from statistics import median
from time import perf_counter
from types import SimpleNamespace
from unittest import TestCase, mock

from tests.test_period_check import snapshot
from tests.test_strategy import F, NOW, build, rec, snap, xhs
from xhsearch import board, panel, summary
from xhsearch.config import Settings


def handler(size=6, n_projects=10):
    settings = Settings()
    projects = []
    for n in range(n_projects):
        records = [rec(str(i), xhs(i+1), days=1+i%20, comments=i%90,
                       tags=[settings.tags.risk] if i == 2 else [],
                       checked_hours=90 if i == 1 else 2,
                       **{F.surge_time: int(NOW.timestamp()*1000) - 3600000})
                   for i in range(size)]
        projects.append(snap(records, label=f"DEMO{n}_phase1", table_id=f"tbl{n}"))
    ov = summary.Overview(projects=projects, generated_at=NOW)
    feed = snapshot([], {p.table_id: ("2026-11-10", "2026-12-09") for p in projects})
    h = object.__new__(panel.PanelHandler)
    h.path = "/strategy"
    h.server = SimpleNamespace()
    h.server.deps = SimpleNamespace(settings=settings, manual=SimpleNamespace(view=lambda: feed), search_daily=None)
    h._strategy_board = lambda: (build(*projects), "", NOW.timestamp(), ov)
    h.log_message = lambda *args: (_ for _ in ()).throw(AssertionError(args))
    return h


def run(fn, reuse):
    original = board.build
    calls = []
    posts = board.posts_of

    def count(project, settings):
        calls.append(project.table_id)
        return posts(project, settings)

    def compare(*args, **kwargs):
        if not reuse:
            kwargs["post_cache"] = None
        return original(*args, **kwargs)

    with mock.patch.object(board, "build", compare), mock.patch.object(board, "posts_of", count):
        start = perf_counter()
        result = fn()
        return result, calls, (perf_counter() - start)*1000


class TestPanelReuse(TestCase):
    def test_same_alerts_and_totals_without_cross_request_reuse(self):
        h = handler()
        for fn in (h._paste_reminder, h._strategy_page, h._strategy_payload):
            expected, old, _ = run(fn, False)
            self.assertEqual(len(old), 20)
            for _ in range(2):
                actual, new, _ = run(fn, True)
                self.assertEqual(new, list(dict.fromkeys(old)))
                self.assertEqual(len(new), 10)
                self.assertEqual(actual, expected)


if __name__ == "__main__":
    h = handler(500)
    for fn in (h._paste_reminder, h._strategy_page, h._strategy_payload):
        times = {False: [], True: []}
        for i in range(7):
            results = []
            for use in (bool(i%2), not bool(i%2)):
                value, calls, ms = run(fn, use)
                assert len(calls) == (10 if use else 20)
                results.append(value)
                times[use].append(ms)
            assert results[0] == results[1]
        print(fn.__name__, "5000 rows, 7 pairs, 20 -> 10, identical, median ms:",
              *(round(median(times[k]), 2) for k in (False, True)))
