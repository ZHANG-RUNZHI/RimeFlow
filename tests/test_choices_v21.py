"""Synthetic decision timelines. No user database or network."""
import ctypes
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.app import FlowApp
from core import context_tracker
from core.feedback import comparisons


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app=FlowApp(Path(folder.name),enable_os_watch=False)
        self.addCleanup(self.app.stop)
        self.db=self.app.storage
        self.db.update_settings({"local_ai_enabled":False})
        self.t=self.app.tracker
        self.t.switch_window(1,"chat","chat",field_id=11)
        self.i=0

    def event(self,kind,**fields):
        return self.app.policy.ingest_event({"type":kind,**fields},defer_export=True)

    def pick(self,idx=0,**updates):
        self.i+=1
        fields=dict(code="qrli",committed="权利" if idx==0 else "权力",
                    input_before="qrli",candidates=["权利","权力","全力"],selected_index=idx,
                    choice_id=str(self.i),selected_key="space" if idx==0 else "u",
                    presentation={"raw":"qrli","native":["权利","权力","全力"]})
        fields.update(updates)
        self.event("manual_commit",**fields)

    def end(self):
        self.event("sentence_boundary",char="\n")

    def test_user_reselection_replaces_an_old_sample(self):
        self.t.append_word("行使")
        self.pick()
        self.assertFalse(self.db.get_all_word_stats())
        self.event("raw_backspace",count=2)
        self.pick(1)
        self.end()
        old,new=self.db.choices()
        self.assertEqual((old["outcome"],old["replacement"],old["replacement_id"]),
                         ("replaced","权力",new["id"]))
        self.assertEqual([x["word"] for x in self.db.get_all_word_stats()],["权力"])
        self.assertEqual(new["before"],"行使")
        self.assertTrue(new["eligible"])
        self.assertFalse(old["eligible"])
        self.assertEqual(len(list(comparisons(self.db.choices()))),1)
        self.assertEqual(self.db.get_metrics()["non_top1_commits"],1)

    def test_pair_preference_transfers_without_inventing_a_suffix_commit(self):
        menu=["已经大的", "已经打得", "已经打的"]
        for i in range(2):
            self.pick(2, code="yijydade", input_before="yijydade", committed=menu[2],
                      candidates=menu, selected_key="i",
                      presentation={"raw":"yijydade","native":menu[:1],"pairs":menu})
            self.end()
            expected = {"dade":"打的"} if i else {}
            self.assertEqual(self.app.policy.build_policy()["pair_preferences"], expected)
        self.assertEqual([(r["code"], r["commits"]) for r in self.db.get_all_word_stats()], [("yijydade",2)])
        self.assertEqual([r["candidates"] for r in comparisons(self.db.choices())], [menu,menu])

    def test_changed_middle_keeps_neither_original_nor_fake_repair(self):
        self.pick()
        self.event("raw_backspace")
        self.pick(1)
        self.end()
        self.assertEqual(self.db.choices()[0]["outcome"],"edited")
        self.assertFalse(self.db.list_typos())

    def test_page_bounds_and_partial_candidates(self):
        menu=["权利","权力","全力","权立","全梨","权"]
        self.pick(3,committed="权立",candidates=menu,presentation={"raw":"qrli","native":menu[:-1]})
        self.end()
        row=self.db.choices()[0]
        self.assertEqual((row["page"],row["visible"]),(1,menu[3:]))
        self.assertEqual(list(comparisons([row]))[0]["candidates"],["权立","全梨"])

    def test_wrong_rank_push_and_repair_do_not_train_homophones(self):
        self.pick(1,candidates=["权力","权利"])
        self.event("auto_push",code="jntm",committed="今天",selected_index=0,
                   candidates=["今天","金田"],choice_id="push")
        self.event("semantic_typo_pick",code="dtxn",committed="短信",selected_index=0,
                   candidates=["短信"],correct_code="drxn",choice_id="correction")
        self.end()
        self.assertFalse(list(comparisons(self.db.choices())))
        self.assertEqual(self.db.list_typos()[0]["word"],"短信")
        self.assertEqual(self.db.get_metrics()["spaces_saved_push"],1)
        self.assertEqual([row["word"] for row in self.db.get_all_word_stats()],["短信"])

    def test_rewriting_with_unrelated_code_is_not_a_typo(self):
        self.pick()
        self.event("raw_backspace",count=2)
        self.pick(code="jntm", input_before="jntm", candidates=["今天"], committed="今天")
        self.end()
        old,new = self.db.choices()
        self.assertEqual(old["outcome"],"edited")
        self.assertNotIn("retyped",new)
        self.assertFalse(self.db.list_typos())

    def test_read_only_no_text_report(self):
        from scripts.choice_report import read_report
        self.pick(presentation={"raw":"qrli","first":"权利","native":["权力","权利","全力"],
                                "reason":"whole_word"})
        self.pick(1,presentation={"raw":"qrli","first":"权利","native":["权力","权利","全力"],
                                 "reason":"whole_word"})
        self.end()
        stats=read_report(self.app.data_dir/"zrm_flow.db")
        self.assertEqual([stats[k] for k in ("usable","comparable","to_selected",
                         "away_from_selected","codes_with_multiple_selections")],[2,2,1,1,1])
        self.assertNotIn("权",str(stats))
        self.assertNotIn("qrli",str(stats))

    def test_temporary_preview_defers_learning_through_reselection(self):
        sb = self.app.sandbox
        for k in [*"qrli ","Backspace","Backspace",*"qrliu"]:
            sb.process_key(k)
        self.assertFalse(sb.storage.choices())
        self.assertFalse(sb.storage.get_all_word_stats())
        sb.mouse_send()
        self.assertEqual([c["outcome"] for c in sb.storage.choices()],["replaced","kept"])
        self.assertFalse(self.db.choices())

    def test_draft_switch_resume_and_unknown_position(self):
        self.pick()
        self.t.switch_window(1,"chat","chat",field_id=22)
        self.assertFalse(self.t.choices)
        self.pick(1)
        self.event("position_unknown")
        self.end()
        self.assertFalse(self.db.choices())
        self.t.switch_window(1,"chat","chat",field_id=11)
        self.end()
        self.assertEqual([c["word"] for c in self.db.choices()],["权利"])
        self.db.reset_all_learning()
        self.assertFalse(self.db.choices())

    def test_transient_windows_reader_fails_closed_then_recovers(self):
        from unittest.mock import patch
        path=self.app.data_dir/"scope.txt"
        with patch("core.app.os.replace",side_effect=PermissionError):
            self.t.switch_window(1,"chat","chat",field_id=20)
        self.assertTrue(self.app._scope_dirty.is_set())
        self.assertEqual(path.read_bytes(),b"")
        self.app._invalidate()
        self.assertFalse(self.app._scope_dirty.is_set())
        self.assertEqual(path.read_text(),self.t.snapshot()["scope"])

    def test_recent_typo_then_deletion_is_not_a_confirmation(self):
        self.event("semantic_typo_pick",code="dtxn",committed="短信",selected_index=0,
                   candidates=["短信"],correct_code="drxn",choice_id="undo")
        self.event("raw_backspace",count=2)
        self.end()
        self.assertFalse(self.db.list_typos())
        self.assertFalse(self.db.list_key_confusions())
        self.assertFalse(self.db.choices()[0]["eligible"])

    @unittest.skipUnless(sys.platform=="win32","Windows controls")
    def test_native_hidden_controls(self):
        # Create process-owned, never visible Windows controls. Do not query
        # the desktop, inspect another app, activate a window or send keystrokes.
        from ctypes import wintypes as wt
        user=ctypes.WinDLL("user32",use_last_error=True)
        create=user.CreateWindowExW
        create.argtypes=[wt.DWORD,wt.LPCWSTR,wt.LPCWSTR,wt.DWORD,
                         ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,
                         wt.HWND,wt.HMENU,wt.HINSTANCE,ctypes.c_void_p]
        create.restype=wt.HWND
        user.DestroyWindow.argtypes=[wt.HWND]
        parent=create(0,"STATIC","",0,0,0,100,80,None,None,None,None)
        self.assertTrue(parent)
        self.addCleanup(user.DestroyWindow,parent)
        fields=[create(0,"EDIT","",0x40000000|style,0,0,80,20,parent,None,None,None) for style in (0,0,32)]
        self.assertTrue(all(fields))
        self.assertEqual([context_tracker.is_password_edit(f) for f in fields],[False,False,True])
        def activate(f):
            return self.t.switch_window(parent,"demo","chat",field_id=f,
                                        password=context_tracker.is_password_edit(f))
        activate(fields[0])
        self.pick()
        activate(fields[1])
        self.pick(1)
        self.assertFalse(activate(fields[2])["learnable"])
        self.pick()
        self.assertEqual(activate(fields[0])["text"],"权利")
        self.assertEqual(activate(fields[1])["text"],"权力")
        self.assertEqual(len(self.db.get_recent_raw_events()),2)
        self.assertFalse(self.db.choices())


if __name__=="__main__":
    unittest.main()
