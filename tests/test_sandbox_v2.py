"""Exercise the dashboard simulator against isolated real stores. No OS hooks or model calls."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.app import FlowApp


class TestDynamicSandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = FlowApp(Path(tmp.name), enable_os_watch=False, enable_win32_exec=False)
        self.addCleanup(app.stop)
        self.app = app
        self.sb = app.sandbox
        self.store = app.sim_storage
        app.sim_predictor._query_ollama = Mock(side_effect=AssertionError("unexpected model request"))

    def type_keys(self, keys):
        for key in keys:
            state = self.sb.process_key(key)
        return state

    def check_state(self, state, committed, composing="", pending=""):
        self.assertEqual(
            (state["committed_text"], state["composing"], state["pending_keys"]),
            (committed, composing, pending),
        )

    def test_length_and_history_do_not_authorize_commit(self):
        self.store.update_settings(dict(l2_auto_commit=True, l4_auto_commit=True, l68_auto_commit=True))
        for code, word in (("de", "的"), ("jntm", "今天"), ("wzsfme", "为什么"), ("lrqibazk", "乱七八糟")):
            with self.subTest(code=code):
                for _ in range(10):
                    self.store.record_normal_commit(code, word, 0)
                self.sb.reset()
                state = self.type_keys(code)
                self.check_state(state, "", code)
                self.check_state(self.sb.snapshot(), "", code)
                self.check_state(self.type_keys(" "), word)
        self.assertEqual(self.store.list_auto_commits(), [])

    def test_single_initial_requires_selection(self):
        state = self.type_keys("d")
        self.check_state(state, "", "d")
        self.assertEqual(state["candidates"][0]["text"], "的")
        self.assertEqual(self.type_keys("t")["candidates"], [])
        self.sb.reset()
        self.check_state(self.type_keys("d "), "的")
        self.check_state(self.type_keys("de"), "的", "de")

    def test_continuous_input_keeps_last_segment_open(self):
        state = self.type_keys("jntmwjshyiqicifj")
        self.check_state(state, "今天晚上一起", "cifj")
        events = list(reversed(self.store.get_recent_raw_events()))
        self.assertEqual([e["payload"]["code"] for e in events], ["jntm", "wjsh", "yiqi"])
        self.assertTrue(all(e["event_type"] == "auto_push" for e in events))
        self.check_state(self.type_keys(" "), "今天晚上一起吃饭")

    def test_single_syllable_and_full_phrase_compete(self):
        for code, expected in (
            ("jntmd tmqihfhk ", "今天的天气很好"),
            ("jntmdetmqihfhk ", "今天的天气很好"),
            ("zelidetmqi ", "这里的天气"),
            ("zelidetmduhb ", "这里得天独厚"),
            ("dedk ", "得到"),
            ("deti ", "得体"),
            ("deqt ", "的确"),
        ):
            with self.subTest(code=code):
                self.sb.reset()
                self.check_state(self.type_keys(code), expected)

    def test_wait_for_ambiguous_boundary(self):
        self.check_state(self.type_keys("zoyig"), "", "zoyig")
        self.check_state(self.type_keys("e"), "", "zoyige")
        self.check_state(self.type_keys(" "), "做一个")
        self.sb.reset()
        self.check_state(self.type_keys("zoyigkdu "), "座椅高度")
        self.sb.reset()
        self.check_state(self.type_keys("leyige "), "了一个")
        self.sb.reset()
        self.check_state(self.type_keys("zelidetmqi"), "这里", "detmqi")
        self.check_state(self.type_keys("h"), "这里的", "tmqih")

    def test_long_word_push_requires_the_following_key(self):
        self.check_state(self.type_keys("tshwsijx"), "", "tshwsijx")
        self.check_state(self.type_keys("y"), "童话世界", "y")
        self.sb.reset()
        self.check_state(self.type_keys("tshwsijm "), "通话时间")
        self.sb.reset()
        self.check_state(self.type_keys("wzsfme"), "", "wzsfme")
        self.check_state(self.type_keys("w"), "为什么", "w")

    def test_cross_boundary_transposition_does_not_consume_following_keys(self):
        state = self.type_keys("tshswijxnb")
        self.check_state(state, "", "tshswijx", "nb")
        self.assertEqual(state["candidates"][0]["correct_code"], "tshwsijx")
        self.assertEqual(self.store.list_typos(), [])
        self.check_state(self.sb.process_key("Backspace"), "", "tshswijx", "n")
        self.check_state(self.type_keys(" "), "童话世界", "n")
        event = self.store.get_recent_raw_events()[0]
        self.assertEqual(event["event_type"], "semantic_typo_pick")
        self.assertEqual(event["payload"]["raw_code"], "tshswijx")
        self.assertEqual(event["payload"]["correct_code"], "tshwsijx")
        self.assertEqual(self.store.list_key_confusions(1), [])

    def test_partial_pick_retains_unconsumed_suffix(self):
        self.store.update_settings({"auto_push_5th_key": False})
        self.check_state(self.type_keys("tshwsijxne"), "", "tshwsijx", "ne")
        self.check_state(self.type_keys("3"), "通话", "sijxne")
        self.assertEqual(self.store.get_recent_raw_events()[0]["payload"]["code"], "tshw")
        self.check_state(self.sb.process_key("Escape"), "通话")

    def test_queued_odd_key_still_accepts_a_vowel(self):
        self.check_state(self.type_keys("tshswijxni"), "", "tshswijx", "ni")
        self.check_state(self.type_keys(" "), "童话世界", "ni")
        self.check_state(self.type_keys(" "), "童话世界你")

    def test_mouse_does_not_silently_send_a_partial_sentence(self):
        self.type_keys("jntm de")
        self.check_state(self.sb.mouse_send(), "今天", "de")
        self.assertEqual(self.store.count_pending_staging(), 0)
        self.assertEqual(self.store.get_recent_raw_events()[0]["payload"]["code"], "jntm")

    def test_exact_homophones_and_canonical_aliases(self):
        for code, expected in (
            ("dusu", "读书"), ("hvyi", "会议"), ("ajqr", "安全"), ("qvnm", "去年"),
            ("tsbu", "同步"), ("tbsu", "投诉"),
        ):
            with self.subTest(code=code):
                self.sb.reset()
                state = self.type_keys(code)
                self.check_state(state, "", code)
                self.assertEqual(state["candidates"][0]["text"], expected)
                self.check_state(self.type_keys(" "), expected)
        self.assertEqual(self.store.list_typos(), [])

    def test_correction_alongside_legal_input_needs_confirmation(self):
        state = self.type_keys("jtnm")
        self.check_state(state, "", "jtnm")
        self.assertEqual(state["candidates"][1]["text"], "今天")
        self.assertEqual(state["candidates"][1]["type"], "semantic_typo")
        self.check_state(self.type_keys("u"), "今天")
        self.sb.reset()
        state = self.type_keys("dtxn")
        self.check_state(state, "", "dtxn")
        self.assertEqual(state["candidates"][0]["correct_code"], "drxn")
        self.check_state(self.type_keys(" "), "短信")

    def test_page_boundaries_and_selection_keys(self):
        state = self.type_keys("sijm")
        self.assertEqual([it["text"] for it in state["candidates"]], ["时间", "实践", "事件"])
        self.assertEqual(state["next_page_key"], "Tab")
        self.assertEqual(self.sb.process_key("Tab")["page"], 2)
        self.assertEqual(self.type_keys("v")["page"], 1)
        self.assertEqual(self.type_keys("v")["page"], 1)
        self.check_state(self.type_keys("i"), "事件")
        self.sb.reset()
        self.check_state(self.type_keys("sijm2"), "实践")
        self.sb.reset()
        self.type_keys("sijm")
        self.sb.process_key("Tab")
        self.check_state(self.type_keys("u"), "四件")

    def test_tab_and_v_keep_odd_prefix(self):
        self.check_state(self.sb.process_key("Tab"), "")
        self.type_keys("d")
        page = self.sb.process_key("Tab")
        self.assertEqual((page["page"], page["previous_page_key"]), (2, "v"))
        state = self.type_keys("v")
        self.assertEqual(state["page"], 1)
        self.check_state(state, "", "d")
        self.check_state(self.type_keys("v"), "", "dv")

    def test_late_model_hint_never_moves_a_visible_candidate(self):
        initial = self.type_keys("sijm")["candidates"]
        prediction = {"word": "实践", "promote": True}
        self.app.sim_predictor.get_current = Mock(return_value={"l4_by_code": {"sijm": prediction}})
        self.assertEqual(self.sb.snapshot()["candidates"], initial)
        self.check_state(self.type_keys(" "), "时间")
        self.sb.reset()
        self.assertEqual(self.type_keys("sijm")["candidates"][0]["text"], "实践")
        self.sb.reset()
        prediction["promote"] = False
        self.assertEqual(self.type_keys("sijm")["candidates"][0]["text"], "时间")

    def test_no_personal_learning_or_model_requests(self):
        self.assertFalse(self.store.get_settings()["local_ai_enabled"])
        self.assertFalse(self.store.get_settings()["cloud_ai_enabled"])
        self.assertTrue(self.type_keys("jntmwjsh ")["isolated"])
        self.sb.mouse_send()
        self.assertTrue(self.store.get_all_word_stats())
        self.assertTrue(self.store.get_recent_raw_events())
        self.assertEqual(self.store.count_pending_staging(), 1)
        self.assertEqual(self.app.storage.get_all_word_stats(), [])
        self.assertEqual(self.app.storage.get_recent_raw_events(), [])
        self.assertEqual(self.app.storage.count_pending_staging(), 0)
        self.assertEqual(self.app.tracker.snapshot()["text"], "")
        self.app.sim_predictor._query_ollama.assert_not_called()


if __name__ == "__main__":
    unittest.main()
