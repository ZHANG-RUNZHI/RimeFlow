"""Local policy publication. All files, choices and IME sessions here are synthetic."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.app import FlowApp
from core.policy import MAX_DELTA_BYTES

try:
    from lupa.lua54 import LuaRuntime
except ImportError:
    LuaRuntime = None

ROOT = Path(__file__).resolve().parents[1]


class PolicySyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.app = FlowApp(self.folder, enable_os_watch=False, preview=True)
        self.addCleanup(self.app.stop)
        self.db = self.app.storage
        self.compiler = self.app.policy
        self.version = self.folder/"policy_version.txt"
        self.delta = self.folder/"policy_changes.dat"
        self.full = self.folder/"policy_cache.lua"

    def pin(self, word):
        self.db.upsert_l4_rule("zids", mode="pin", word=word)
        return self.compiler.export_lua()

    def reader(self):
        if LuaRuntime is None:
            self.skipTest("Optional Lua tests require lupa")
        lua = LuaRuntime()
        ipc = lua.execute((ROOT/"rime/lua/zrm_flow/ipc.lua").read_text(encoding="utf-8"))
        ipc.get_data_dir = lambda: str(self.folder)
        return ipc

    def test_no_change_keeps_revision_and_skips_disk_writes(self):
        previous = self.version.read_text()
        with patch.object(self.compiler, "_replace", side_effect=AssertionError("redundant write")):
            self.db.update_settings({"cloud_auto_interval_sentences": 0})
            self.assertEqual(str(self.compiler.export_lua()["version"]), previous)
        self.assertEqual(self.version.read_text(), previous)

    def test_marker_last_and_recovery_from_interrupted_publish(self):
        old = self.version.read_text()
        write = self.compiler._replace
        def busy(name, payload):
            if name == "policy_version.txt":
                raise PermissionError()
            write(name, payload)
        with patch.object(self.compiler, "_replace", side_effect=busy):
            with self.assertRaises(PermissionError):
                self.pin("自动")
        self.assertEqual(self.version.read_text(), old)
        self.db.delete_l4_rule("zids")
        new = self.compiler.export_lua()
        self.assertNotEqual(str(new["version"]), old)
        self.assertNotIn("自动", self.full.read_text(encoding="utf-8"))
        self.assertEqual(self.delta.read_bytes(), b"")

    def test_warm_reader_skips_exports_and_handles_delete_without_snapshot(self):
        ipc = self.reader()
        ipc.get_policy(0)
        self.pin("自动")
        self.db.update_settings({"enabled": False})
        self.db.record_normal_commit("zids", "自动", 0)
        self.compiler.export_lua()
        self.full.rename(self.folder/"hidden")
        live = ipc.get_policy(0)
        self.assertEqual(live.pin_words.zids, "自动")
        self.assertFalse(live.settings.enabled)
        self.assertEqual(live.word_stats.zids.commits, 1)
        self.db.delete_l4_rule("zids")
        self.compiler.export_lua()
        self.full.unlink()
        self.assertIsNone(ipc.get_policy(0).pin_words.zids)

    def test_missed_window_and_bad_frames_fall_back_to_whole_snapshot(self):
        ipc = self.reader()
        ipc.get_policy(0)
        for i in range(16):
            current = self.pin(("自动","自懂")[i % 2])
        self.assertLessEqual(self.delta.stat().st_size, MAX_DELTA_BYTES)
        self.assertEqual(ipc.get_policy(0).version, current["version"])
        current = self.pin("自动")
        self.delta.write_bytes(self.delta.read_bytes()[:-1])
        self.assertEqual(ipc.get_policy(0).pin_words.zids, "自动")
        self.assertEqual(self.reader().get_policy(0).version, current["version"])

    def test_torn_update_does_not_mix_versions(self):
        ipc = self.reader()
        old = ipc.get_policy(0).version
        self.pin("自动")
        self.pin("自懂")
        self.delta.write_bytes(self.delta.read_bytes()[:-5])
        self.version.write_text("42")
        retained = ipc.get_policy(0)
        self.assertEqual(retained.version, old)
        self.assertIsNone(retained.pin_words.zids)
        self.compiler.export_lua(rebuild=True)
        self.assertEqual(self.delta.read_bytes(), b"")
        self.assertEqual(ipc.get_policy(0).pin_words.zids, "自懂")

    def test_english_index_replaced_and_strings_escaped(self):
        ipc = self.reader()
        ipc.get_policy(0)
        self.db.record_normal_commit("flow", "Flow", 0)
        self.db.record_normal_commit("flow", "Flow", 0)
        self.pin('a"b\\c\nd')
        self.full.unlink()
        live = ipc.get_policy(0)
        self.assertEqual(live.english_habits.flow.word, "Flow")
        self.assertEqual(live.pin_words.zids, 'a"b\\c\nd')

    def test_manual_analysis_still_learns_choices(self):
        self.db.update_settings({"cloud_auto_interval_sentences": 0})
        with patch.object(self.app.cloud_ai, "run_analysis") as analyze:
            self.app._on_staged()
            self.app._run_bg_analysis()
            analyze.assert_not_called()
        self.app.tracker.switch_window(11, "test", "chat")
        scope = self.app.tracker.snapshot()["scope"]
        events = [dict(type="manual_commit", selected_index=0, code="zids", committed="自动",
                       choice_id="a", candidates=["自动"]),
                  dict(type="sentence_boundary", char="\n")]
        (self.folder/"events.jsonl").write_text("".join(
            json.dumps(dict(ev, scope=scope))+"\n" for ev in events), encoding="utf-8")
        self.app._read_events()
        self.assertEqual(self.compiler.export_lua()["word_stats"]["zids"]["word"], "自动")


if __name__ == "__main__":
    unittest.main()
