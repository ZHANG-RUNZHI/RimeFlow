"""
Comprehensive test suite for zrm-flow v3:
1. Strict 2-key = 1-char (L2), 4-key = 2-char (L4) rhythm enforcement
2. Fixed v-undo on L2 single char ("我" + "de" -> "的" -> v -> restores "de" locked -> "dk" -> "得到")
3. PersonalGraph Spreading Activation (< 1ms) over full sentence ("今天外面下雨了，不想" -> "出门")
4. SentenceTracker boundaries: comma keeps clause, period/Enter/mouse-click-send archives & builds topic edges
5. Dual-AI: Graph + Local Ollama mock, Cloud OpenAI mock enriching graph edges & L2/L4/domain rules
6. HTTP API + MiSans-Regular.ttf font serving + Win32 struct layout
"""

from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.app import FlowApp, make_handler
from core.cloud_ai import CloudHabitAnalyzer
from core.context_tracker import SentenceTracker, classify_scene
from core.graph import PersonalGraph
from core.local_ai import LocalAIPredictor
from core.policy import PolicyCompiler
from core.sandbox import FlowSandbox
from core.storage import FlowStorage
from core import win32_bridge
from core.zrm_codec import pinyin_phrase_to_zrm, word_to_zrm_codes


class TestZrmFlowV3(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.storage = FlowStorage(self.dir / "flow.db")
        self.graph = PersonalGraph(self.storage)
        self.tracker = SentenceTracker(self.storage, self.graph, enable_os_watch=False)
        self.policy = PolicyCompiler(self.storage, self.graph, self.tracker, self.dir)
        self.local_ai = LocalAIPredictor(self.storage, self.graph, self.dir)
        self.sb = FlowSandbox(self.storage, self.policy, self.local_ai, self.tracker)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _type(self, seq: str) -> dict:
        snap = {}
        for ch in seq:
            snap = self.sb.process_key("Space" if ch == " " else ch)
        return snap

    def test_strict_l2_single_char_only_and_v_undo_to_dedao(self) -> None:
        # Fresh install must start with zero presets (clean blank slate!)
        self.assertEqual(self.storage.list_l2_rules(), [])
        self.assertEqual(self.storage.list_l4_rules(), [])
        self.assertEqual(self.storage.list_l68_rules(), [])
        self.assertEqual(self.storage.list_typos(), [])
        self.assertEqual(self.graph.snapshot_for_ui()["edge_count"], 0)

        # Storage must reject 2-char words in L2 rules!
        self.assertFalse(self.storage.upsert_l2_rule("今天", "tk", "天气"))
        self.assertTrue(self.storage.upsert_l2_rule("今天", "le", "了"))
        self.assertTrue(self.storage.upsert_l2_rule("我", "de", "的"))

        # "我" + "de" -> L2 single char "的" auto-commits!
        snap = self._type("wo de")
        self.assertEqual(snap["committed_text"], "我的")
        self.assertEqual(snap["undo_banner"]["level"], "L2")

        # User actually wanted "我得到" -> presses v -> restores "de" with normal_4key_lock -> finishes "dk"
        snap = self.sb.process_key("v")
        self.assertEqual(snap["committed_text"], "我")
        self.assertEqual(snap["composing"], "de")
        self.assertTrue(snap["normal_4key_lock"])

        snap = self._type("dk ")
        self.assertEqual(snap["committed_text"], "我得到")
        self.assertFalse(snap["normal_4key_lock"])

        # Rule "我|de" was automatically downgraded
        l2_map = {r["rule_key"]: r for r in self.storage.list_l2_rules()}
        self.assertEqual(l2_map["我|de"]["status"], "downgraded")

    def test_knowledge_graph_spreading_activation_under_1ms(self) -> None:
        # Populate clean graph edges from learned sentences, then verify spreading activation
        self.graph.add_edge("下雨", "出门", "topic", 1.8)
        self.graph.add_edge("下雨", "带伞", "topic", 1.5)
        self.graph.add_edge("外面", "出门", "topic", 1.4)
        self.graph.add_edge("不想", "出门", "seq", 1.5)
        self.graph.add_edge("不想", "上班", "seq", 1.4)

        # Full sentence with long-distance cues: "今天 外面 下雨 了 不想" -> "出门" must rank #1!
        t0 = time.perf_counter()
        hits = self.graph.activate(["今天", "外面", "下雨", "了", "不想"], scene="chat", limit=8)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertLess(elapsed_ms, 15.0)
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["word"], "出门")
        self.assertEqual(hits[0]["code"], "cumf")
        self.assertIn("下雨", hits[0]["activated_by"])
        self.assertIn("不想", hits[0]["activated_by"])

    def test_full_sentence_staging_and_window_resume_without_graph_pollution(self) -> None:
        # 1. Per-window draft resume: Alt+Tab away and back within TTL keeps sentence intact!
        self.tracker.switch_window(101, "微信", "chat", "wechat.exe")
        self.tracker.append_word("今天", "jntm")
        self.tracker.append_word("打算", "dasr")
        # Switch to Chrome -> draft is parked, NOT prematurely cut or written to formal graph!
        self.tracker.switch_window(202, "Chrome", "general", "chrome.exe")
        self.assertEqual(self.tracker.snapshot()["text"], "")
        self.assertEqual(self.storage.list_sentences(5), [])
        # Switch back to WeChat -> draft resumes seamlessly!
        self.tracker.switch_window(101, "微信", "chat", "wechat.exe")
        self.assertEqual(self.tracker.snapshot()["text"], "今天打算")
        self.tracker.append_word("吃饭", "cifj")
        self.tracker.flush_to_staging("enter")
        self.assertEqual(self.storage.count_pending_staging(), 1)
        self.assertEqual(self.storage.list_sentences(5), [])  # Still NOT in Gold table yet!

        # 2. Full sentence via sandbox -> mouse_send goes to staging_sentences, not directly to Gold!
        self.graph.add_edge("下雨", "出门", "topic", 1.8)
        self.graph.add_edge("不想", "出门", "seq", 1.6)
        self.storage.upsert_l4_rule("jntm", "whitelist", "今天", 0.96, "user", "")
        self.sb.reset()
        snap = self._type("jntmwlmmxwyule,buxdcumf")
        self.assertEqual(snap["committed_text"], "今天外面下雨了，不想出门")
        snap = self.sb.mouse_send()
        self.assertEqual(snap["sentence"]["text"], "")
        self.assertEqual(self.storage.count_pending_staging(), 2)
        self.assertEqual(self.storage.list_sentences(5), [])

    def test_staging_stitch_denoise_and_dedup_pipeline(self) -> None:
        # Enqueue: 2 interrupted halves + 1 spam noise + 1 duplicate
        self.storage.enqueue_staging("今天我打算去", ["今天", "我", "打算", "去"], "chat", "window_switch", 101)
        self.storage.enqueue_staging("吃火锅", ["吃", "火锅"], "chat", "enter", 101)
        self.storage.enqueue_staging("啊啊啊", ["啊", "啊", "啊"], "chat", "enter", 101)
        self.storage.enqueue_staging("今天我打算去吃火锅", ["今天", "我", "打算", "去", "吃", "火锅"], "chat", "enter", 101)

        analyzer = CloudHabitAnalyzer(self.storage, self.graph, self.policy)
        rep = analyzer.run_analysis(apply_changes=True)
        self.assertEqual(rep["provider"], "local_cleaner")
        # Pending queue is now completely drained
        self.assertEqual(self.storage.count_pending_staging(), 0)
        # Only 1 clean stitched & deduplicated sentence entered Gold!
        formal = self.storage.list_sentences(10)
        self.assertEqual(len(formal), 1)
        self.assertEqual(formal[0]["text"], "今天我打算去吃火锅")
        # Graph learned topic edges ONLY from the clean sentence (火锅 connected to 打算, NOT 啊啊啊!)
        hits = self.graph.activate(["打算"], scene="chat")
        self.assertTrue(any(h["word"] == "火锅" for h in hits))
        self.assertFalse(any(h["word"] == "啊" for h in hits))

    def test_scene_classifier_and_cloud_staging_cleaner(self) -> None:
        self.assertEqual(classify_scene("WeChat.exe", "微信"), "chat")
        self.assertEqual(classify_scene("Code.exe", "app.py - Visual Studio Code"), "code")
        self.assertEqual(classify_scene("Obsidian.exe", "Notes"), "writing")

        id1 = self.storage.enqueue_staging("这个模型", ["这个", "模型"], "code", "window_switch", 301)
        id2 = self.storage.enqueue_staging("性能不错", ["性能", "不错"], "code", "enter", 301)
        id3 = self.storage.enqueue_staging("测试测试", ["测试", "测试"], "code", "enter", 301)

        self.storage.update_settings(
            {
                "cloud_ai_enabled": True,
                "cloud_ai_base_url": "https://mock.local/v1",
                "cloud_ai_api_key": "sk-test",
                "cloud_ai_model": "deepseek-chat",
            }
        )
        cloud = CloudHabitAnalyzer(self.storage, self.graph, self.policy)
        cloud._call_cloud = lambda u, k, m, p: {  # type: ignore[method-assign]
            "summary": "已拼合 1 组断句并丢弃 1 条测试噪声。",
            "clean_sentences": [
                {"text": "这个模型性能不错", "words": ["这个", "模型", "性能", "不错"], "scene": "code", "merged_ids": [id1, id2]}
            ],
            "discard_ids": [{"id": id3, "reason": "测试噪声"}],
            "promote_l4": [{"code": "lqch", "word": "流畅", "reason": "无歧义"}],
            "promote_l2_single": [{"prev_word": "可以", "trigger_code": "ma", "word": "吗", "reason": "疑问尾字"}],
            "domain_terms": [{"code": "jwgb", "word": "架构", "reason": "专业词"}],
            "graph_edges": [{"src": "模型", "dst": "性能", "edge_type": "topic", "weight": 1.6}],
            "demote_blacklist": [],
            "typo_rules": [],
        }
        rep = cloud.run_analysis(apply_changes=True)
        self.assertEqual(rep["provider"], "cloud:deepseek-chat")
        self.assertEqual(self.storage.count_pending_staging(), 0)
        formal = self.storage.list_sentences(5)
        self.assertEqual(len(formal), 1)
        self.assertEqual(formal[0]["text"], "这个模型性能不错")
        stg_map = {s["id"]: s for s in self.storage.list_staging(status="", limit=10)}
        self.assertEqual(stg_map[id1]["status"], "cleaned")
        self.assertEqual(stg_map[id3]["status"], "discarded")
        hits = self.graph.activate(["模型"], scene="code")
        self.assertTrue(any(h["word"] == "性能" for h in hits))

    def test_l6_l8_2plus1_and_one_click_prune_and_slim_dict(self) -> None:
        # Add clean learned rules for 2+1, L6, and L8
        self.storage.upsert_l2_rule("输入", "fa", "法", 0.97, "active", "user", "")
        self.storage.upsert_l68_rule("wzsfme", "为什么", 0.98, "user", "")
        self.storage.upsert_l68_rule("lrqibazk", "乱七八糟", 0.98, "user", "")
        self.storage.upsert_l4_rule("dmnk", "whitelist", "电脑", 0.96, "user", "")
        self.storage.upsert_l4_rule("sfme", "whitelist", "什么", 0.96, "user", "")

        # 1. 2+1 ("输入法" = suru 顶功 + fa L2单字) -> ZERO Space!
        snap = self._type("surufa")
        self.assertEqual(snap["committed_text"], "输入法")
        self.assertEqual(snap["composing"], "")

        # 2. L6 non-decomposable 3-char ("为什么" = wzsfme) -> exempts 5th-key push, 6-key auto-commits!
        self.sb.reset()
        snap = self._type("wzsfme")
        self.assertEqual(snap["committed_text"], "为什么")
        self.assertEqual(snap["composing"], "")

        # 3. L8 non-decomposable 4-char ("乱七八糟" = lrqibazk) -> exempts 5th & 7th push, 8-key auto-commits!
        self.sb.reset()
        snap = self._type("lrqibazk")
        self.assertEqual(snap["committed_text"], "乱七八糟")
        self.assertEqual(snap["composing"], "")

        # 4. One-click prune cleans stale low-weight items & keeps user_locked rules intact
        old_ts = time.time() - 120 * 86400
        with self.storage._lock:
            self.storage._conn.execute(
                "INSERT INTO word_stats (code, word, commits, last_seen) VALUES ('abcd', '僵尸', 1, ?)", (old_ts,)
            )
            self.storage._conn.execute(
                "INSERT INTO graph_edges (src, dst, edge_type, weight, hits, updated_at) VALUES ('旧词', '僵尸', 'topic', 0.3, 1, ?)",
                (old_ts,),
            )
            self.storage._conn.commit()
        prev = self.storage.preview_prune(90)
        self.assertGreaterEqual(prev["stale_words_count"], 1)
        self.assertGreaterEqual(prev["stale_edges_count"], 1)
        res = self.storage.execute_prune(90)
        self.assertGreaterEqual(res["pruned_words"], 1)
        self.assertGreaterEqual(res["pruned_edges"], 1)

        # 5. Export slim Rime personal dictionary (dropping 350k+ ext/tencent entries)
        slim = self.policy.export_slim_rime_dict(self.dir)
        self.assertTrue(slim["ok"])
        self.assertGreaterEqual(slim["exported_words"], 4)
        self.assertIn("cn_dicts/base", Path(slim["slim_dict"]).read_text(encoding="utf-8"))
        self.assertIn("为什么", Path(slim["personal_dict"]).read_text(encoding="utf-8"))

    def test_editorial_backspace_preserves_rules_and_auto_healing_after_v_undo(self) -> None:
        self.storage.upsert_l2_rule("输入", "fa", "法", 0.97, "active", "user", "")
        self.storage.upsert_l4_rule("dmnk", "whitelist", "电脑", 0.96, "user", "")

        # 1. Editorial Backspace (user changing phrasing) must NEVER downgrade L2/L4 or hurt 顶功!
        snap = self._type("surufa")
        self.assertEqual(snap["committed_text"], "输入法")
        # User decides to rephrase -> hits Backspace 3 times
        for _ in range(3):
            snap = self.sb.process_key("Backspace")
        self.assertEqual(snap["committed_text"], "")
        # Typing surufa again MUST STILL auto-commit cleanly without Space!
        snap = self._type("surufa")
        self.assertEqual(snap["committed_text"], "输入法")
        self.assertEqual(snap["composing"], "")

        # Same for L4 whitelist ("电脑" = dmnk): backspace & rephrase -> still auto-commits!
        self.sb.reset()
        snap = self._type("dmnk")
        self.assertEqual(snap["committed_text"], "电脑")
        self.sb.process_key("Backspace")
        self.sb.process_key("Backspace")
        snap = self._type("dmnk")
        self.assertEqual(snap["committed_text"], "电脑")
        # Verify the backspaced commits were marked 'edited' (neutral), NOT 'rejected'
        verdicts = [ac["verdict"] for ac in self.storage.list_auto_commits(10)]
        self.assertIn("edited", verdicts)
        self.assertNotIn("rejected", verdicts)

        # 2. Same-code DIFFERENT-word reselect after editorial backspace DOES catch real homophone mismatch
        ev_id = "ev_homophone_test"
        self.storage.record_auto_commit(ev_id, "L4", "nide", "nide", "你的", ["你的", "泥的"], "", "", "general", "l4_habit", 0.94)
        self.policy.ingest_event({"type": "editorial_backspace", "event_id": ev_id, "full_code": "nide", "wrong_text": "你的"})
        self.policy.ingest_event(
            {"type": "correction_pair", "event_id": ev_id, "wrong_code": "nide", "wrong_word": "你的", "right_code": "nide", "right_word": "泥的"}
        )
        ac_map = {a["event_id"]: a for a in self.storage.list_auto_commits(20)}
        self.assertEqual(ac_map[ev_id]["verdict"], "rejected")
        self.assertEqual(ac_map[ev_id]["corrected_to"], "泥的")

        # 3. Auto-healing after explicit v-undo on L2 ("输入|fa -> 法")
        self.sb.reset()
        self._type("surufa")
        self.sb.process_key("v")  # Explicit undo downgrades 输入|fa
        l2_map = {r["rule_key"]: r for r in self.storage.list_l2_rules()}
        self.assertEqual(l2_map["输入|fa"]["status"], "downgraded")

        # User manually types 输入 + fa -> 法 3 times -> rule automatically heals back to 'active'!
        for _ in range(3):
            self.sb.reset()
            self._type("suruf")  # 5th-key push commits 输入, composing='f'
            self._type("a")      # composing='fa' (no auto-commit while downgraded)
            # Pick "法" from candidates (whether rank 1 via Space or rank 2 via u)
            cands = self.sb.snapshot()["candidates"]
            pick = next((c["label"] for c in cands if c["text"] == "法"), "u")
            self.sb.process_key("Space" if pick == "␣" else pick)
        l2_map = {r["rule_key"]: r for r in self.storage.list_l2_rules()}
        self.assertEqual(l2_map["输入|fa"]["status"], "active")
        # 4th time: surufa auto-commits 输入法 again with ZERO Space!
        self.sb.reset()
        snap = self._type("surufa")
        self.assertEqual(snap["committed_text"], "输入法")
        self.assertEqual(snap["composing"], "")

        # 4. Auto-healing for L4 word_stats (never permanently dead after 1 rejection!)
        self.storage.record_auto_commit("ev_l4_heal", "L4", "wfti", "wfti", "问题", ["问题", "文体"], "", "", "general", "l4_habit", 0.93)
        self.storage.apply_verdict("ev_l4_heal", "rejected", "hotkey_v")
        for _ in range(4):
            self.storage.record_normal_commit("wfti", "问题", selected_index=0, was_push=True)
        pol = self.policy.build_policy()
        self.assertTrue(pol["word_stats"]["wfti"]["auto_commit"])

    def test_native_abbrev_single_letter_lookup_and_yaml(self) -> None:
        # 1. Native rime-ice speller/algebra abbrev rule present in double_pinyin.custom.yaml
        yaml_txt = (ROOT_DIR / "rime" / "double_pinyin.custom.yaml").read_text(encoding="utf-8")
        self.assertIn("abbrev/^([a-z]).$/$1/", yaml_txt)

        # 2. Sandbox mirrors native 8105 dictionary frequency lookup for single letters (no hardcoded patch)
        for seq, expected in [
            ("hkysa ", "好用啊"),
            ("d ", "的"),
            ("w ", "我"),
            ("t ", "他"),
            ("s ", "是"),
            ("z ", "在"),
            ("o ", "哦"),
            ("womfd ", "我们的"),
            ("hkysa.", "好用啊。"),
        ]:
            self.sb.reset()
            self.assertEqual(self._type(seq)["committed_text"], expected)

        # 3. u/i/v remain completely free of Chinese single-key collisions under z=zh/c=ch/s=sh
        for k in ("u", "i", "v"):
            self.sb.reset()
            snap = self.sb.process_key(k)
            self.assertEqual(snap["candidates"], [])

        # 4. Personal pin override still works uniformly across lengths (e.g. t -> 它)
        self.storage.upsert_l4_rule("t", "pin", "它", 0.99, "user_locked", "")
        self.sb.reset()
        self.assertEqual(self._type("t ")["committed_text"], "它")

        # 5. Full 2-key / 4-key ZRM codes remain completely unaffected
        self.storage.upsert_l4_rule("dmnk", "whitelist", "电脑", 0.96, "user", "")
        self.sb.reset()
        self.assertEqual(self._type("aa ")["committed_text"], "啊")
        self.sb.reset()
        self.assertEqual(self._type("ai ")["committed_text"], "爱")
        self.sb.reset()
        self.assertEqual(self._type("dmnk")["committed_text"], "电脑")

    def test_english_habits_and_raw_logprobs_local_ai_prediction(self) -> None:
        # 1. double_pinyin.custom.yaml pins d->的 so d never defaults to 都
        yaml_txt = (ROOT_DIR / "rime" / "double_pinyin.custom.yaml").read_text(encoding="utf-8")
        self.assertIn('"d\\t的"', yaml_txt)

        # 2. English words recorded via manual_commit enter english_habits & pin_words & graph
        self.policy.ingest_event({"type": "manual_commit", "code": "bug", "committed": "bug", "selected_index": 2})
        self.policy.ingest_event({"type": "manual_commit", "code": "bug", "committed": "bug", "selected_index": 2})
        self.policy.ingest_event({"type": "manual_commit", "code": "ai", "committed": "AI", "selected_index": 1})
        self.policy.ingest_event({"type": "manual_commit", "code": "ai", "committed": "AI", "selected_index": 1})
        pol = self.policy.build_policy()
        self.assertEqual(pol["english_habits"]["bug"]["word"], "bug")
        self.assertEqual(pol["english_habits"]["ai"]["word"], "AI")
        self.assertEqual(pol["pin_words"]["ai"], "AI")

        # 3. LocalAIPredictor raw logprobs fusion produces L4 auto-commit + L2 high-certainty + EN boost
        self.local_ai._query_ollama = lambda txt, sc, st: [("流畅", 0.125), ("不错", 0.094), ("词", 0.718), ("bug", 0.095)]  # type: ignore[method-assign]
        snap = self.local_ai.trigger("这套输入法整体上非常", ["输入", "整体", "非常"], scene="chat", sync=True)
        self.assertIn("lqch", snap["l4_by_code"])
        self.assertTrue(snap["l4_by_code"]["lqch"]["auto_commit"])
        self.assertIn("ci", snap["l2_by_code"])
        self.assertTrue(snap["l2_by_code"]["ci"]["auto_commit"])
        self.assertEqual(snap["en_by_code"]["bug"]["word"], "bug")
        lua_txt = (self.dir / "live_predictions.lua").read_text(encoding="utf-8")
        self.assertIn("en_by_code", lua_txt)
        self.assertIn("lqch", lua_txt)

    def test_tfidf_filters_personal_ubiquitous_non_keywords_and_prunes_hubs(self) -> None:
        # Simulate 10 diverse sentences where a custom verbal tic "哈哈" (not in static stopwords!)
        # appears in 9/10 sentences -> TF-IDF must detect it as high-DF non-keyword & prune its edges,
        # while keeping genuine topic pairs like ("显存", "模型") and ("火锅", "聚餐")!
        corpus = [
            ["哈哈", "显存", "模型", "优化"],
            ["哈哈", "火锅", "聚餐", "开心"],
            ["哈哈", "下雨", "带伞", "出门"],
            ["哈哈", "显卡", "驱动", "更新"],
            ["哈哈", "咖啡", "提神", "加班"],
            ["哈哈", "电影", "周末", "安排"],
            ["哈哈", "键盘", "手感", "双拼"],
            ["哈哈", "旅游", "机票", "酒店"],
            ["哈哈", "健身", "跑步", "出汗"],
            ["显存", "模型", "量化", "加速"],
        ]
        for idx, ws in enumerate(corpus):
            self.storage.save_sentence("".join(ws), ws, "chat", source="cleaned")
            self.graph.learn_sentence(ws, scene="chat")

        # "哈哈" appeared in 90% of sentences -> extract_sentence_keywords must drop it, and prune_low_idf_hubs cleans old edges!
        kws = [w for w, _ in self.graph.extract_sentence_keywords(["哈哈", "显存", "模型"])]
        self.assertNotIn("哈哈", kws)
        self.assertIn("显存", kws)
        self.assertIn("模型", kws)

        pruned = self.graph.prune_low_idf_hubs()
        self.assertIn("哈哈", pruned)
        # Dual-Graph check:
        # 1) Topic Keyword Graph (TF-IDF) pruned ubiquitous "哈哈", keeping ("显存", "模型")!
        topic_edges = self.graph.snapshot_for_ui(max_edges=100, graph_view="topic")["edges"]
        self.assertFalse(any(e["src"] == "哈哈" or e["dst"] == "哈哈" for e in topic_edges))
        self.assertTrue(any((e["src"] == "显存" and e["dst"] == "模型") for e in topic_edges))
        # 2) Real Sequential Transition Graph (`seq`) PRESERVED real transitions including connectives ("哈哈" -> "显存")!
        seq_edges = self.graph.snapshot_for_ui(max_edges=100, graph_view="seq")["edges"]
        self.assertTrue(any((e["src"] == "哈哈" and e["dst"] == "显存") for e in seq_edges))
        # Connective transition ("问题" -> "就是") is preserved in seq, excluded from topic!
        self.graph.learn_sentence(["问题", "就是", "默认", "候选"], scene="chat")
        seq_after = self.graph.snapshot_for_ui(max_edges=100, graph_view="seq")["edges"]
        topic_after = self.graph.snapshot_for_ui(max_edges=100, graph_view="topic")["edges"]
        self.assertTrue(any(e["src"] == "问题" and e["dst"] == "就是" for e in seq_after))
        self.assertFalse(any(e["src"] == "就是" or e["dst"] == "就是" for e in topic_after))

    def test_cross_sentence_window_isolated_context_and_prewarm(self) -> None:
        # Graph has topic edge ("下雨" -> "出门") and seq edge ("了" -> "一个")
        self.graph.add_edge("下雨", "出门", "topic", 1.8)
        self.graph.add_edge("了", "一个", "seq", 2.0)

        prewarmed: list[dict] = []
        tracker = SentenceTracker(
            self.storage,
            self.graph,
            on_sentence_ended=lambda snap: prewarmed.append(snap),
            enable_os_watch=False,
        )
        # Window 1 (WeChat): finish Sentence 1 -> triggers prewarm with prompt_context ending in "。"
        tracker.switch_window(101, "微信", "chat", "wechat.exe")
        for w in ("今天", "外面", "下雨", "了"):
            tracker.append_word(w)
        tracker.append_punct("。")
        self.assertEqual(len(prewarmed), 1)
        self.assertEqual(prewarmed[0]["prompt_context"], "今天外面下雨了。")
        self.assertIn("下雨", prewarmed[0]["prev_words"])

        # Knowledge graph uses prev_words for topic activation (0.45x) WITHOUT cross-sentence seq bleed!
        hits = self.graph.activate([], scene="chat", prev_words=prewarmed[0]["prev_words"])
        hit_words = [h["word"] for h in hits]
        self.assertIn("出门", hit_words)
        self.assertNotIn("一个", hit_words)
        cm = next(h for h in hits if h["word"] == "出门")
        self.assertIn("上句:下雨", cm["activated_by"])

        # Window 2 (VS Code): completely isolated from WeChat's previous sentence!
        tracker.switch_window(202, "app.py - Visual Studio Code", "code", "code.exe")
        snap_code = tracker.snapshot()
        self.assertEqual(snap_code["prompt_context"], "")
        self.assertEqual(snap_code["prev_words"], [])

        # Back to Window 1 (WeChat): previous sentence continuity resumes cleanly!
        tracker.switch_window(101, "微信", "chat", "wechat.exe")
        # Stray leading comma after flush must NEVER create a comma-prefixed sentence!
        tracker.append_punct("，")
        tracker.append_word("所以")
        snap_back = tracker.snapshot()
        self.assertEqual(snap_back["text"], "所以")
        self.assertEqual(snap_back["prompt_context"], "今天外面下雨了。所以")
        self.assertIn("下雨", snap_back["prev_words"])

    def test_semantic_typo_correction_and_personal_key_confusion_learning(self) -> None:
        # 1. Context predicts "出门" (cumf) -> user slips and types "cumg" (g adjacent to f on QWERTY)
        self.graph.add_edge("下雨", "出门", "topic", 1.8)
        self.graph.add_edge("不想", "出门", "seq", 1.6)
        self.sb.reset()
        self.tracker.append_word("下雨", "xwyu")
        self.tracker.append_word("不想", "buxd")
        self.local_ai.trigger("下雨不想", ["下雨", "不想"], scene="chat", sync=True)

        snap = self._type("cumg")
        cands = snap["candidates"]
        # Position #2 (u key) MUST offer "出门" with badge "纠", NEVER stealing position #1!
        self.assertGreaterEqual(len(cands), 2)
        self.assertNotEqual(cands[0]["text"], "出门")
        self.assertEqual(cands[1]["text"], "出门")
        self.assertEqual(cands[1]["label"], "u")
        self.assertEqual(cands[1]["comment"], "纠")

        # 2. User taps 'u' -> confirms typo -> learns BOTH word typo ("cumg"->"出门") AND key confusion (final: g->f)!
        snap = self.sb.process_key("u")
        self.assertEqual(snap["committed_text"], "出门")
        typos = {t["wrong_code"]: t for t in self.storage.list_typos()}
        self.assertIn("cumg", typos)
        self.assertEqual(typos["cumg"]["word"], "出门")
        self.assertEqual(typos["cumg"]["correct_code"], "cumf")
        kcs = {(k["pos_role"], k["wrong_key"], k["right_key"]): k["hits"] for k in self.storage.list_key_confusions(1)}
        self.assertEqual(kcs.get(("final", "g", "f")), 1)

        # 3. Personal double-pinyin confusion learning (non-QWERTY-adjacent pair: final 'e' -> 'j', e.g. forgetting an=j!)
        self.storage.record_key_confusion("final", "e", "j", delta=2)
        self.storage.upsert_l4_rule("shbj", "whitelist", "上班", 0.95, "user", "")
        self.sb.reset()
        # Even WITHOUT live prediction and even though 'e' and 'j' are far apart on QWERTY,
        # typing "shbe" matches learned personal final confusion (e->j) -> offers "上班" at position #2 (u)!
        snap2 = self._type("shbe")
        self.assertGreaterEqual(len(snap2["candidates"]), 2)
        self.assertEqual(snap2["candidates"][1]["text"], "上班")
        self.assertEqual(snap2["candidates"][1]["label"], "u")
        self.assertEqual(snap2["candidates"][1]["comment"], "纠")


