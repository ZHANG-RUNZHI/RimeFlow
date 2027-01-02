"""Offline Lua processor regression tests (optional test dependency: lupa).

Run python -X utf8 tests/lua_replay.py [--repo PATH]. Supply a compatible
decoder with --decoder FILE if desired. Default fixtures deliberately stub the
dictionary and decoder to exercise key handling independently from ranking.
No OS hooks, Rime process, user profile, model server or network are touched.
"""
import argparse
from pathlib import Path
import unittest
import sys

try:
    from lupa.lua54 import LuaRuntime
except ImportError:
    LuaRuntime = None

ROOT = Path(__file__).resolve().parents[1]
DECODER = None
HARNESS = r'''
local function no() return false end
events, errors, scope, screen = {}, {}, "A", ""
os={time=function() return 100 end,clock=function() return 1 end}
io=nil; loadfile=nil; dofile=nil; package.searchers={}
log={error=function(s) errors[#errors+1]=s end}
state=require("zrm_flow.state")
policy={settings={l2_auto_commit=true,l4_auto_commit=true,l68_auto_commit=true,
                  l4_unique_auto_commit=true, single_push_enabled=true},
        l4_whitelist={jntm={word="今天"}},single_push_map={de={word="的"}}}
live=nil
package.loaded["zrm_flow.ipc"]={
    get_policy=function() return policy end,
    get_scope=function() return scope end,
    get_live_predictions=function() return live end,
    append_event=function(ev) events[#events+1]=ev end,
}
-- A test-double for dictionary and scoring decisions, never used in production.
plans={
    jntm={4,"今天"}, tmqi={4,"天气"}, hfhk={4,"很好"},
    tshwsijx={8,"童话世界"},tshwsijm={8,"通话时间"},
    detmqi={2,"的"}, detmduhb={8,"得天独厚"},
    zoyige={2,"做"},zoyigk={4,"座椅"},wzsfme={6,"为什么"},
    ni={2,"你"},dtxn={4,"短信"}
}
function mockpush(code,k,first,pol,pred)
    local p=plans[code]
    if p then return p[1],p[2] end
end
menu_data = {
    d={"的"},de={"的","地","得"},jntm={{"今天",4,"phrase",3},"金田"}, tmqi={{"天气",4,"phrase",3},"天启"}, hfhk={"很好"},
    detm={"得天"},detmqi={{"的",2}},detmduhb={"得天独厚"},
    tshw={"通话","童话","同化"},tshwsi={"通话时"},tshwsijx={"童话世界"},tshwsijm={"通话时间"},
    zo={"做"},zoyi={"座椅"},zoyige={{"座椅",4}},zoyigk={{"座椅",4}},yige={"一个"},
    sijm={"时间","实践","事件","世间","时艰","试剑"},jntmd={{"今天",4}},
    dtxn={{"短信",4,"zrm_sem_typo"}},ni={"你"},wzsfme={"为什么"},dus={{"读",2}},dusu={"读书"},
    hvyi={"会议"},xi={"西"},python={{"python",6,"english"}},
}
local function notifier()
    return {connect=function(self,f) self.callback=f; return {disconnect=no} end}
end
local function emit(n,c) if n.callback then n.callback(c) end end
ctx={input="",ascii=false,caret_pos=0,get_option=function(self) return self.ascii end,
     commit_notifier=notifier(),update_notifier=notifier()}
local function rows() return menu_data[ctx.input] or {} end
seg={start=0,selected_index=0,menu={prepare=no,
    candidate_count=function() return #rows() end,
    get_candidate_at=function(_,idx)
        local row=rows()[idx+1]
        if not row then return end
        if type(row)=="string" then row={row} end
        return {start=0,_end=row[2] or #ctx.input,text=row[1],type=row[3] or "phrase",quality=row[4] or 0}
    end}}
ctx.composition={empty=function() return ctx.input=="" end,back=function() return seg end}
function put(s)
    ctx.input=s
    ctx.caret_pos=#s
    seg.selected_index=0
    emit(ctx.update_notifier,ctx)
end
function ctx:clear() put("") end
function ctx:get_commit_text() return self.out end
function ctx:push_input(k) put(self.input..k); return true end
function ctx:is_composing() return self.input~="" end
function ctx:highlight(idx) seg.selected_index=idx; return true end
function native(text)
    screen=screen..text
    ctx.out=text
    emit(ctx.commit_notifier,ctx)
    ctx:clear()
end
function ctx:commit()
    native(seg.menu:get_candidate_at(seg.selected_index).text)
end
function ctx:select(i)
    self:highlight(i)
    self:commit()
    return true
end
env={engine={context=ctx,schema={page_size=3},commit_text=function(_,text) screen=screen..text end}}
function press(k,ctrl)
    local key={release=no,ctrl=function() return ctrl or false end,alt=no,super=no,repr=function() return k end}
    local rc=processor.func(key,env)
    assert(#errors==0,errors[1])
    if rc==2 and not ctrl and not ctx.ascii then
        if k:match("^[a-z]$") then ctx:push_input(k)
        elseif k=="BackSpace" then put(ctx.input:sub(1,-2)) end
    end
    return rc
end
function typekeys(s)
    for k in s:gmatch(".") do press(k==" " and "space" or k) end
    return screen,ctx.input
end
'''


