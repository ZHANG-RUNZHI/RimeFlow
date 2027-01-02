"""Offline regression tests for session continuity, local learning and cloud adjudication."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.cloud_ai import CloudHabitAnalyzer, build_analysis_payload
from core.context_tracker import SentenceTracker
from core.graph import PersonalGraph
from core.policy import PolicyCompiler
from core.storage import FlowStorage


class ContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.db = FlowStorage(root / "context.db")
        self.addCleanup(self.db.close)
        self.graph = PersonalGraph(self.db)
        self.invalidations = []
        self.t = SentenceTracker(self.db, self.graph, enable_os_watch=False)
        self.t.on_invalidated = lambda: self.invalidations.append(self.t.snapshot()["scope"])
        self.policy = PolicyCompiler(self.db, self.graph, self.t, root)
        self.analyzer = CloudHabitAnalyzer(self.db, self.graph, self.policy)
        self.t.switch_window(1, "A-private", "chat")

    def test_switch_resume_field_isolation_and_expiry(self):
        t = self.t
        first = t.snapshot()["scope"]
        self.assertEqual(t.append_word("今天")["scope"], first)
        t.switch_window(2, "A-private", "writing")
        t.append_word("注释")
        restored = t.switch_window(1, "A-private", "chat")
        self.assertEqual(restored["text"], "今天")
        self.assertNotEqual(restored["scope"], first)
        self.assertNotIn("private", str(restored))
        self.assertFalse(t.switch_window(1, "A-private", "chat", field_id=55)["text"])
        t.append_word("未确认")
        t.expire_inactive(time.time() + 90)
        self.assertEqual(t.snapshot()["parked_count"], 0)
        self.assertFalse(t.switch_window(2, "A-private", "writing")["text"])
        self.assertFalse(self.db.list_staging())

    def test_clause_and_backspace(self):
        self.t.append_word("今天")
        self.t.append_punct("，")
        self.t.append_punct("，")
        self.assertEqual(self.t.snapshot()["prompt_context"], "今天，")
        self.assertFalse(self.t.snapshot()["last_word"])
        before = len(self.invalidations)
        snapshot = self.t.on_backspace()
        self.assertEqual(snapshot["words"], ["今天"])
        self.assertEqual(snapshot["text"], "今天")
        self.assertGreater(len(self.invalidations), before)
        self.t.append_word("外面")
        self.assertEqual(self.t.on_backspace()["words"], ["今天", "外"])
        self.t.append_punct("？")
        self.assertEqual(self.t.snapshot()["prompt_context"], "今天外？")
        self.assertEqual(self.db.list_staging()[0]["window_title"], "")

    def test_position_loss_suspends_learning_until_boundary(self):
        t = self.t
        t.append_word("前文")
        t.append_punct("。")
        t.append_word("草稿")
        old = t.snapshot()["scope"]
        st = t.invalidate_position("paste")
        self.assertNotEqual(st["scope"], old)
        self.assertFalse(st["learnable"])
        self.assertFalse(st["prompt_context"])
        t.append_word("来路不明")
        t.append_punct("。")
        self.assertTrue(t.snapshot()["learnable"])
        t.append_word("好")
        t.append_punct("\n")
        self.assertEqual([s["text"] for s in self.db.list_staging()], ["前文。", "好"])
        t.reset_all()
        self.assertFalse(t.snapshot()["prompt_context"])

    def test_click_never_confirms_or_sends(self):
        self.db.update_settings({"mouse_click_flush": True})
        self.t.append_word("修改")
        with patch("core.context_tracker.get_foreground_window_info", return_value=(1, "A-private", "wechat.exe")), \
             patch("core.context_tracker.is_lbutton_down", side_effect=[True, False]), \
             patch.object(self.t._stop, "is_set", side_effect=[False, False, True]), \
             patch.object(self.t._stop, "wait"):
            self.t._watch_loop()
        self.assertFalse(self.t.snapshot()["learnable"])
        self.assertFalse(self.db.list_staging())

    def test_short_replies_and_unfinished_legacy_drafts(self):
        self.db.enqueue_staging("半句话没说完", ["半句话", "没说完"], "chat", "window_switch", 1)
        self.db.enqueue_staging("没有发出的草稿", ["没有", "发出", "的", "草稿"], "chat", "idle", 1)
        for word in ("嗯", "好", "谢谢", "哈哈", "OK", "啊啊啊"):
            self.t.append_word(word)
            self.t.append_punct("\n")
        self.analyzer.run_analysis()
        self.assertEqual({r["text"] for r in self.db.list_sentences()}, {"嗯", "好", "谢谢", "哈哈", "OK"})

    def test_graph_does_not_bridge_skipped_positions(self):
        self.graph.learn_sentence(["今天", "啊", "下雨", "出门", "带伞"], text="今天啊下雨，出门带伞。")
        edges = self.graph.snapshot_for_ui(graph_view="seq")["edges"]
        self.assertEqual([(e["src"], e["dst"]) for e in edges], [("出门", "带伞")])
        self.graph.penalize_edge("出门", "带伞", penalty=0.15)
        self.graph.reload()
        self.assertAlmostEqual(self.graph.snapshot_for_ui(graph_view="seq")["edges"][0]["weight"], 0.4)

    def configure_mock(self):
        self.db.update_settings({"cloud_ai_enabled": True, "cloud_ai_base_url": "https://example.invalid",
                                 "cloud_ai_api_key": "mock", "cloud_ai_model": "mock"})

    def test_cloud_cannot_rewrite_cross_windows_or_override_local_rules(self):
        self.configure_mock()
        self.db.enqueue_staging("今天", ["今天"], "chat", "enter", 1, "private")
        self.db.enqueue_staging("外面下雨", ["外面", "下雨"], "chat", "enter", 2)
        self.db.upsert_l4_rule("jntm", "pin", "今天", source="user_locked")
        self.graph.add_edge("无关", "历史", "topic")
        want = {"pending_staging": [{"id": 1, "text": "今天"}, {"id": 2, "text": "外面下雨"}]}
        self.assertEqual(build_analysis_payload(self.db, self.graph), want)
        def fake(url, key, model, payload):
            self.assertEqual(payload, want)
            return {
                "clean_sentences": [{"merged_ids": [1, 2], "words": ["今天", "外面", "下雨"]},
                                    {"id": 2, "words": ["下雨", "外面"]}],
                "graph_edges": [{"src": "今天", "dst": "外面", "edge_type": "seq"}],
                "promote_l4": [{"word": "金田", "code": "jntm"}],
                "demote_blacklist": [{"code": "jntm"}],
                "discard_ids": [1, [], None],
            }
        with patch.object(self.analyzer, "_call_cloud", fake):
            self.analyzer.run_analysis()
        self.assertEqual({r["text"] for r in self.db.list_sentences()}, {"今天", "外面下雨"})
        self.assertEqual(self.db.list_l4_rules()[0]["mode"], "pin")
        self.assertFalse(self.graph.activate(["今天"]))
        self.assertEqual(self.graph.activate(["外面"])[0]["word"], "下雨")

    def test_reset_during_analysis_cancels_stale_result(self):
        self.configure_mock()
        self.db.enqueue_staging("今天下雨", ["今天", "下雨"], "chat", "enter", 2)
        def fake(*args):
            self.db.reset_all_learning()
            return {"clean_sentences": [{"id": 1, "words": ["今天", "下雨"]}]}
        with patch.object(self.analyzer, "_call_cloud", fake):
            result = self.analyzer.run_analysis()
        self.assertTrue(result["details"]["cancelled"])
        self.assertFalse(self.db.list_sentences())
        self.assertFalse(self.graph.activate(["今天"]))


if __name__ == "__main__":
    unittest.main()
