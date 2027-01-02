"""Deterministic prediction tests. No server, local model or user data required."""
import io
import json
import math
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from core.graph import PersonalGraph
from core.local_ai import LocalAIPredictor, benchmark_local_ai
from core.storage import FlowStorage


def response(*pairs: tuple[str, float]) -> io.BytesIO:
    items = [{"token": word, "logprob": math.log(p)} for word, p in pairs]
    return io.BytesIO(json.dumps({"logprobs": [{"top_logprobs": items}]}).encode())


class PredictionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = FlowStorage(self.root / "isolated.db")
        self.addCleanup(self.store.close)
        self.graph = PersonalGraph(self.store)
        self.predict = LocalAIPredictor(self.store, self.graph, self.root)
        self.addCleanup(self.predict.stop)
        network = patch("core.local_ai.urllib.request.urlopen", side_effect=AssertionError("Unexpected HTTP"))
        self.http = network.start()
        self.addCleanup(network.stop)
        self.store.update_settings({"local_ai_enabled": True, "local_predict_l2": True, "local_predict_l4": True})

    def live(self):
        return (self.root / "live_predictions.lua").read_text(encoding="utf-8")

    def test_benchmark_matches_real_generate_options(self):
        self.store.update_settings({"local_ai_num_ctx": 768, "local_ai_cpu_only": True, "local_ai_keep_alive": "9m"})
        self.http.side_effect = [response(("出门", .143)), response(("出门", .143))]
        settings = self.store.get_settings()
        bench = benchmark_local_ai(settings["local_ai_url"], settings["local_ai_model"], "9m", True, 768)
        self.assertTrue(bench["ok"])
        snap = self.predict.trigger("今天外面下雨了，我不想", ["不想"], sync=True)
        self.assertAlmostEqual(snap["l4_by_code"]["cumf"]["model_probability"], .143)
        bodies = [json.loads(c.args[0].data) for c in self.http.call_args_list]
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[1]["top_logprobs"], 20)
        self.assertEqual(bodies[1]["options"], {"num_ctx": 768, "num_predict": 1, "num_gpu": 0, "temperature": 0})

    def test_cold_timeout_and_filtered_results_do_not_disable_inference(self):
        self.http.side_effect = [
            TimeoutError(), response(("。", .99)), io.BytesIO(b'{"response":"okay"}'), response(("知识", .8)),
        ]
        for prefix in ("冷启动", "没有可用词", "缺少概率"):
            snap = self.predict.trigger(prefix, [prefix], sync=True)
            self.assertEqual(snap["items"], [])
            self.assertEqual(self.predict._offline_until, 0)
        self.assertGreater(self.http.call_args_list[0].kwargs["timeout"], 2.5)
        snap = self.predict.trigger("学习", ["学习"], sync=True)
        self.assertEqual(snap["items"][0]["word"], "知识")
        self.assertEqual(self.http.call_count, 4)

    def test_connection_failure_still_backs_off(self):
        self.http.side_effect = [ConnectionRefusedError(), response(("出门", .4))]
        self.predict.trigger("下雨", ["下雨"], sync=True)
        self.predict.trigger("外面", ["外面"], sync=True)
        self.assertEqual(self.http.call_count, 1)
        self.predict.reset_backoff()
        self.assertIn("cumf", self.predict.trigger("外面", ["外面"], sync=True)["l4_by_code"])

    def test_probabilities_and_competitors_survive_graph_fusion(self):
        self.graph.activate = Mock(return_value=[{"word": "权力", "confidence": .66}])
        self.http.side_effect = [response(("权力", .08), ("权利", .80), ("的", .06))]
        snap = self.predict.trigger("保护", ["保护"], sync=True)
        group = snap["l4_by_code"]["qrli"]
        self.assertEqual(group["word"], "权利")
        self.assertGreater(group["margin"], .02)
        self.assertTrue(group["promote"])
        self.assertEqual([r["word"] for r in group["candidates"]], ["权利", "权力"])
        self.assertAlmostEqual(group["candidates"][0]["model_probability"], .8)
        self.assertAlmostEqual(group["candidates"][1]["model_probability"], .08)
        self.assertFalse(group["auto_commit"])
        self.assertFalse(snap["l2_by_code"]["de"]["auto_commit"])
        self.assertTrue(all(not row["auto_commit"] for row in snap["items"]))
        self.assertIn("权力", self.live())
        self.assertIn("权利", self.live())

    def test_ties_and_weak_agreement_do_not_displace_a_clear_choice(self):
        self.http.side_effect = [response(("权力", .03), ("权利", .029)), response(("权力", .008))]
        group = self.predict.trigger("行使", ["行使"], sync=True)["l4_by_code"]["qrli"]
        self.assertFalse(group["promote"])
        self.graph.activate = Mock(return_value=[
            {"word": "权利", "confidence": .9149}, {"word": "权力", "confidence": .8978},
        ])
        group = self.predict.trigger("公民应当行使", ["公民", "应当", "行使"], sync=True)["l4_by_code"]["qrli"]
        self.assertEqual(group["word"], "权利")
        self.assertFalse(group["auto_commit"])

    def test_manual_preference_without_model_and_without_table_scan(self):
        self.store.update_settings({"local_ai_enabled": False})
        for context, choice in (("维护", "权利"), ("滥用", "权力")):
            for _ in range(3):
                self.store.record_normal_commit("qrli", choice, 1, context_before=context)
        self.store.record_normal_commit("cumf", "出门", 0, context_before="维护", was_push=True)
        self.store.get_all_word_stats = Mock(side_effect=AssertionError("full history queried"))
        self.store.word_stats_for_codes = Mock(wraps=self.store.word_stats_for_codes)
        for context, choice in (("维护", "权利"), ("滥用", "权力")):
            snap = self.predict.trigger(context, [context], sync=True)
            self.assertEqual(list(snap["l4_by_code"]), ["qrli"])
            self.assertEqual(snap["l4_by_code"]["qrli"]["word"], choice)
            self.assertTrue(snap["l4_by_code"]["qrli"]["promote"])
            self.store.word_stats_for_codes.assert_called_with(["qrli"])
        self.assertEqual(self.predict.trigger("其他", ["其他"], sync=True)["l4_by_code"], {})
        self.assertEqual(self.predict.trigger("维护，", ["维护"], sync=True)["l4_by_code"], {})
        self.http.assert_not_called()

    def test_long_word_hints_from_confirmations_graph_and_model(self):
        words = {"surufa": "输入法", "tshwsijx": "童话世界"}
        self.store.update_settings({"local_ai_enabled": False})
        for code, word in words.items():
            for _ in range(2):
                self.store.record_normal_commit(code, word, 1, context_before="选择")
            self.graph.learn_sentence(["推荐", word], text="推荐" + word)

        def verify(snap, source):
            by_code = {r["code"]: r for r in snap["items"]}
            for code, word in words.items():
                self.assertEqual(by_code[code]["level"], f"L{len(code)}")
                self.assertIn(source, by_code[code]["sources"])
                top = snap["l4_by_code"][code]
                self.assertEqual(top["word"], word)
                self.assertFalse(top["auto_commit"])
                self.assertIn(code, self.live())

        verify(self.predict.trigger("选择", ["选择"], sync=True), "个人搭配")
        verify(self.predict.trigger("推荐", ["推荐"], sync=True), "图谱")
        self.http.assert_not_called()
        self.store.update_settings({"local_ai_enabled": True})
        self.http.side_effect = [response(("输入法", .25), ("童话世界", .13), ("超过四个字", .2))]
        snap = self.predict.trigger("讨论", ["讨论"], sync=True)
        verify(snap, "本地AI")
        self.assertNotIn("超过四个字", [row["word"] for row in snap["items"]])

    def test_cache_is_scoped_and_clear_revokes_published_hints(self):
        self.http.side_effect = [response(("权利", .7)), response(("权力", .5)), response(("权利", .8))]
        for scope, expected in [("first", "权利"), ("first", "权利"), ("second", "权力")]:
            snap = self.predict.trigger("行使", ["行使"], sync=True, scope=scope)
            self.assertEqual(snap["l4_by_code"]["qrli"]["word"], expected)
        self.assertEqual(self.http.call_count, 2)
        self.predict.clear_predictions("second")
        self.assertNotIn("qrli", self.live())
        self.assertFalse(self.predict.get_current()["items"])
        snap = self.predict.trigger("行使", ["行使"], sync=True, scope="second")
        self.assertEqual(snap["l4_by_code"]["qrli"]["word"], "权利")
        self.assertEqual(self.http.call_count, 3)

    def test_late_result_cannot_replace_another_edit_in_same_scope(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def delayed(txt, scene, settings):
            entered.set()
            release.wait(4)
            return [("权力", .8)]

        self.predict._query_ollama = delayed
        self.graph.add_edge("维护", "权利", "seq", 1.5)
        # A second edit is published while the first model call is blocked.
        def first_edit():
            self.predict.trigger("滥用", ["滥用"], scope="desktop-1", sync=True)
            finished.set()

        worker = threading.Thread(target=first_edit)
        worker.start()
        self.addCleanup(worker.join, 4)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(3))
        snap = self.predict.trigger("维护", ["维护"], scope="desktop-1")
        self.assertEqual(snap["l4_by_code"]["qrli"]["word"], "权利")
        release.set()
        self.assertTrue(finished.wait(3))
        self.assertEqual(snap, self.predict.get_current())
        self.assertNotIn("权力", self.live())

    def test_async_clear_and_return_to_first_window_invalidates_inflight_work(self):
        entered, release, seen_b = threading.Event(), threading.Event(), threading.Event()
        def delayed(txt, scene, settings):
            if txt == "来源文本不可导出":
                entered.set()
                release.wait(4)
                return [("权力", .8)]
            seen_b.set()
            return []

        self.predict._query_ollama = delayed
        self.predict.start()
        self.addCleanup(release.set)
        self.predict.trigger("来源文本不可导出", ["不可导出"], scope="A")
        self.assertTrue(entered.wait(3))
        self.assertNotIn("不可导出", self.live())
        old = self.predict.get_current()["version"]
        self.predict.clear_predictions(scope="B")
        blank = self.predict.get_current()
        self.assertGreater(blank["version"], old)
        self.assertEqual(blank["scope"], "B")
        self.assertIn('["scope"] = "B"', self.live())
        self.assertEqual(int((self.root / "live_pred_ver.txt").read_text()), blank["version"])
        self.graph.add_edge("维护", "权利", "seq", 1.5)
        fresh = self.predict.trigger("维护", ["维护"], scope="A")
        release.set()
        self.assertTrue(seen_b.wait(3))
        self.assertEqual(self.predict.get_current(), fresh)
        self.assertNotIn("权力", self.live())
        self.assertEqual(self.predict.trigger("", [], scope="C")["items"], [])
        self.assertNotIn("权利", self.live())


if __name__ == "__main__":
    unittest.main(verbosity=2)