def runtime(use_real=False):
    base = ROOT / "rime" / "lua"
    lua=LuaRuntime(unpack_returned_tuples=True)
    for name in ("config","state"):
        source=(base/"zrm_flow"/(name+".lua")).read_text(encoding="utf-8")
        lua.execute('package.loaded["zrm_flow.'+name+'"]=(function()\n'+source+'\nend)()')
    lua.execute(HARNESS)
    if use_real and DECODER:
        for name in ("keys","lexicon"):
            source=(base/"zrm_flow"/(name+".lua")).read_text(encoding="utf-8")
            lua.execute('package.loaded["zrm_flow.'+name+'"]=(function()\n'+source+'\nend)()')
        source=Path(DECODER).read_text(encoding="utf-8")
        lua.execute('package.loaded["zrm_flow.decoder"]=(function()\n'+source+'\nend)()')
    elif not use_real:
        lua.execute('package.loaded["zrm_flow.decoder"]={push=mockpush}')
    lua.globals().processor=lua.execute((base/"zrm_flow_processor.lua").read_text(encoding="utf-8"))
    lua.execute("processor.init(env)")
    return lua


@unittest.skipUnless(LuaRuntime, "install lupa for offline Lua tests")
class KeyReplay(unittest.TestCase):
    def setUp(self):
        self.lua=runtime()
        self.g=self.lua.globals()

    def tearDown(self):
        self.assertEqual(len(self.g.errors),0)
        self.lua.execute("processor.fini(env)")

    def test_no_commit_on_length_or_late_prediction(self):
        for code in ("d","de","jntm","wzsfme","tshwsijm"):
            with self.subTest(code=code):
                self.g.put("")
                self.assertEqual(self.g.typekeys(code),("",code))
                self.lua.execute('live={l4_by_code={jntm={word="今天",auto_commit=true}}}')
                self.assertEqual(self.g.screen,"")
        self.assertEqual(len(self.g.events),0)

    def test_next_key_only(self):
        for code,word in (("ni","你"),("jntm","今天"),("wzsfme","为什么"),("tshwsijx","童话世界")):
            g=runtime().globals()
            self.assertEqual(g.typekeys(code+"b"),(word,"b"))
            self.assertEqual(g.events[1].type,"auto_push")
            self.assertEqual(g.events[1].raw_code,code)

    def test_competing_paths(self):
        for seq,out,tail in (("tshwsijx ","童话世界",""),("tshwsijmb","通话时间","b"),
                             ("detmduhb ","得天独厚",""),("detmqih","的","tmqih"),
                             ("zoyig","", "zoyig"),("zoyigeb","做","yigeb"),("zoyigkb","座椅","gkb")):
            with self.subTest(seq=seq):
                g=runtime().globals()
                self.assertEqual(g.typekeys(seq),(out,tail))

    def test_one_letter_space(self):
        self.assertEqual(self.g.typekeys("jntmd tmqihfhk "),("今天的天气很好",""))
        ev=self.g.events
        self.assertEqual([ev[i].code for i in range(1,5)],["jntm","d","tmqi","hfhk"])
        self.assertEqual(ev[2].context_before,"今天")
        self.assertEqual(ev[3].context_window,"今天的")
        self.assertEqual(ev[4].context_before,"天气")

    def test_letter_position(self):
        for seq in ("dusu","hvyi","dt","dtxn"):
            self.g.put("")
            self.assertEqual(self.g.typekeys(seq),("",seq))
        self.assertEqual(self.g.press("Shift+Tab"),2)

    def test_page_and_rank(self):
        g=self.g
        g.typekeys("sijm")
        for key,idx in (("Tab",3),("Tab",3),("v",0),("v",0),("Tab",3)):
            self.assertEqual(g.press(key),1)
            self.assertEqual((g.seg.selected_index,g.ctx.input),(idx,"sijm"))
        self.assertEqual(g.typekeys(" "),("世间",""))
        self.assertEqual((g.events[1].selected_index,g.events[1].candidates[4]),(3,"世间"))
        self.assertEqual(g.press("Tab"),2)
        g.typekeys("sijm")
        g.press("Tab")
        self.assertEqual(g.typekeys("u"),("世间时艰",""))
        self.assertEqual(g.events[2].selected_index,4)
        self.assertEqual(g.typekeys("sijmi"),("世间时艰事件",""))

    def test_odd_prefix_and_emoji_page(self):
        g=self.g
        self.lua.execute('menu_data.sij={"时间","实践","事件","⌚","时机","实际","司机"}')
        g.put("sij")
        for key,idx in (("Tab",3),("Tab",6),("v",3),("v",0),("equal",3),("minus",0)):
            self.assertEqual(g.press(key),1)
            self.assertEqual((g.seg.selected_index,g.ctx.input),(idx,"sij"))
        self.assertEqual((g.screen,len(g.events)),("",0))
        g.put("d")
        self.assertEqual(g.typekeys("v"),("","dv"))
        self.assertEqual(g.press("Tab"),2)

    def test_partial_digit(self):
        self.g.put("jntmd")
        self.assertEqual(self.g.press("1"),1)
        self.assertEqual((self.g.screen,self.g.ctx.input),("今天","d"))
        self.assertEqual(self.g.events[1].raw_code,"jntm")

    def test_count_composing_erase_without_logging_keys(self):
        self.lua.execute('require("zrm_flow.ipc").nonce=function() return "one" end')
        self.g.typekeys("jn")
        self.g.press("BackSpace")
        self.g.press("BackSpace")
        self.g.typekeys("tm")
        self.assertEqual([e.action for _,e in self.g.events.items()],["erase_code","erase_code","retype"])
        for _,e in self.g.events.items():
            self.assertIsNone(e.code)
            self.assertIsNone(e.committed)
        self.assertEqual(self.g.screen,"")

    def test_only_strong_visible_repair_stops_an_actual_push(self):
        for weak in (True,False):
            lua=runtime()
            lua.execute('''
                require("zrm_flow.ipc").nonce=function() return "one" end
                menu_data.jntm[2]={"测试",4,"zrm_sem_typo"}
                put("jntm")
                state.semantic_typo_offer={word="测试",code="jntm",correct_code="jntn",swap=false}
            ''')
            g=lua.globals()
            g.state.semantic_typo_offer.weak=weak
            g.press("b")
            self.assertEqual(g.events[1].action,"offer")
            if weak:
                self.assertEqual((g.screen,g.ctx.input),("今天","b"))
                self.assertEqual(g.events[2].type,"auto_push")
            else:
                self.assertEqual((g.screen,g.ctx.input),("","jntmb"))
                self.assertEqual(g.events[2].action,"blocked")
            self.assertEqual(len(g.events),2)

    def test_semantic_never_pushes(self):
        self.assertEqual(self.g.typekeys("dtxnb"),("","dtxnb"))
        self.g.put("dtxn")
        self.lua.execute('state.semantic_typo_offer={word="短信",code="dtxn",correct_code="drxn"}')
        self.g.press("space")
        self.assertEqual(self.g.events[1].type,"semantic_typo_pick")
        self.assertEqual(self.g.events[1].correct_code,"drxn")

    def test_native_selection_and_scope(self):
        self.g.typekeys("sijm")
        self.g.ctx.select(self.g.ctx,1)
        self.assertEqual((self.g.events[1].code,self.g.events[1].selected_index),("sijm",1))
        self.g.scope="B"
        self.g.typekeys("d ")
        self.assertEqual(self.g.events[2].context_before,"")
        self.assertEqual(self.g.events[2].context_window,"")

    def test_punct_delete_and_retype(self):
        g=self.g
        g.typekeys("sijmu")
        g.press("comma")
        g.press("BackSpace")
        g.press("Return")
        self.assertEqual([g.events[i].type for i in range(1,5)],
                        ["manual_select","sentence_boundary","raw_backspace","sentence_boundary"])
        self.assertEqual(g.events[4].context_window,"实践")
        g.typekeys("sijm")
        g.press("period")
        g.native("时间。")
        self.assertEqual(g.events[5].committed,"时间")
        self.assertEqual(g.events[6].char,"。")
        g.typekeys("sijmu")
        g.press("BackSpace")
        g.press("BackSpace")
        g.typekeys("sijm ")
        self.assertEqual(g.events[10].type,"correction_pair")

    def test_english_and_mid_edit(self):
        g=self.g
        g.put("python")
        self.assertEqual(g.press("u"),2)
        self.assertEqual(g.ctx.input,"pythonu")
        g.put("jntm")
        g.ctx.caret_pos=2
        self.assertEqual(g.press("b"),2)
        g.ctx.ascii=True
        self.assertEqual(g.press("Return"),2)
        self.assertEqual(g.press("BackSpace"),2)
        self.assertEqual(len(g.events),0)

    def test_known_english_prefix_and_idle_controls(self):
        self.lua.execute('policy.english_habits={python={word="Python"}}; menu_data.pyth={"平摊"}; plans.pyth={4,"平摊"}')
        self.assertEqual(self.g.typekeys("python"),("","python"))
        self.g.put("")
        self.assertEqual(self.g.press("Return",True),2)
        self.assertEqual(len(self.g.events),0)

    def test_scope_change_drops_correction_and_previous_menu(self):
        g=self.g
        g.typekeys("sijmu")
        g.press("BackSpace")
        self.assertEqual(g.events[2].raw_code,"sijm")
        self.assertEqual(g.events[2].selected_index,1)
        self.assertEqual(g.events[2].candidates[2],"实践")
        g.press("BackSpace")
        g.scope="other"
        g.typekeys("sijm ")
        self.assertEqual(len(g.events),4)
        self.assertEqual(g.events[4].context_window,"")

    def test_logging_failure_preserves_suffix(self):
        self.lua.execute('package.loaded["zrm_flow.ipc"].append_event=function() error("offline") end; log=nil')
        self.assertEqual(self.g.typekeys("jntmd "),("今天的",""))
        self.assertEqual(self.g.typekeys("zoyigeb"),("今天的做","yigeb"))

    def test_schema(self):
        text=(ROOT/"rime"/"double_pinyin.custom.yaml").read_text(encoding="utf-8")
        self.assertNotIn("abbrev/",text)
        self.assertLess(text.index("lua_processor@*zrm_flow_processor"),text.index("- key_binder"))

    def test_processor_without_stub(self):
        g=runtime(use_real=True).globals()
        self.assertEqual(g.typekeys("tshwsijx "),("童话世界",""))
        self.assertEqual(g.typekeys("tshwsijm "),("童话世界通话时间",""))
        self.assertEqual(g.typekeys("detmduhb "),("童话世界通话时间得天独厚",""))

    def test_fallback_with_dictionary_segments(self):
        if DECODER:
            self.skipTest("only used without a separate decoder")
        lua=runtime(use_real=True)
        g=lua.globals()
        lua.execute('menu_data.detmqi={{"的天气",6,"sentence"}}; menu_data.zoyige={{"做一个",6,"sentence"}}')
        self.assertEqual(g.typekeys("jntmd tmqihfhk "),("今天的天气很好",""))
        self.assertEqual(g.typekeys("detmqih"),("今天的天气很好的","tmqih"))
        g.put("")
        self.assertEqual(g.typekeys("zoyige "),("今天的天气很好的做一个",""))
        g.typekeys("zoyigk")
        self.assertEqual(g.ctx.input,"zoyigk")
        lua.execute('put("d"); function yield(c) result=c.text end; function Candidate(t,a,b,w) return {text=w} end')
        lua.execute('processor.shortcut.func("d",{start=0,_end=1},env)')
        self.assertEqual(g.result,"的")
        lua.execute('result=nil;put("dt");processor.shortcut.func("d",{start=0,_end=1},env)')
        self.assertIsNone(g.result)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--repo",type=Path,default=ROOT)
    p.add_argument("--decoder",type=Path)
    args,rest=p.parse_known_args()
    ROOT, DECODER=args.repo,args.decoder
    unittest.main(argv=[sys.argv[0],*rest],verbosity=2)
