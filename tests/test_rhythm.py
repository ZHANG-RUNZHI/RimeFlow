"""Regression coverage for overlapping words, typo hints and local counters."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.app import FlowApp
from core.conditional import Lexicon
from core.rhythm import Rhythm
from scripts.build_lexicon import build_lexicon

try:
    from lupa.lua54 import LuaRuntime
except ImportError:
    LuaRuntime = None


class TestRhythm(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.app = FlowApp(self.path, enable_os_watch=False, enable_win32_exec=False)
        self.addCleanup(self.app.stop)
        self.app.storage.update_settings(dict(local_ai_enabled=False, cloud_auto_interval_sentences=0))
        self.app.tracker.switch_window(7, "test", "chat", field_id=10)
        self.next_id = 0

    def write(self, kind, **fields):
        self.next_id += 1
        fields.setdefault("scope", self.app.tracker.snapshot()["scope"])
        if kind in Rhythm.commits:
            fields.update(choice_id=str(self.next_id), raw_code=fields["code"])
            fields.setdefault("selected_index", 0)
        with (self.path/"events.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(dict(type=kind, **fields))+"\n")
        self.app._read_events()

    def summary(self):
        return Rhythm.summary(self.app.storage.get_metrics())

    def test_interruptions_and_immediate_rewrite(self):
        self.write("manual_commit", committed="今天", code="jntm", selected_key="space")
        self.write("auto_push", committed="时间", code="sijm", selected_index=1)
        self.write("raw_backspace", count=2)
        self.write("manual_select", committed="事件", code="sijm", selected_index=1)
        self.write("flow_signal", action="erase_code")
        self.write("flow_signal", action="retype")
        self.write("manual_commit", committed="好", code="hk")
        result = self.summary()["today"]
        self.assertEqual(result["push_retype"], 1)
        self.assertEqual(result["push_undo"], 1)
        self.assertEqual(result["select"], 1)
        self.assertEqual(result["chars"], 7)
        self.assertEqual(result["erases"], 3)
        self.assertEqual(result["erase_rate"], 42.86)
        self.assertEqual(result["average"], 2.5)
        self.assertEqual(result["retype"], 1)

    def test_accept_and_undo_repair(self):
        self.write("flow_signal", action="offer", swap=True)
        self.write("flow_signal", action="blocked")
        self.write("semantic_typo_pick", committed="又称为", code="ybgcwz",
                   wrong_code="ybgcwz", correct_code="ybcgwz", selected_index=2)
        self.write("raw_backspace")
        self.write("raw_backspace")
        r = self.summary()["total"]
        for name in ("pick", "offer", "swap_offer", "swap_pick", "pick_undo", "blocked"):
            self.assertEqual(r[name], 1)
        self.assertIsNone(r["average"])
        self.assertEqual(r["erase_text"], 2)
        self.assertEqual(len(self.app.storage.get_recent_raw_events()), 1)

    def test_scope_and_sensitive_guard(self):
        self.write("flow_signal", action="offer", scope="stale")
        self.write("flow_signal", action="retype", sensitive=True)
        self.write("flow_signal", action="strange")
        self.app.tracker.switch_window(1, "test", "chat", field_id=11, password=True)
        self.write("flow_signal", action="blocked")
        self.assertFalse(self.summary()["today"])

    def test_daily_and_reset(self):
        self.write("flow_signal", action="offer")
        self.app.storage.inc_metric("rhythm_date", -1)
        self.assertFalse(self.summary()["today"])
        self.write("flow_signal", action="offer")
        self.assertEqual(self.summary()["today"]["offer"], 1)
        self.assertEqual(self.summary()["total"]["offer"], 2)
        self.app.storage.reset_all_learning()
        self.assertFalse(self.summary()["today"])
        self.assertNotIn("offer", self.summary()["total"])

    def test_time_and_enter_split_runs(self):
        self.write("manual_commit", code="ni", committed="你")
        self.write("sentence_boundary", char="\n")
        self.write("manual_commit", code="hk", committed="好")
        self.app.rhythm.last -= 31
        self.write("manual_commit", code="jntm", committed="今天")
        self.assertEqual(self.summary()["total"]["runs"], 3)


class TestLookahead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        source = self.path/"test.dict"
        source.write_text("要和\tyao he\t129410\n要喝\tyao he\t26375\n"
                          "喝茶\the cha\t78790\n和差\the cha\t761\n"
                          "要喝酒\tyao he jiu\t5000\n喝酒\the jiu\t222580\n"
                          "喝水\the shui\t70410\n"
                          "今天\tjin tian\t200000\n今天是\tjin tian shi\t60000\n"
                          "时间\tshi jian\t200000\n事件\tshi jian\t100000\n"
                          "上榜\tshang bang\t1000\n上班\tshang ban\t50000\n", encoding="utf8")
        build_lexicon(source, self.path/"lexicon")

    def test_overlapping_dictionary_without_future_key(self):
        lex = Lexicon(self.path/"lexicon/zrm.idx")
        group = dict(lex.continuations("ykhec", ["要和"]))
        self.assertIn("要喝茶", group["ykheca"])
        self.assertIn("要和差", group["ykheca"])
        self.assertFalse(lex.continuations("ykhec", []))
        self.assertFalse(lex.continuations("ykhej", ["要和"]))
        self.assertIn("是见", dict(lex.pair_groups("jntmsij", ["今天是"])[1])["jntmsijm"])

    @unittest.skipUnless(LuaRuntime, "requires lupa")
    def test_exact_word_neighbor_context_and_lookahead_guards(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.globals().folder = self.path.as_posix()
        lua.execute("""
        policy={settings={conditional_enabled=true},word_stats={shbj={word="上班",commits=1}}}
        package.loaded["zrm_flow.ipc"]={
            get_data_dir=function() return folder end,
            get_policy=function() return policy end,
            get_live_predictions=function() end,
            whole_word=function() return packet end
        }
        """)
        base = ROOT/"rime"/"lua"
        for name in ("config","state","keys","lexicon","decoder"):
            source = (base/"zrm_flow"/(name+".lua")).read_text(encoding="utf8")
            lua.execute('package.loaded["zrm_flow.'+name+'"]=(function()\n'+source+'\nend)()')
        lua.globals().filter = lua.execute((base/"zrm_flow_filter.lua").read_text(encoding="utf8"))
        lua.execute("""
        dec=require("zrm_flow.decoder")
        assert(not dec.correction("shbh",policy,nil))
        policy.word_stats.shbj.commits=2
        assert(dec.correction("shbh",policy,nil).weak)
        policy.word_stats.shbj=nil
        local live={l4_by_code={shbj={word="上班",confidence=.99}}}
        local offer=dec.correction("shbh",policy,live)
        assert(offer and offer.weak and offer.contextual)
        assert(not dec.push("ykhe","c","要和",policy,nil,"phrase"))
        local function menu(kind,start,stop,text,comment)
            return {type=kind,start=start,_end=stop,text=text,comment=comment}
        end
        Candidate=menu
        function yield(c) output[#output+1]=c.text end
        function check()
            output={}
            local n=0
            filter.func({iter=function() return function()
                n=n+1
                if n==1 then return menu("sentence",0,6,"要和差","") end
            end end},{engine={context={input="ykheca"}}})
            return output[1]
        end
        assert(check()=="要喝茶")
        packet={gap=1.5,groups={lykheca={["要和差"]=-2,["要喝茶"]=-1}}}
        assert(check()=="要和差")
        packet.groups.lykheca["要和差"]=-8
        assert(check()=="要喝茶" and output[2]=="要和差")
        policy.pin_words={ykheca="要和差"}
        assert(check()=="要和差")
        """)
