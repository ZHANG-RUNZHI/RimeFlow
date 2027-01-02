"""Isolated Weasel / librime replay using public dictionaries and a minimal test schema.

Run this as a standalone script. The child process uses a fresh home, a copy of
rime.dll, no user dictionary, no installed schema, no hooks. --gguf adds offline scoring on fixed examples.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if __name__ != "__main__":
    raise ImportError("Run native_replay.py as a separate process")
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--dll", type=Path, required=True)
parser.add_argument("--chars", type=Path, required=True, help="rime-ice 8105.dict.yaml")
parser.add_argument("--dict", type=Path, required=True, help="rime-ice base.dict.yaml")
parser.add_argument("--runs", type=int, default=3)
parser.add_argument("--report", type=Path)
parser.add_argument("--gguf", default="")
parser.add_argument("--cpu-only", action="store_true",help="Run the same GGUF tests on CPU")
parser.add_argument("--pipeline",action="store_true",help="Live event tail and timing checks only, with --gguf")
parser.add_argument("--unseen",action="store_true",help="Use 16 previously unseen spellings")
parser.add_argument("--policy-timing", action="store_true", help="Isolated first-key timing during policy refresh")
parser.add_argument("--paced",action="store_true",help="Timed comparison without a model")
parser.add_argument("--interval", type=float, default=100)
parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
args = parser.parse_args()
if not args.child:
    sys.path.insert(0,str(ROOT))
    from core.conditional import model_file
    options=["--gguf",str(model_file(args.gguf)), "--interval",str(args.interval)] if args.gguf else (["--paced","--interval",str(args.interval)] if args.paced else [])
    if args.policy_timing:
        if args.gguf or args.paced or args.pipeline or args.unseen:
            parser.error("--policy-timing is a standalone replay")
        options.append("--policy-timing")
    if args.cpu_only:
        options.append("--cpu-only")
    if args.pipeline:
        if not args.gguf or args.unseen or args.paced:
            parser.error("--pipeline requires --gguf alone")
        options.append("--pipeline")
    if args.unseen:
        if not args.gguf and not args.paced:
            parser.error("--unseen needs --paced or --gguf")
        options.append("--unseen")
    with tempfile.TemporaryDirectory(prefix="rimeflow-replay-") as folder:
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()),
             "--child", "--dll", str(args.dll.resolve()), "--chars", str(args.chars.resolve()),
             "--dict", str(args.dict.resolve()), "--runs", str(args.runs), *options], cwd=folder)
        report = Path(folder) / "report.json"
        if args.report and report.exists():
            shutil.copyfile(report, args.report)
        sys.exit(result.returncode)

sys.path.insert(0, str(ROOT))
from scripts.build_lexicon import build_lexicon
# Capture only the CUDA DLL path before switching to the temporary profile.
from core.compute import CUDA_LIBS

root = Path.cwd()
base = root / "engine"
assert not base.exists()
profile=base/'home'
shared=base/'shared'
user=base/'user'
for p in [base,profile,shared,user,user/'build',base/'logs',profile/'.zrm-flow']:
    p.mkdir(parents=True,exist_ok=True)
os.chdir(base)
for name in ['HOME','USERPROFILE','TMP','TEMP','APPDATA','LOCALAPPDATA','XDG_DATA_HOME']:
    os.environ[name]=str(profile)
os.environ.pop('LUA_PATH',None)
os.environ.pop('LUA_CPATH',None)
assert Path.home()==profile
import ctypes as c
from ctypes import c_int as I,c_char_p as S,c_void_p as P,c_size_t as SID, POINTER as Ptr, byref, sizeof
dll=args.dll
if not (base/'rime.dll').exists():
    shutil.copyfile(dll,base/'rime.dll')
rime=c.CDLL(str(base/'rime.dll'))
print('DLL', 'api',hasattr(rime,'rime_get_api'),'plain',hasattr(rime,'RimeSetup'),flush=True)
class Traits(c.Structure):
    _fields_=[('size',I),('shared',S),('user',S),('distribution',S),('code',S),('version',S),('app',S),('modules',Ptr(S)),('level',I),('logs',S),('prebuilt',S),('staging',S)]
class Composition(c.Structure):
    _fields_=[('length',I),('caret',I),('start',I),('end',I),('preedit',S)]
class Candidate(c.Structure):
    _fields_=[('text',S),('comment',S),('reserved',P)]
class Menu(c.Structure):
    _fields_=[('page_size',I),('page_no',I),('last',I),('highlighted',I),('n',I),('candidates',Ptr(Candidate)),('keys',S)]
class Commit(c.Structure):
    _fields_=[('size',I),('text',S)]
class Context(c.Structure):
    _fields_=[('size',I),('comp',Composition),('menu',Menu),('preview',S),('labels',Ptr(S))]
names=('setup notify init finalize maintenance busy join deployer_init prebuild deploy deploy_schema deploy_config sync create find destroy clean_stale clean_all process_key commit_comp clear get_commit free_commit get_context free_context get_status free_status set_opt get_opt set_property get_property list_schema free_schema get_schema select_schema').split()
class API(c.Structure):
    _fields_=[('size',I)]+[(name,P) for name in names]
rime.rime_get_api.restype=Ptr(API)
api=rime.rime_get_api().contents
def call(name,ret,*args):
    addr=getattr(api,name)
    assert addr and api.size>=getattr(API,name).offset
    return c.CFUNCTYPE(ret,*args)(addr)
traits=Traits(sizeof(Traits)-4,str(shared).encode(),str(user).encode(),b'RimeFlowTest',b'flow_test',b'0.1',b'rime.rf_test',None,1,str(base/'logs').encode(),str(shared/'build').encode(),str(user/'build').encode())
dev=ROOT/'rime'
print('DEV',dev,flush=True)
shutil.copytree(dev/'lua',user/'lua',dirs_exist_ok=True)
flow=profile/'.zrm-flow'
(flow/'scope.txt').write_text('independent-replay-only',encoding='ascii')
stats=build_lexicon(args.dict, flow/"lexicon")
print(stats, flush=True)
def setup():
    (shared/'default.yaml').write_text('''config_version: "1.0"
schema_list:
  - schema: rf_test
menu:
  page_size: 3
ascii_composer:
  switch_key:
    Shift_L: commit_code
switcher:
  caption: "RimeFlow-test"
  hotkeys: [F4]
''',encoding='utf-8')
    if not (shared/'rf_test.dict.yaml').exists():
        with (shared/'rf_test.dict.yaml').open('w',encoding='utf-8') as f:
            f.write('---\nname: rf_test\nversion: "1.0"\nsort: by_weight\nuse_preset_vocabulary: false\n...\n')
            for file in [args.chars, args.dict]:
                with file.open('r',encoding='utf-8') as inp:
                    for line in inp:
                        if line.strip() and not line.startswith('#') and line.count('\t')>=2:
                            f.write(line)
    scheme='''schema:
  schema_id: rf_test
  name: "RimeFlowTest"
  version: "1.3"
switches:
  - name: ascii_mode
    reset: 0
    states: [中文, ABC]
engine:
  processors: [ascii_composer, recognizer, lua_processor@*zrm_flow_processor, key_binder, speller, punctuator, selector, navigator, express_editor]
  segmentors: [ascii_segmentor, matcher, abc_segmentor, punct_segmentor, fallback_segmentor]
  translators: [punct_translator, script_translator, lua_translator@*zrm_flow_processor*shortcut, lua_translator@*zrm_flow_translator]
  filters: [lua_filter@*zrm_flow_filter, uniquifier]
speller:
  alphabet: zyxwvutsrqponmlkjihgfedcba
  delimiter: " '"
translator:
  dictionary: rf_test
  enable_user_dict: false
  enable_word_completion: false
  max_sentences: 1
menu:
  page_size: 3
  alternative_select_labels: ["␣", "u", "i"]
punctuator:
  half_shape:
    ".": "。"
    ",": "，"
'''
    (shared/'rf_test.schema.yaml').write_text(scheme,encoding='utf-8')
    source=(dev/'double_pinyin.custom.yaml').read_text(encoding='utf-8')
    algebra=source.split('  speller/algebra:',1)[1].split('  pin_cand_filter:',1)[0]
    (user/'rf_test.custom.yaml').write_text('patch:\n  speller/algebra:'+algebra,encoding='utf-8')
setup()
call('setup',None,Ptr(Traits))(byref(traits))
call('init',None,Ptr(Traits))(None)
try:
    if not (user/'build'/'rf_test.prism.bin').exists() or '--deploy' in sys.argv:
        if call('maintenance',I,I)(1):
            call('join',None)()
        print('build',list(p.name for p in (user/'build').glob('*')),flush=True)
    begin=time.perf_counter()
    sid=call('create',SID)()
    init_ms=round((time.perf_counter()-begin)*1000,2)
    print('Session init (ms)',init_ms)
    assert sid
    name=c.create_string_buffer(128)
    assert call('get_schema',I,SID,S,c.c_size_t)(sid,name,len(name))
    print('schema',name.value,flush=True)
    assert name.value==b'rf_test'
    def keys(seq, delay=0):
        call("clear",None,SID)(sid)
        committed=""
        steps=[]
        for k in seq:
            if steps and delay: time.sleep(max(0,delay-(time.perf_counter_ns()-start)/1e9))
            key={"\t":0xff09,"\b":0xff08,"\n":0xff0d}.get(k,ord(k))
            start=time.perf_counter_ns()
            call("process_key",I,SID,I,I)(sid,key,0)
            out=Commit(sizeof(Commit)-4)
            if call("get_commit",I,SID,Ptr(Commit))(sid,byref(out)):
                committed+=out.text.decode()
                call("free_commit",I,Ptr(Commit))(byref(out))
            ctx=Context(sizeof(Context)-4)
            if not call("get_context",I,SID,Ptr(Context))(sid,byref(ctx)):
                raise RuntimeError("Missing engine context")
            elapsed=(time.perf_counter_ns()-start)/1e6
            m=ctx.menu
            candidates=[x.text.decode() for x in m.candidates[:m.n]] if m.n else []
            steps.append(dict(key=k,ms=round(elapsed,4),committed=committed,
                              raw=(ctx.comp.preedit or b"").decode(),page=m.page_no,candidates=candidates))
            call("free_context",I,Ptr(Context))(byref(ctx))
        return steps

    if args.policy_timing:
        # Exercise the production writer and Lua reader without a live profile or GPU.
        import statistics
        from core.policy import PolicyCompiler

        class SyntheticPolicy(PolicyCompiler):
            count = 0

            def build_policy(self):
                self._version += 1
                words = {f"q{i:05}": dict(word="示例", commits=10, confidence=.92,
                                          candidates=[dict(word="示例", commits=10)])
                         for i in range(2022)}
                words["zids"] = dict(word="自动", commits=self.count+2, confidence=.92)
                return dict(version=self._version, settings=dict(conditional_enabled=True,
                            conditional_chars=True), word_stats=words)

        publisher = SyntheticPolicy(None, None, None, flow)
        publisher.export_lua()
        time.sleep(1.26)
        keys("zids ")
        samples = {group: [] for group in ("full", "delta", "unchanged")}
        for group in ("full", "delta", "unchanged", "unchanged", "delta", "full") * 6:
            if group != "unchanged":
                publisher.count += 1
            policy = publisher.export_lua(rebuild=group == "full")
            time.sleep(1.26)
            steps = keys("zids ")
            event = json.loads((flow / "events.jsonl").read_bytes().splitlines()[-1])
            assert steps[0]["candidates"] and steps[-1]["committed"] == "自动", steps
            assert event["presentation"]["policy"] == policy["version"], (group, event)
            samples[group].append(steps[0]["ms"])
        for group, values in samples.items():
            print(group, "n", len(values), "first key median ms", statistics.median(values),
                  "max", max(values), flush=True)
        (root / "report.json").write_text(json.dumps(dict(first_key_ms=samples,
            snapshot_bytes=(flow / "policy_cache.lua").stat().st_size)), encoding="utf-8")
        call("destroy", I, SID)(sid)
        sys.exit(0)

    cases=[
        ("d",""),("d ","的"),("dt",""),("jntm",""),("jntmd","今天"),
        ("jntmd tmqihfhk ","今天的天气很好"),("jntmdetmqihfhk ","今天的天气很好"),
        ("zelidetmqi ","这里的天气"),("zelidetmduhb ","这里得天独厚"),
        ("jntmwjshyiqicifj ","今天晚上一起吃饭"),
        ("tshwsijx",""),("tshwsijx ","童话世界"),("tshwsijm ","通话时间"),
        ("tshwsijxn","童话世界"),("tshswijxu","童话世界"),
        ("tshswijxnb\b2","童话世界"),("tshswijxni2 ","童话世界你"),
        ("dtxn ","短信"),("jtnmu","今天"),("shbh ","上榜"),("dsxi ","东西"),
        ("wzsfme ","为什么"),("surufa ","输入法"),
        ("leyige ","了一个"),("zoyige ","做一个"),("zoyigkdu ","座椅高度"),
        ("yijydade",""),
        ("lixdh",""),("lixdhw",""),("lixdhw ","理想化"),
        ("jidjg",""),("jidjgk ","鸡蛋糕"),("yibzgg ","一杯羹"),
        ("anqr ","安全"),("ajqr ","安全"),("qunm ","去年"),("qvnm ","去年"),
        ("sij\tv ","时间"),("sijm\tv ","时间"),("sijm\t ","世间"),("sijmu","事件"),("sijmi","实践"),("dusu ","读书"),
    ]
    runs=[]
    failed=[]
    for run in range(max(args.runs,1)):
        records=[]
        for seq,expected in cases:
            steps=keys(seq)
            last=steps[-1]
            ok=last["committed"]==expected
            if seq.endswith(" "):
                ok=ok and not last["raw"]
            if seq in ("tshswijxnb\b2","tshwsijxn"):
                ok=ok and last["raw"]=="n"
            if seq in ("lixdh", "lixdhw", "lixdhw ", "jidjg", "jidjgk ", "yibzgg "):
                ok=ok and not any(step["committed"] for step in steps[:6])
                if seq=="lixdhw":
                    ok=ok and last["candidates"][:1]==["理想化"]
            if seq=="yijydade":
                ok=ok and set(last["candidates"])=={"已经大的","已经打得","已经打的"}
            if seq=="sij\tv ":
                ok=ok and steps[2]["raw"]==steps[3]["raw"]==steps[4]["raw"]
                ok=ok and steps[3]["page"]==1 and steps[4]["page"]==0
            if seq=="sijm\tv ":
                ok=ok and steps[3]["raw"]==steps[4]["raw"]==steps[5]["raw"]
                ok=ok and steps[4]["page"]==1 and steps[5]["page"]==0
            if seq.startswith(("tshw", "tshs")):
                ok=ok and not any(step["committed"] for step in steps[:8])
            if not ok:
                failed.append((run,seq,last))
            records.append(dict(sequence=seq,expected=expected,ok=ok,steps=steps))
        samples=sorted(step["ms"] for row in records for step in row["steps"])
        summary=dict(passed=sum(r["ok"] for r in records), cases=len(records), keys=len(samples),
                     p50_ms=samples[len(samples)//2], p95_ms=samples[(len(samples)*95-1)//100],
                     p99_ms=samples[(len(samples)*99-1)//100],max_ms=samples[-1])
        print("Run",run+1,summary,flush=True)
        runs.append(dict(summary=summary,records=records))
    # Separate functional checks, outside the timed run. Use synthetic
    # explicit choices to exercise SQLite -> predictor -> Lua -> real Rime.
    from core.storage import FlowStorage
    from core.local_ai import LocalAIPredictor
    from core.graph import PersonalGraph
    storage=FlowStorage(flow/"testing.db")
    storage.update_settings({"local_ai_enabled":False})
    ai=LocalAIPredictor(storage,PersonalGraph(storage),flow)
    checks=[]
    try:
        for clause,word in [("用户输入了","一串"),("家族","遗传"),("明天去","上班")]:
            for _ in range(2):
                storage.record_normal_commit("shbj" if word=="上班" else "yicr",word,1,context_before=clause)
        for clause, seq, expected in [
            ("用户输入了","yicr ","一串"), ("用户输入了","yictu","一串"),
            ("家族","yicr ","遗传"), ("明天去","shbhu","上班"), ("明天去","shbh ","上榜"),
        ]:
            ai.trigger(clause,[clause],scope="independent-replay-only",sync=True)
            time.sleep(.08)
            steps=keys(seq)
            ok=steps[-1]["committed"]==expected and not steps[-1]["raw"]
            checks.append(dict(prompt=clause,expected=expected,sequence=seq,steps=steps,ok=ok))
            if not ok:
                failed.append((clause,seq,steps))
        print("Learned contextual choices",sum(x["ok"] for x in checks),"/",len(checks))
    finally:
        ai.stop()
        storage.close()
    comparisons=[]
    if (args.gguf or args.paced) and not args.pipeline:
        from ranking_cases import CASES, HOLDOUT, UNSEEN
        if args.unseen:
            CASES, HOLDOUT = [], UNSEEN
        # First measure the actual menu without hints. No target is passed
        # to either engine. Each prompt receives a fresh scope.
        native={code:keys(code)[-1]["candidates"] for _,code,_ in CASES+HOLDOUT}
        # The daemon and Rime run in separate processes in production. Sharing
        # Python's interpreter lock would add spurious waits to ctypes timings.
        worker=subprocess.Popen([sys.executable,"-B","-X","utf8",str(ROOT/"tests/ranking_worker.py"),
                                 str(flow),args.gguf,str(CUDA_LIBS),str(int(args.cpu_only))],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                 text=True,encoding="utf-8") if args.gguf else None
        if worker and worker.stdout.readline().strip()!="ready":
            worker.wait(timeout=10)
            raise RuntimeError("Model worker did not start")
        enabled="true" if worker else "false"
        (flow/"policy_cache.lua").write_text("return {version=99,settings={conditional_enabled="+enabled+"}}")
        (flow/"policy_version.txt").write_text("99")
        time.sleep(1.35)
        try:
            for i,(prompt,code,expected) in enumerate(CASES+HOLDOUT):
                scope=f"case-{i}"
                (flow/"scope.txt").write_text(scope)
                if worker:
                    worker.stdin.write(json.dumps([scope,prompt])+"\n")
                    worker.stdin.flush()
                    assert worker.stdout.readline().strip()=="ack"
                menu=keys(code+" ",args.interval/1000)
                event=json.loads((flow/"events.jsonl").read_bytes().splitlines()[-1])
                assert event["scope"]==scope
                pres=event.get("presentation") or {}
                before=native[code]
                now=menu[-2]["candidates"]
                comparisons.append(dict(prompt=prompt,code=code,expected=expected,baseline=before,holdout=i>=len(CASES),
                                        result=now,details=pres,steps=menu))
                print(code,prompt,expected,before[:1],now[:1],pres.get("reason"),pres.get("ms"),flush=True)
        finally:
            if worker:
                worker.stdin.close()
                if worker.wait(timeout=8):
                    raise RuntimeError("Model worker failed")
                worker.stdout.close()
    # Feed the actual Lua events into a fresh backend. No synthetic ranking
    # events here. A decision must survive selection, paging and a later edit.
    from core.app import FlowApp
    app=FlowApp(flow,enable_os_watch=False)
    decisions={}
    try:
        app.storage.update_settings({"local_ai_enabled":False})
        app.tracker.switch_window(1,"test","chat",field_id=101)
        keys("sijm\t ")
        app._read_events()
        assert not app.storage.choices()
        keys("\n")
        app._read_events()
        page,=app.storage.choices()
        assert (page["rank"],page["page"],page["word"])==(3,1,"世间"),page
        assert page["visible"][0]=="世间" and page["outcome"]=="kept",page
        decisions["page"]=page["visible"]
        app.tracker.switch_window(1,"test","chat",field_id=102)
        keys("qrli \b\bqrliu\n")
        app._read_events()
        _,first,last=app.storage.choices()
        assert first.get("replacement_id")==last["id"] and first["outcome"]=="replaced",first
        assert last["eligible"] and last["word"]=="权力" and not last["before"],last
        decisions["edit"]=[first["word"],last["word"]]
        keys("jntm ")
        app._read_events()
        assert not app.tracker.switch_window(1,"test","chat",field_id=101)["text"]
        keys("tmqi ")
        app._read_events()
        assert app.tracker.switch_window(1,"test","chat",field_id=102)["text"]=="今天"
        assert app.tracker.switch_window(1,"test","chat",field_id=101)["text"]=="天气"
        decisions["drafts"]=True
        print("Lua to database",decisions)
    finally:
        app.stop()
    if args.gguf:
        # Also exercise real Lua -> event tailer -> tracker -> model -> Lua ->
        # confirmed choice. No prompt injection, no foreground window read.
        if args.cpu_only:
            storage=FlowStorage(flow/"zrm_flow.db")
            storage.update_settings({"local_ai_cpu_only":True})
            storage.close()
        app=FlowApp(flow,enable_os_watch=False,gguf=args.gguf)
        try:
            app.storage.update_settings({"local_ai_enabled":True,"cloud_ai_enabled":False})
            app.policy.export_lua()
            app.tracker.switch_window(2,"e2e","chat",field_id=201)
            app.start()
            assert app.conditional.ready.wait(20)
            print("Integrated device",app.conditional.device,app.conditional.fallback,flush=True)
            decisions["device"]=app.conditional.device
            time.sleep(1.4)  # policy polling, outside the timing comparison
            if args.pipeline:
                decisions["timing"]=[]
                for i,ms in enumerate((60,100,170,300)*2):
                    app.tracker.switch_window(2,"e2e","chat",field_id=300+i)
                    menu=keys("suxt gssi",ms/1000)
                    # Read diagnostic evidence *after* the menu is visible.
                    # No commit, Enter or training between the timing checks.
                    time.sleep(.50)
                    req=json.loads((flow/"conditional.req").read_bytes())
                    packet=(flow/"conditional.tsv").read_bytes()
                    n=int(packet[:4])
                    frame=packet[4:4+n].decode()
                    valid=(req["prefix"]=="gss" and req["scope"]==app.tracker.snapshot()["scope"]
                           and frame.startswith(req["scope"]+"\t"+req["nonce"]+"\t"))
                    decisions["timing"].append(dict(interval=ms, text=menu[-1]["committed"],
                            first=menu[-1]["candidates"][0], final_scores=valid and "\ngssi\t" in frame))
                print("Live timing",decisions["timing"])
                app.tracker.switch_window(2,"e2e","chat",field_id=399)
                split = keys("lixd hw ", .20)
                time.sleep(.20)
                snap = app.tracker.snapshot()
                decisions["space_context"] = dict(before=split[4]["committed"], first=split[6]["candidates"][:1],
                                                   after=split[-1]["committed"], prompt=app.conditional.prompt)
                print("Space context", decisions["space_context"])
                if (split[4]["committed"] != "理想" or split[6]["committed"] != "理想"
                        or split[-1]["committed"] != "理想化" or snap["text"] != app.conditional.prompt
                        or snap["text"] != "理想化" or snap["words"] != ["理想","化"]):
                    failed.append(("space_context", decisions["space_context"]))
                app.tracker.switch_window(2,"e2e","chat",field_id=400)
            typed=keys("suxt gssi \n",.35 if args.pipeline else .17)
            time.sleep(.25)
            row=app.storage.choices()[-1]
            decisions["end_to_end"]=dict(committed=typed[-1]["committed"],before=row["before"],
                                           selected=row["word"],reason=row["display"].get("reason"),
                                           eligible=row["eligible"])
            print("Integrated",decisions["end_to_end"])
            if (typed[-1]["committed"]!="数学公式" or row["before"]!="数学" or row["word"]!="公式"
                    or not row["eligible"] or row["display"].get("reason")!="whole_word"):
                failed.append(("end_to_end",decisions["end_to_end"]))
        finally:
            app.stop()
    (root/"report.json").write_text(json.dumps(dict(decisions=decisions,lexicon=stats,init_ms=init_ms,runs=runs,context=checks,interval=args.interval,comparisons=comparisons),ensure_ascii=False,indent=2),
                                    encoding="utf-8")
    call("destroy",I,SID)(sid)
finally:
    call("finalize",None)()
if failed:
    print("Failed:",failed[:10])
    sys.exit(1)
