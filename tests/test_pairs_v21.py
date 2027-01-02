"""Synthetic two-word ambiguities. No user data, live IME or model required."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.conditional import ConditionalWorker, Lexicon, Request
from core.feedback import pair_preferences
from scripts.build_lexicon import build_lexicon

try:
    from lupa.lua54 import LuaRuntime
except ImportError:
    LuaRuntime = None


class PairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        source = self.root/"base"
        source.write_text("已经\tyi jing\t100\n大的\tda de\t100\n打的\tda de\t50\n"
                          "打得\tda de\t60\n大道\tda dao\t80\n打到\tda dao\t20\n"
                          "已经打到\tyi jing da dao\t1\n", encoding="utf8")
        build_lexicon(source, self.root/"lexicon")
        self.index = Lexicon(self.root/"lexicon/zrm.idx")
        self.worker = ConditionalWorker(self.root, "fake")

    def test_prefetch_only_matching_left_no_whole_word(self):
        groups = self.index.pair_groups("yijydad", ["已经大道"])
        self.assertEqual(groups, ("已经", [("yijydade", ["大的", "打得", "打的"])]))
        for words in ([], ["还是"], ["一经", "已经"]):
            self.assertEqual(self.index.pair_groups("yijydad", words), ("", []))

    def test_score_shared_left_does_not_need_committed_text(self):
        scorer = Mock(prefix=[1])
        scorer.rank_groups.return_value = [("yijydade", {"大的": -8., "打的": -3.})]
        req = Request("A", "nonce", "yijydad", ("已经到",), 0)
        rows = list(self.worker._scores(scorer, self.index, "", req, lambda: False))
        scorer.prepare.assert_called_once_with("\n已经")
        self.assertEqual(rows, [("yijydade", {"已经大的": -8., "已经打的": -3.})])
        self.assertFalse(list(self.worker._scores(scorer, self.index, "", req, lambda: True)))

    def test_empty_context_must_be_explicitly_enabled(self):
        self.worker.context("A", "")
        self.assertFalse(self.worker.preview("A", "yijydad", ["已经"]))
        self.worker.context("A", "", allow_pairs=True)
        self.assertFalse(self.worker.preview("B", "yijydad", ["已经"]))
        self.assertFalse(self.worker.preview("A", "dad", ["大的"]))
        self.assertTrue(self.worker.preview("A", "yijydad", ["已经"]))
        self.worker.context("B", "", reset=True)
        self.assertIsNone(self.worker.pending)
        self.assertFalse(self.worker.preview("B", "yijydad", ["已经"]))

    def test_transfer_requires_explicit_kept_contrast(self):
        row = dict(code="yijydade", word="已经打的", rank=1, eligible=True, kind="manual_select",
                   display={"pairs":["已经大的","已经打的"]}, visible=["已经大的","已经打的"])
        stats = {"yijydade": {"word":"已经打的"}}
        self.assertEqual(pair_preferences([row, row], stats), {"dade":"打的"})
        for other in (dict(row, eligible=False), dict(row, kind="auto_push"),
                      dict(row, rank=0), dict(row, visible=["已经打的"])):
            self.assertEqual(pair_preferences([row, other], stats), {})
        self.assertFalse(pair_preferences([row, row], {}))


@unittest.skipUnless(LuaRuntime, "requires lupa")
class PairFilterTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        base = ROOT/"rime"/"lua"
        self.lua.execute('''
            io=nil
            policy={settings={conditional_enabled=true,semantic_typo_enabled=false}}
            package.loaded["zrm_flow.ipc"]={
                get_policy=function() return policy end,
                get_live_predictions=function() end,
                whole_word=function() return {gap=1.5, groups={jntmsijm=scores}} end}
            function Candidate(kind,start,stop,text,comment)
                return {type=kind,start=start,_end=stop,text=text,comment=comment}
            end
            function yield(c) output[#output+1]=c.text end
            function menu(kind)
                output={}
                local rows={Candidate(kind or "sentence",0,8,"今天时间",""),Candidate("phrase",0,4,"今天","")}
                local n=0
                filter.func({iter=function() return function() n=n+1; return rows[n] end end},
                            {engine={context={input="jntmsijm"}}})
                return table.concat(output,"|")
            end
        ''')
        for name in ("config","state","keys","lexicon","decoder"):
            source = (base/"zrm_flow"/(name+".lua")).read_text(encoding="utf8")
            self.lua.execute('package.loaded["zrm_flow.'+name+'"]=(function()\n'+source+'\nend)()')
        self.lua.globals().filter = self.lua.execute((base/"zrm_flow_filter.lua").read_text(encoding="utf8"))

    def test_native_preserved_on_missing_partial_or_close_scores(self):
        expected = "今天时间|今天事件|今天实践|今天"
        for scores in ({}, {"今天时间":-10, "今天实践":-1},
                       {"今天时间":-4, "今天事件":-3.5, "今天实践":-7}):
            self.lua.globals().scores = self.lua.table_from(scores)
            self.assertEqual(self.lua.eval("menu()"), expected)
        self.assertEqual(self.lua.eval('menu("zrm_phrase")'), "今天时间|今天")
        self.lua.execute("policy.blacklist={sijm=true}")
        self.assertEqual(self.lua.eval("menu()"), "今天时间|今天")

    def test_second_key_can_override_counts_but_not_user_choices(self):
        self.lua.execute('''
            local state = require("zrm_flow.state")
            state.reset("A")
            local ipc = require("zrm_flow.ipc")
            ipc.prefetch = function(scope, code, words)
                assert(scope=="A" and code=="g" and next(words)==nil)
                return "req"
            end
            ipc.whole_word = function(scope, token, code)
                assert(scope=="A" and token=="req" and code=="gg")
                return {gap=2, groups={gg=scores}}
            end
            function chars(code)
                local rows,n={},0
                output={}
                for _,w in ipairs({"更","耿","哽","耕","羹"}) do
                    rows[#rows+1]=Candidate("phrase",0,#code,w,"")
                end
                filter.func({iter=function() return function() n=n+1; return rows[n] end end},
                            {engine={context={input=code}}})
                return table.concat(output,"|")
            end
            policy.settings.conditional_chars=true
            chars("g")
            assert(not state.request)
            state.push_word("鸡蛋")
            chars("g")
            assert(state.request=="req")
        ''')
        strong = {"更":-10, "耿":-9, "哽":-8, "耕":-9, "羹":-1}
        for values in ({}, {"更":-10, "羹":-1}, dict(strong, 羹=-5), dict(strong, 庚=0)):
            self.lua.globals().scores = self.lua.table_from(values)
            self.assertEqual(self.lua.eval('chars("gg")'), "更|耿|哽|耕|羹")
        self.lua.globals().scores = self.lua.table_from(strong)
        self.lua.execute('policy.word_stats={gg={commits=5,confidence=1,word="更"}}')
        self.assertEqual(self.lua.eval('chars("gg")'), "羹|更|耿|哽|耕")
        self.lua.execute('policy.pin_words={gg="耿"}')
        self.assertEqual(self.lua.eval('chars("gg")'), "耿|更|哽|耕|羹")
        self.lua.execute('policy.pin_words=nil; policy.l2_rules={["鸡蛋|gg"]={source="user_locked",word="耕"}}')
        self.assertTrue(self.lua.eval('chars("gg")').startswith("耕|"))
        self.lua.execute('policy.l2_rules=nil; policy.settings.conditional_chars=false')
        self.assertTrue(self.lua.eval('chars("gg")').startswith("更|"))

    def test_only_weak_prior_and_strong_context_wins(self):
        self.lua.execute('policy.pair_preferences={sijm="实践"}')
        self.lua.globals().scores = self.lua.table_from({"今天时间":-4, "今天事件":-5, "今天实践":-3.9})
        self.assertEqual(self.lua.eval("menu()"), "今天实践|今天时间|今天事件|今天")
        self.lua.globals().scores = self.lua.table_from({"今天时间":-8, "今天事件":-1, "今天实践":-5})
        self.assertEqual(self.lua.eval("menu()"), "今天事件|今天时间|今天实践|今天")
        self.lua.execute('policy.pin_words={jntmsijm="今天时间"}')
        self.assertTrue(self.lua.eval("menu()").startswith("今天时间|"))


if __name__=="__main__":
    unittest.main()
