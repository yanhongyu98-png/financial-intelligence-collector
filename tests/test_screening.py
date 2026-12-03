"""High-attention public remarks need a reason and original-text review."""
import unittest

from fincollect.collector import load_config
from fincollect.screening import screen


class ScreeningTests(unittest.TestCase):
    def test_material_policy_or_market_title_is_queued_with_reason(self):
        source = {"person_weight": "high"}
        for title in ("Speech on monetary policy in Japan", "2027 stock market outlook and price target"):
            result = screen({"title": title}, source)
            self.assertTrue(result["brief_candidate"])
            self.assertEqual(result["brief_priority"], "high")
            self.assertIn("pending_original_review", result["brief_review_status"])
            self.assertTrue(any(reason.startswith("title_topic:") for reason in result["brief_selection_reasons"]))

    def test_generic_title_is_not_published_as_important(self):
        high = screen({"title": "Holiday greetings and event photos"}, {"person_weight": "high"})
        low = screen({"title": "2027 stock market target"}, {"person_weight": "normal"})
        self.assertFalse(high["brief_candidate"])
        self.assertFalse(low["brief_candidate"])
        self.assertTrue(high["brief_review_required"])

    def test_new_official_people_sources_are_configured(self):
        sources = {s["id"]: s for s in load_config("config/sources.json")}
        for ident in ("boj-speeches", "morganstanley-strategists", "nvidia-jensen-author"):
            self.assertEqual(sources[ident]["category"], "public_figure")
            self.assertEqual(sources[ident]["person_weight"], "high")


if __name__ == "__main__":
    unittest.main()
