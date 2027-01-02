"""Through the same JSONL reader and policy APIs that serve the IME."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.app import FlowApp
from core.cloud_ai import build_analysis_payload
from core.keymap import is_slip, keyboard_tables
from core.storage import DISABLED_COMMIT_FLAGS, FlowStorage


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.app = FlowApp(self.path, enable_os_watch=False, preview=True)
        self.addCleanup(self.app.stop)
        self.db = self.app.storage
        self.db.update_settings({"local_ai_enabled": False})
        self.t = self.app.tracker
        self.t.switch_window(11, "test", "chat")
        self.scope = self.t.snapshot()["scope"]

    def line(self, kind, **data):
        data.setdefault("scope", self.scope)
        return (json.dumps(dict(type=kind, **data), ensure_ascii=False) + "\n").encode()

    def send(self, *events):
        with (self.path / "events.jsonl").open("ab") as f:
            f.write(b"".join(events))
        self.app._read_events()

    def test_partial_write_and_late_events(self):
        ev = self.line("manual_commit", code="jntm", committed="今天", selected_index=0)
        cut = ev.index("天".encode()) + 1
        self.send(ev[:cut])
        self.assertFalse(self.db.get_recent_raw_events())
        self.send(ev[cut:])
        self.assertEqual(self.t.snapshot()["text"], "今天")
        self.assertTrue(self.app._policy_dirty.is_set())
        self.t.switch_window(12, "test-2", "chat")
        self.send(ev, self.line("sentence_boundary", char="\n"))
        self.assertEqual(len(self.db.get_recent_raw_events()), 1)
        self.assertEqual(self.db.count_pending_staging(), 0)
        self.assertEqual(self.t.snapshot()["text"], "")
        self.assertNotEqual(self.scope, (self.path/"scope.txt").read_text())

    def test_snapshot_rank_and_independent_repeats(self):
        self.send(self.line("auto_push", code="jntm", committed="今天", selected_index=0),
                  self.line("manual_commit", code="sijm", committed="世间", selected_index=3,
                            context_window="今天世间", candidates=["时间","事件","实践","世间"]),
                  self.line("manual_commit", code="ni", committed="你"))
        payload = self.db.get_recent_raw_events()[1]["payload"]
        self.assertEqual((payload["context_window"], payload["selected_index"]), ("今天", 3))
        metrics = self.db.get_metrics()
        self.assertEqual((metrics["top1_commits"], metrics["non_top1_commits"]), (0, 1))
        self.assertEqual([r["word"] for r in self.db.get_all_word_stats()], ["世间"])
        self.send(self.line("sentence_boundary", char="\n"))
        for _ in range(2):
            self.send(self.line("manual_commit", code="hk", committed="好", selected_index=0),
                      self.line("sentence_boundary", char="\n"))
        self.assertEqual(self.db.count_pending_staging(), 3)
        self.assertFalse(self.db.transitions_for_context("好"))

    def test_backspace_batch_and_repair(self):
        self.send(self.line("manual_commit", code="jtnm", committed="觉年", selected_index=0),
                  self.line("raw_backspace"), self.line("raw_backspace"),
                  self.line("correction_pair", wrong_code="jtnm", right_code="jntm",
                            wrong_word="觉年", right_word="今天"),
                  self.line("manual_commit", code="jntm", committed="今天", selected_index=1))
        self.assertEqual(self.t.snapshot()["text"], "今天")
        self.assertEqual(self.db.list_typos()[0]["word"], "今天")
        self.assertFalse(self.db.list_key_confusions())
        self.send(self.line("semantic_typo_pick", wrong_code="tshswijx", correct_code="tshwsijx",
                            committed="童话世界", selected_index=2))
        row = self.db.get_recent_raw_events()[0]["payload"]
        self.assertEqual((row["raw_code"], row["selected_index"]), ("tshswijx", 2))
        self.assertEqual(len(self.db.list_typos()), 2)

    def test_multiple_repairs_and_no_unrelated_pair(self):
        self.db.upsert_typo("yict", "yicr", "遗传")
        self.db.upsert_typo("yict", "yicr", "遗传")
        self.db.upsert_typo("yict", "yicr", "一串")
        choices = self.app.policy.build_policy()["typo_map"]["yict"]["candidates"]
        self.assertEqual([(c["word"], c["occurrences"]) for c in choices], [("遗传",2),("一串",1)])
        self.db.delete_typo("yict", "yicr", "遗传")
        self.assertEqual(self.db.list_typos()[0]["word"], "一串")
        self.assertFalse(is_slip("yict", "yian"))
        self.assertFalse(is_slip("ajqr", "anqr"))
        self.assertFalse(is_slip("qvnm", "qunm"))
        self.assertTrue(is_slip("tshswijx", "tshwsijx"))
        tables = keyboard_tables()
        for a,b in (("jn","jy"),("dp","ds"),("en","eg"),("an","ah")):
            self.assertTrue(tables["nasal"][a][b])
        self.assertNotIn("jy",tables["nasal"].get("jb",{}))

    def test_explicit_history_can_separate_a_shared_previous_word(self):
        for prefix, word in [("政府", "权力"), ("公民", "权利")]:
            for _ in range(2):
                self.t.reset_all()
                for part in (prefix, "依法", "行使"):
                    self.t.append_word(part)
                self.app.policy.ingest_event(dict(type="manual_commit", code="qrli",
                                                  selected_index=1, committed=word), defer_export=True)
        predict = self.app.local_ai.trigger
        for prefix, word in [("政府", "权力"), ("公民", "权利")]:
            hint = predict(prefix+"依法行使", [prefix, "依法","行使"], sync=True)
            self.assertEqual(hint["l4_by_code"]["qrli"]["word"], word)
        tie = predict("依法行使", ["依法","行使"], sync=True)
        self.assertFalse(tie["l4_by_code"]["qrli"]["promote"])
        paused = predict("公民依法行使，", ["公民","依法","行使"], sync=True)
        self.assertFalse(paused["l4_by_code"])

    def test_disabled_legacy_flags_and_protected_rules(self):
        settings = self.db.update_settings(dict.fromkeys(DISABLED_COMMIT_FLAGS,True))
        self.assertFalse(any(settings[k] for k in DISABLED_COMMIT_FLAGS))
        self.db.upsert_l4_rule("jntm","pin","今天",source="user_locked")
        self.db.upsert_l4_rule("jntm","domain","金田",source="auto")
        self.db.upsert_l4_rule("sijm","blacklist",source="user")
        self.db.upsert_l4_rule("sijm","whitelist","时间",source="cloud")
        pol = self.app.policy.build_policy()
        self.assertEqual(pol["pin_words"]["jntm"],"今天")
        self.assertTrue(pol["blacklist"]["sijm"])
        self.db.upsert_graph_edge("天","地","seq",2.0)
        self.db.upsert_graph_edge("天","地","seq",-0.8)
        self.assertAlmostEqual(self.db.load_all_graph()[1][0]["weight"],1.2)

    def test_sensitive_window_and_cloud_exclusion(self):
        self.t.switch_window(999, "输入密码", "general")
        self.assertFalse((self.path/"scope.txt").read_text())
        self.send(self.line("manual_commit", committed="样例", code="yhli", selected_index=0,
                            scope=self.t.snapshot()["scope"]))
        self.assertFalse(self.db.get_all_word_stats())
        self.assertFalse(self.db.get_recent_raw_events())
        self.db.enqueue_staging("验证码示例",["验证码","示例"],"chat","enter")
        self.assertFalse(build_analysis_payload(self.db,self.app.graph)["pending_staging"])

    def test_upgrade_typo_table(self):
        path = self.path / "old.db"
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE typo_rules(wrong_code TEXT PRIMARY KEY,correct_code TEXT,word TEXT,
                      occurrences INTEGER,confidence REAL,auto_commit INTEGER,enabled INTEGER,
                      source TEXT,updated_at REAL)""")
        db.execute("INSERT INTO typo_rules VALUES ('yict','yicr','一串',7,.9,1,1,'user',1)")
        db.commit()
        db.close()
        store = FlowStorage(path)
        try:
            store.upsert_typo("yict","yicr","遗传")
            rows = store.list_typos()
            self.assertEqual([r["occurrences"] for r in rows], [7,1])
            self.assertFalse(any(r["auto_commit"] for r in rows))
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
