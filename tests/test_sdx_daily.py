"""只测试日检。手动试跑仍使用 TikHub。"""
import json
import unittest

from tests.test_search_daily import Day, one_table
from xhsearch import search_daily, transport, visibility


def response(token, *numbers):
    return transport.Response(200, "application/json", json.dumps({
        "items": [{"note_id": f"{abs(n):024x}", "is_ad": n < 0} for n in numbers],
        "next_page_token": token, "points": {"cost": 10},
    }))


class BackupSearch(unittest.TestCase):
    def setUp(self):
        self.day = Day()
        self.requests = []

    def search(self, *responses):
        it = iter(responses)

        def send(req, timeout):
            self.assertEqual(req.method, "POST")
            self.assertEqual(req.url, "https://mcp.socialdatax.com/socialdatax/api/v1/xhs/note/search")
            self.requests.append(json.loads(req.body))
            return next(it)

        return self.day.run(one_table(), send=send, search_provider="socialdatax")

    def test_opaque_tokens_rotate_across_an_empty_page(self):
        result = self.search(response("opaque+1==", 1, -2), response("opaque/2"), response("", 1, 3))
        self.assertEqual(result.requests, 3)
        self.assertEqual(result.ledger["provider"], "socialdatax")
        self.assertEqual(result.ledger["confirmed_spend"], 0.30)
        self.assertEqual([r.get("page_token") for r in self.requests], [None, "opaque+1==", "opaque/2"])
        self.assertEqual(set(self.requests[0]), {"keyword", "sort_type"})
        self.assertNotIn("opaque", str(self.day.result()) + str(self.day.logs))
        state = self.day.state()
        listing = visibility.listing(search_daily.round_for(state.data["day"]),
                                     visibility.keyword_hash(self.requests[0]["keyword"]), state)
        self.assertTrue(listing.complete)
        self.assertEqual(listing.organic, [f"{i:024x}" for i in [1, 3]])
        self.assertEqual(listing.paid, {f"{2:024x}"})

    def test_cap_is_checked_before_each_page_and_resume_is_same_channel_only(self):
        self.day.cap = .21
        self.search(response("a", 1), response("b", 2))
        self.assertEqual(len(self.requests), 2)
        self.day.cap = 1
        self.assertEqual(self.day.run(one_table()).status, "provider_changed")
        self.search(response("", 3))
        self.assertEqual(self.requests[-1].get("page_token"), "b")
        self.assertEqual(self.day.state().yuan, .30)

    def test_early_end_is_not_absence(self):
        out = self.search(response("a", 1), response("", 2))
        self.assertIn("没查全 1", out.line)
        self.assertEqual(out.requests, 2)
        from tests.test_search_daily_brief import view_of
        from xhsearch import search_daily_view
        brief = search_daily_view.monitor_brief(view_of(self.day.table.value(search_daily.KEY_RESULT)))
        self.assertIn("SocialDataX", brief)
        self.assertNotIn("可以按下面第 1 步做", brief)

    def test_loop_is_not_counted_as_another_page(self):
        result = self.search(response("a", 1), response("a", 1))
        self.assertEqual(result.requests, 2)
        self.assertIn("没查全 1", result.line)
        self.assertEqual(result.ledger["kept_items"], 1)

    def test_business_error_over_http_200_is_not_confirmed_spend(self):
        result = self.search(transport.Response(200, "application/json", '{"code":1401,"message":"auth"}'))
        self.assertEqual(result.ledger["confirmed_spend"], 0)
        self.assertEqual(result.ledger["unknown_pending"], .10)
        self.assertNotIn("TikHub", result.line)
