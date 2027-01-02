"""No model, desktop or external service is required for these regression tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import urllib.request

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.app import FlowApp, ExclusiveHTTPServer, make_handler
from core.conditional import ConditionalWorker, Lexicon, WordScorer, model_file


class ToyEngine:
    """Precomputed log probabilities. The last context token can merge with a word."""
    tokens={"给的":[1,2], "给的时间":[1,3], "给的事件":[1,2,4,5], "给的实践":[1,2,4,6]}
    def tokenize(self, data, **kwargs):
        return self.tokens[data.decode()]

    def reset(self):
        self.calls=[]
        self.scores=[]
        self.n_tokens=0

    def eval(self, ids):
        self.calls.append(list(ids))
        rows={1:{2:-2,3:-5},2:{4:-2},4:{5:-3,6:-4}}
        self.scores[self.n_tokens:]=[rows[i] for i in ids]
        self.n_tokens+=len(ids)


class FakeScorer:
    name = "synthetic"
    def __init__(self):
        self.closed=False
        self.inside=threading.Event()
        self.release=threading.Event()
        self.prefix=[]

    def prepare(self,prompt):
        self.prefix=[prompt]

    def score(self, words, cancelled):
        return {w: (-1 if w == "羹" else -10) for w in words}

    def rank_groups(self,options,cancelled):
        self.inside.set()
        self.release.wait(2)
        for code,words in options:
            yield code,{w:-float(i) for i,w in enumerate(words)}

    def reset(self):
        self.prefix=[]

    def close(self):
        self.closed=True


class ConditionalTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def worker(self):
        fake=FakeScorer()
        worker=ConditionalWorker(self.root,"fake",lambda _:fake)
        worker.start()
        self.addCleanup(worker.stop)
        self.addCleanup(fake.release.set)
        self.assertTrue(worker.ready.wait(2))
        worker.context("A","上文")
        return worker,fake

    def until(self,condition):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            if condition():
                return
            time.sleep(.005)
        self.fail("Worker did not publish in time")

    def test_cross_boundary_merge_and_shared_branch(self):
        scorer=WordScorer.__new__(WordScorer)
        scorer.engine=ToyEngine()
        scorer.cache,scorer.rows,scorer.paths={},{},{}
        scorer.log_probs=lambda row:row
        scorer.reset()
        scorer.prepare("给的")
        groups=list(scorer.rank_groups([("sijm",["时间","事件","实践"])],lambda:False))
        # 时间 replaces 的, so the likelihood difference is -5 - (-2).
        self.assertEqual(groups,[("sijm",{"时间":-3,"事件":-5,"实践":-6})])
        self.assertEqual(scorer.engine.calls,[[1,2],[4]])
        self.assertEqual(scorer.score(["时间"]),{"时间":-3})
        self.assertEqual(list(scorer.rank_groups([("sijm",["时间","事件"])],lambda:True)),[])

    def test_no_future_code_required(self):
        index=Lexicon(self.root/"empty")
        self.assertIn(("gssi",["公司","公示","公式"]),index.groups("gss",["公司","公示","公式"]))
        self.assertFalse(index.groups("gssi",["公司","公示","公式"]))
        self.assertFalse(index.groups("gss",["公司","数学"]))

    def test_first_letter_scoring_requires_context_and_independent_switches(self):
        worker, fake = self.worker()
        fake.release.set()
        worker.context("A", "", allow_pairs=True)
        self.assertFalse(worker.preview("A", "g", []))
        worker.context("A", "我想吃鸡蛋", allow_chars=False)
        self.assertFalse(worker.preview("A", "g", []))
        worker.context("A", "我想吃鸡蛋", allow_words=False)
        self.assertFalse(worker.preview("A", "gss", ["公司", "公式"]))
        self.assertFalse(worker.preview("A", "gg", []))
        token = worker.preview("A", "g", [])
        self.until(lambda: worker.preview_result("A", token, "gg"))
        self.assertEqual(fake.prefix, ["我想吃鸡蛋"])
        self.assertEqual(worker.preview_result("A", token, "gg")["羹"], -1)
        self.assertFalse(worker.preview_result("B", token, "gg"))
        worker.context("B", "另一窗口", reset=True)
        self.assertFalse(worker.preview_result("A", token, "gg"))

    def test_skip_missing_close_rare_reading_or_weak_char(self):
        worker = ConditionalWorker(self.root, "fake")
        scorer = FakeScorer()
        index = Lexicon(self.root/"missing")
        def batch(prefix, values):
            scorer.score = lambda words, cancelled: values
            return list(worker._batches(scorer, index, "上文", Mock(prefix=prefix), lambda: False))
        self.assertFalse(batch("n", {"哪":-1, "呢":-8, "讷":-12}))
        self.assertFalse(batch("n", {"呢":-1, "哪":-5}))
        self.assertFalse(batch("n", {"呢":-2, "哪":-3, "讷":-8}))
        self.assertFalse(batch("n", {"呢":-10, "哪":-14, "讷":-15}))
        self.assertIn("ne", batch("n", {"呢":-1, "哪":-7, "讷":-7})[0])

    def test_space_edits_and_clause_punctuation_update_the_real_event_reader(self):
        app = FlowApp(self.root, enable_os_watch=False, enable_win32_exec=False, gguf="fake")
        self.addCleanup(app.stop)
        app.storage.update_settings({"local_ai_enabled":True, "local_predict_l2":True,
                                     "local_predict_l4":False, "cloud_auto_interval_sentences":0})
        app.local_ai.trigger = Mock()
        app.tracker.switch_window(1, "test", "chat", field_id=2)
        def send(kind, **fields):
            ev = dict(type=kind, scope=app.tracker.snapshot()["scope"], **fields)
            with (self.root/"events.jsonl").open("a", encoding="utf8") as f:
                f.write(json.dumps(ev)+"\n")
            app._read_events()
        for code, word in (("woxd","我想"), ("ci","吃"), ("jidj","鸡蛋")):
            send("manual_select", code=code, committed=word, selected_key="space", choice_id=code)
        self.assertEqual(app.conditional.prompt, "我想吃鸡蛋")
        self.assertTrue(app.conditional.allow_chars)
        self.assertFalse(app.conditional.allow_words)
        self.assertEqual(app.storage.count_pending_staging(), 0)
        send("sentence_boundary", char="，")
        self.assertEqual(app.conditional.prompt, "我想吃鸡蛋，")
        send("raw_backspace", count=1)
        self.assertEqual(app.conditional.prompt, "我想吃鸡蛋")
        send("manual_select", code="gg", committed="羹", selected_key="space", choice_id="last")
        send("sentence_boundary", char="\n")
        self.assertFalse(app.tracker.snapshot()["words"])
        self.assertEqual(app.storage.count_pending_staging(), 1)
        app.tracker.switch_window(1, "test", "chat", field_id=3)
        self.assertEqual(app.conditional.prompt, "")
        self.assertFalse(app.conditional.preview(app.tracker.snapshot()["scope"], "g", []))

    def test_preview_char_menu_frozen_and_manual_pin_protected(self):
        app = FlowApp(self.root, preview=True)
        self.addCleanup(app.stop)
        sb = app.sandbox
        ranker = Mock(model="fake")
        sb.ranker = ranker
        strong = {"更":-10, "耿":-9, "哽":-8, "耕":-9, "羹":-1}
        def type_menu(scores):
            sb.reset()
            ranker.preview_result.return_value = scores
            for key in "jntm gg":
                snap = sb.process_key(key)
            self.assertEqual(snap["committed_text"], "今天")
            return snap["candidates"][0]["text"]
        self.assertEqual(type_menu({}), "更")
        ranker.preview_result.return_value = strong
        self.assertEqual(sb.snapshot()["candidates"][0]["text"], "更")
        self.assertEqual(type_menu(dict(strong, 羹=-5)), "更")
        self.assertEqual(type_menu(strong), "羹")
        sb.storage.upsert_l4_rule("gg","pin","耿",.99,"user_locked","")
        self.assertEqual(type_menu(strong), "耿")

    def test_nonce_replaces_same_prefix_and_stop_discards_result(self):
        worker,fake=self.worker()
        old=worker.preview("A","gss",["公司","公式"])
        self.assertTrue(fake.inside.wait(1))
        new=worker.preview("A","gss",["公司","公式"])
        self.assertNotEqual(old,new)
        fake.release.set()
        self.until(lambda:worker.preview_result("A",new,"gssi"))
        self.assertFalse(worker.preview_result("A",old,"gssi"))
        self.assertFalse(worker.preview_result("B",new,"gssi"))
        self.assertFalse(worker.path.exists())
        worker.stop()
        self.assertFalse(worker.preview_result("A",new,"gssi"))
        self.assertTrue(fake.closed)

    def test_switch_cancels_inflight_request(self):
        worker,fake=self.worker()
        old=worker.preview("A","gss",["公司","公式"])
        self.assertTrue(fake.inside.wait(1))
        worker.context("B","另一窗口",reset=True)
        fake.release.set()
        self.until(lambda:fake.prefix==["另一窗口"])
        self.assertFalse(worker.preview_result("A",old,"gssi"))
        self.assertFalse(worker.preview("A","gss",["公司","公式"]))

    def test_mailbox_incomplete_stale_wrong_scope_and_frame(self):
        worker,fake=self.worker()
        fake.release.set()
        request=dict(scope="A",nonce="11-22-33",prefix="gss",words=["公司","公式"])
        for scope,age,eol in [("A",0,""),("A",2,"\n"),("B",0,"\n")]:
            worker.mailbox.write_bytes((json.dumps(dict(request,scope=scope))+eol).encode())
            stamp=time.time()-age
            os.utime(worker.mailbox,(stamp,stamp))
            worker.poll()
            self.assertFalse(fake.inside.is_set())
        request["nonce"]="11-22-333"
        worker.mailbox.write_bytes((json.dumps(request)+"\n").encode())
        worker.poll()
        self.until(lambda:worker.path.exists() and worker.path.stat().st_size>=8192)
        frame=worker.path.read_bytes()
        size=int(frame[:4])
        self.assertEqual(frame[4:4+size],frame[4+size:4+2*size])
        self.assertIn(b"A\t11-22-333\t",frame)
        self.assertNotIn("上文".encode(),frame)
        worker.stop()
        self.assertEqual(worker.path.stat().st_size,0)

    def test_model_load_failure_is_nonfatal(self):
        invalid=self.root/"invalid.gguf"
        invalid.write_bytes(b"nope")
        with self.assertRaises(ValueError):
            model_file(str(invalid))
        worker=ConditionalWorker(self.root,"no-model",Mock(side_effect=FileNotFoundError))
        with self.assertLogs("core.conditional",level="WARNING"):
            worker.start()
            worker.worker.join(2)
        self.assertFalse(worker.ready.is_set())
        self.assertEqual(worker.last_error,"FileNotFoundError")
        worker.stop()

    def test_visible_order_pinned_incomplete_and_low_margin(self):
        app=FlowApp(self.root,preview=True)
        self.addCleanup(app.stop)
        sb=app.sandbox
        ranker=Mock(model="fake")
        sb.ranker=ranker
        def run(scores):
            sb.reset()
            ranker.preview_result.return_value=scores
            for k in "gssi":
                snap=sb.process_key(k)
            self.assertFalse(snap["committed_text"])
            return snap["candidates"][0]["text"]
        strong={"公司":-9,"公示":-7,"公式":-2}
        self.assertEqual(run({}),"公司")
        ranker.preview_result.return_value=strong
        self.assertEqual(sb.snapshot()["candidates"][0]["text"],"公司")
        self.assertEqual(run({"公司":-8,"公式":-2}),"公司")
        self.assertEqual(run(dict(strong,公司=-3)),"公司")
        self.assertEqual(run(strong),"公式")
        sb.storage.upsert_l4_rule("gssi","pin","公示",.99,"user_locked","")
        self.assertEqual(run(strong),"公示")

    def test_http_preview_does_not_watch_or_consume_events(self):
        app=FlowApp(self.root,preview=True,gguf="fake")
        fake=FakeScorer()
        fake.release.set()
        app.conditional.factory=lambda _:fake
        self.addCleanup(app.stop)
        self.assertFalse(app.tracker.enable_os_watch)
        app.local_ai._query_ollama=Mock(side_effect=AssertionError("Unexpected network request"))
        app.start()
        self.assertTrue(app.conditional.ready.wait(2))
        server=ExclusiveHTTPServer(("127.0.0.1",0),make_handler(app))
        self.addCleanup(server.server_close)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        def get(path,data=None):
            url=f"http://127.0.0.1:{server.server_port}"+path
            with urllib.request.urlopen(url,None if data is None else json.dumps(data).encode(),timeout=3) as response:
                return json.load(response)
        self.assertTrue(get("/api/health")["preview"])
        for k in [*"gssi","Space","Enter"]:
            get("/api/sandbox/key",{"key":k})
        self.assertTrue(get("/api/state")["local_ai"]["loaded"])
        self.assertEqual(len(app.sim_storage.choices()),1)
        self.assertFalse(app.storage.choices())
        self.assertFalse(app.storage.get_recent_raw_events())
        self.assertFalse(app.tracker._thread)
        app.local_ai._query_ollama.assert_not_called()


if __name__=="__main__":
    unittest.main()