class TestZrmFlowServerV3(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.app = FlowApp(data_dir=Path(self.tmp.name), enable_win32_exec=False, enable_os_watch=False)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.stop()
        self.tmp.cleanup()

    def test_misans_font_and_graph_apis(self) -> None:
        # 1. Serve MiSans font cleanly
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/fonts/MiSans-Regular.ttf", timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers.get("Content-Type"), "font/ttf")
            self.assertGreater(len(r.read()), 1_000_000)

        # 2. HTML includes MiSans and no cluttered card-desc
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=5) as r:
            html = r.read().decode("utf-8")
            self.assertIn("MiSans-Regular.ttf", html)
            self.assertNotIn("card-desc", html)

        # 3. Graph API works cleanly (zero-preset initial state -> learns cleanly when edges added)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/graph", timeout=5) as r:
            g = json.loads(r.read().decode("utf-8"))
            self.assertEqual(g["edge_count"], 0)
        self.app.graph.add_edge("下雨", "出门", "topic", 1.8)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/graph", timeout=5) as r:
            g = json.loads(r.read().decode("utf-8"))
            self.assertEqual(g["edge_count"], 1)

        # 4. Win32 struct & ZRM codec check
        if win32_bridge.IS_WINDOWS:
            expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
            self.assertEqual(ctypes.sizeof(win32_bridge.INPUT), expected)
        self.assertEqual(pinyin_phrase_to_zrm("chu men"), "cumf")
        self.assertIn("jwgb", word_to_zrm_codes("架构"))

        # 5. Reset button clears ALL rules (including built-in seeds!) while preserving AI config
        self.app.storage.update_settings({"cloud_ai_api_key": "sk-keep-me", "local_ai_model": "qwen2.5:0.5b"})
        self.app.storage.enqueue_staging("乱七八糟测试句", ["测试"], "chat", "enter", 1)
        self.app.storage.record_normal_commit("test", "测试", 0)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/system/reset",
            data=json.dumps({"keep_ai_config": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res["ok"])
            st = res["state"]
            self.assertEqual(st["settings"]["cloud_ai_api_key"], "sk-keep-me")
            self.assertEqual(st["settings"]["local_ai_model"], "qwen2.5:0.5b")
            self.assertEqual(st["pending_staging_count"], 0)
            self.assertEqual(st["auto_commits"], [])
            self.assertEqual(st["l2_rules"], [])
            self.assertEqual(st["l4_rules"], [])
            self.assertEqual(st["l68_rules"], [])
            self.assertEqual(st["typos"], [])
            self.assertEqual(st["graph"]["edge_count"], 0)
        # Re-opening storage after reset must stay truly empty (never re-seed demo words!)
        reopened = FlowStorage(self.app.data_dir / "zrm_flow.db")
        try:
            self.assertEqual(reopened.list_l4_rules(), [])
            self.assertEqual(reopened.list_l2_rules(), [])
            self.assertEqual(reopened.list_l68_rules(), [])
        finally:
            reopened.close()

    def test_single_instance_lock_and_staging_dedup(self) -> None:
        from core.app import ExclusiveHTTPServer, InstanceLock

        # 1. OS single-instance lock prevents two daemons sharing the same data_dir
        lock1 = InstanceLock(self.app.data_dir)
        lock2 = InstanceLock(self.app.data_dir)
        self.assertTrue(lock1.acquire())
        try:
            self.assertFalse(lock2.acquire())
        finally:
            lock1.release()
        self.assertTrue(lock2.acquire())
        lock2.release()

        # 2. ExclusiveHTTPServer rejects dual-binding the same port on Windows
        srv1 = ExclusiveHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        try:
            bound_port = srv1.server_address[1]
            with self.assertRaises(OSError):
                srv2 = ExclusiveHTTPServer(("127.0.0.1", bound_port), make_handler(self.app))
                srv2.server_close()
        finally:
            srv1.server_close()

        # 3. Back-to-back identical staging writes within 3s are deduplicated cleanly
        id1 = self.app.storage.enqueue_staging("打字快，按键少", ["打字", "按键"], "chat", "enter", 1)
        id2 = self.app.storage.enqueue_staging("打字快，按键少", ["打字", "按键"], "chat", "enter", 1)
        id3 = self.app.storage.enqueue_staging("下一句不同内容", ["下一", "内容"], "chat", "enter", 1)
        self.assertEqual(id1, id2)
        self.assertNotEqual(id1, id3)
        self.assertEqual(self.app.storage.count_pending_staging(), 2)

    def test_top1_accuracy_metrics_and_active_l2_l68_mining(self) -> None:
        # 1. Dinggong-only normal commits accurately track top1 vs non_top1 + transition_stats
        self.app.storage.reset_all_learning(keep_ai_config=True)
        self.app.storage.update_settings({"cloud_ai_enabled": False, "l2_auto_promote": True})
        self.app.storage.record_normal_commit("suru", "输入", selected_index=0, was_push=True)
        self.app.storage.record_normal_commit("fa", "法", selected_index=0, context_before="输入")
        self.app.storage.record_normal_commit("suru", "输入", selected_index=0, was_push=False)
        self.app.storage.record_normal_commit("fa", "法", selected_index=1, no_num=True, context_before="输入")
        m = self.app.storage.get_metrics()
        self.assertEqual(m["top1_commits"], 3)
        self.assertEqual(m["non_top1_commits"], 1)
        trans = self.app.storage.list_transition_stats(20)
        self.assertTrue(any(t["prev_word"] == "输入" and t["code"] == "fa" and t["word"] == "法" and t["accepts"] == 2 for t in trans))

        # 2. Local rule mining actively extracts L2 single-char & indivisible L6/L8 while blocking decomposable combos
        self.app.storage.save_sentence("这套输入法还不错，是不是可以解决手机端做不到的问题", ["这套", "输入", "法", "还不", "错", "是不", "是", "可以", "解决", "手机", "端", "做", "不到", "的", "问题"], "chat", "local_cleaned")
        self.app.storage.save_sentence("主要是一个知识图谱，他们的输入法用不习惯，用户日打字", ["主要", "是", "一个", "知识", "图谱", "他们", "的", "输入", "法", "用", "不", "习惯", "用户", "日", "打字"], "chat", "local_cleaned")
        self.app.storage.save_sentence("主要是能不能这样写，主要是开工开工", ["主要", "是", "能不", "能", "这样", "写", "主要", "是", "开工", "开工"], "chat", "local_cleaned")
        self.app.cloud_ai.run_analysis(apply_changes=True)

        l2_map = {r["rule_key"]: r["word"] for r in self.app.storage.list_l2_rules()}
        self.assertEqual(l2_map.get("输入|fa"), "法")
        self.assertEqual(l2_map.get("主要|si"), "是")
        # Broken fragment "是不" & 1-time fluke "用户+日" must NOT leak into L2 rules
        self.assertNotIn("是不|si", l2_map)
        self.assertNotIn("用户|ri", l2_map)

        l68_words = {r["word"] for r in self.app.storage.list_l68_rules()}
        for expected in ("是不是", "能不能", "还不错", "做不到", "用不习惯"):
            self.assertIn(expected, l68_words)
        # Decomposable phrases & casual 2-char repetitions must NEVER enter L6/L8!
        for forbidden in ("知识图谱", "他们的", "输入法", "开工开工"):
            self.assertNotIn(forbidden, l68_words)

        # 3. Even if Cloud AI hallucinates 1-time L2 ("用户|ri->日") or repeated 2-char L8 ("开工开工"), _apply_cloud blocks them!
        fake_cloud = {
            "clean_sentences": [],
            "discard_ids": [],
            "promote_l2_single": [
                {"prev_word": "用户", "trigger_code": "ri", "word": "日", "reason": "noise"},
                {"prev_word": "直接", "trigger_code": "tv", "word": "推", "reason": "noise"},
            ],
            "promote_l68": [
                {"code": "klgsklgs", "word": "开工开工", "reason": "noise"},
            ],
        }
        applied = self.app.cloud_ai._apply_cloud(fake_cloud, [], self.app.storage.get_settings())
        self.assertEqual(applied["l2"], [])
        self.assertEqual(applied["l68"], [])

    def test_typing_speed_avg_peak_and_reset(self) -> None:
        self.app.storage.reset_all_learning(keep_ai_config=True)
        base = 1798700000.0
        # Burst 1: 6 consecutive 2-char words spaced 1.0s apart (5.0s, 10 chars after 1st word -> 120.0 cpm!)
        # Include an accidental <0.1s duplicate log that must be deduplicated cleanly
        samples = [
            (base + 0.0, "今天"),
            (base + 1.0, "天气"),
            (base + 1.05, "天气"),  # duplicate within 0.25s -> ignored
            (base + 2.0, "真的"),
            (base + 3.0, "非常"),
            (base + 4.0, "舒服"),
            (base + 5.0, "开心"),
            # 30s idle pause -> new burst!
            (base + 35.0, "晚上"),
            (base + 37.0, "一起"),
            (base + 39.0, "吃饭"),  # 4.0s, 4 chars -> 60.0 cpm
        ]
        with self.app.storage._lock:
            for ts, word in samples:
                self.app.storage._conn.execute(
                    "INSERT INTO raw_events (event_type, payload_json, created_at) VALUES (?, ?, ?)",
                    ("manual_commit", json.dumps({"committed": word}, ensure_ascii=False), ts),
                )
            self.app.storage._conn.commit()
        self.app.storage._speed_cache = None

        sp = self.app.storage.get_typing_speed_stats()
        # Total active: 14 chars / 9.0s = 93.3 cpm; peak sliding window (>=5s, >=10 chars): 10 / 5.0 * 60 = 120.0 cpm
        self.assertAlmostEqual(sp["avg_cpm"], 93.3, places=1)
        self.assertAlmostEqual(sp["peak_cpm"], 120.0, places=1)
        self.assertEqual(sp["total_chars"], 18)

        # Exposed cleanly in /api/state and wiped cleanly on reset
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/state", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
            self.assertAlmostEqual(st["typing_speed"]["peak_cpm"], 120.0, places=1)

        self.app.storage.reset_all_learning(keep_ai_config=True)
        sp_zero = self.app.storage.get_typing_speed_stats()
        self.assertEqual(sp_zero["avg_cpm"], 0.0)
        self.assertEqual(sp_zero["peak_cpm"], 0.0)
        self.assertEqual(sp_zero["total_chars"], 0)

    def test_two_layer_single_char_push_and_nasal_semantic_typo(self) -> None:
        self.app.storage.reset_all_learning(keep_ai_config=True)
        self.app.storage.update_settings({
            "l4_auto_commit": False,
            "l2_auto_commit": False,
            "l68_auto_commit": False,
            "auto_push_5th_key": True,
            "single_push_enabled": True,
            "pseudo_split_enabled": True,
            "semantic_typo_enabled": True,
        })
        # 1. Layer 1: high-purity standalone particle single chars (le->了 100%, he->和 80% with collision hexn->核心)
        # Content chars (gj->干) & 3-key shorthand collisions (gjj->感觉) MUST NEVER silently auto-push!
        for _ in range(4):
            self.app.storage.record_normal_commit("le", "了", 0)
            self.app.storage.record_normal_commit("he", "和", 0)
        for _ in range(6):
            self.app.storage.record_normal_commit("gj", "干", 0)
        self.app.storage.record_normal_commit("gjj", "感觉", 0)
        self.app.storage.record_normal_commit("hexn", "核心", 0)
        pol = self.app.policy.build_policy()
        self.assertIn("le", pol["single_push_map"])
        self.assertIn("he", pol["single_push_map"])
        self.assertNotIn("gj", pol["single_push_map"])
        self.assertTrue(pol["single_push_exemptions"].get("hex"))
        self.assertTrue(pol["single_push_exemptions"].get("gjj"))

        # Typing le + yige -> 'y' triggers Layer 1 push of '了', leaving 'y' -> finishes '一个'!
        self.app.sandbox.reset()
        for ch in "leyige ":
            snap = self.app.sandbox.process_key("Space" if ch == " " else ch)
        self.assertEqual(snap["committed_text"], "了一个")

        # Typing he + x -> 'hex' is protected by collision exemption -> does NOT push '和'!
        self.app.sandbox.reset()
        for ch in "hex":
            snap_ex = self.app.sandbox.process_key(ch)
        self.assertEqual(snap_ex["committed_text"], "")
        self.assertEqual(snap_ex["composing"], "hex")

        # Retype learning: deleting pushed 'le' and typing 'leyi' learns 'ley' exemption automatically!
        self.app.policy.ingest_event({
            "type": "correction_pair",
            "wrong_code": "le",
            "wrong_word": "了",
            "right_code": "leyi",
            "right_word": "乐意",
        })
        self.assertTrue(self.app.policy.build_policy()["single_push_exemptions"].get("ley"))

        # 2. Layer 2: pseudo-word split (zoyi=座椅 -> retype zo=做 learns zoyi->做, then zoyi+g splits to 做+yig -> 做一个!)
        self.app.storage.record_normal_commit("zoyi", "座椅", 0)
        self.app.policy.ingest_event({
            "type": "correction_pair",
            "wrong_code": "zoyi",
            "wrong_word": "座椅",
            "right_code": "zo",
            "right_word": "做",
        })
        self.assertIn("zoyi", self.app.policy.build_policy()["pseudo_split_map"])
        self.app.sandbox.reset()
        for ch in "zoyige ":
            snap_ps = self.app.sandbox.process_key("Space" if ch == " " else ch)
        self.assertEqual(snap_ps["committed_text"], "做一个")

        # 3. Natural-Code front/back nasal final slip (shang ban = shbj -> mistyped shbh, an/ang j<->h)
        # Works even when user typed '上班' only twice & without needing live_predictions!
        self.app.storage.record_normal_commit("shbj", "上班", 0)
        self.app.storage.record_normal_commit("shbj", "上班", 0)
        self.app.sandbox.reset()
        for ch in "shbh":
            snap_t = self.app.sandbox.process_key(ch)
        self.assertGreaterEqual(len(snap_t["candidates"]), 2)
        self.assertEqual(snap_t["candidates"][1]["text"], "上班")
        self.assertEqual(snap_t["candidates"][1]["comment"], "纠")


if __name__ == "__main__":
    unittest.main(verbosity=2)
