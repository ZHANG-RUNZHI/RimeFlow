"""
In-memory personal knowledge graph backed by SQLite.

Edge types:
- seq:   consecutive word transition inside a sentence ("不想" -> "出门")
- topic: intra-sentence co-occurrence / semantic association ("下雨" -> "出门", "架构" -> "性能")
- scene: active app scene affinity ("scene:code" -> "架构", "scene:chat" -> "吃饭")

Spreading Activation lets EVERY keyword in the current sentence diffuse activation simultaneously,
so long-distance cues ("今天外面下雨了，我实在不想___" -> "出门") can affect ranking.
"""

from __future__ import annotations

import math
import re
import threading
from collections import defaultdict
from typing import Any

from core.storage import FlowStorage
from core.zrm_codec import word_to_zrm_codes

EN_NODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,23}$")
ZH_2CHAR_RE = re.compile(r"^[\u4e00-\u9fff]{2}$")
PARTICLE_EDGE_CHARS = set("的了着过吗呢吧啊哦呀嘛啦么地得个就都在是我你他她它这那和与及把被给向对从")

# Common Chinese filler/discourse/function 2-char stopwords that must NOT pollute the concept Knowledge Graph
GRAPH_STOPWORDS: set[str] = {
    "就是", "这个", "那个", "但是", "没有", "还有", "现在", "已经", "其实", "还是",
    "然后", "因为", "所以", "如果", "这样", "这种", "那样", "那种", "有点", "一下",
    "不是", "都是", "一样", "可以", "什么", "怎么", "那么", "这么", "非常", "应该",
    "觉得", "感觉", "时候", "里面", "东西", "起来", "出来", "下去", "过来", "这里",
    "那里", "自己", "我们", "你们", "他们", "她们", "它们", "一个", "一些", "有些",
    "一点", "一直", "似乎", "比如", "好像", "来着", "其他", "或者", "而且", "并且",
    "不过", "虽然", "只要", "只有", "为了", "关于", "通过", "进行", "开始", "需要",
    "可能", "肯定", "确实", "真的", "好的", "是的", "是不", "也应", "能帮", "来讲",
    "来说", "的话", "比较", "基本", "一般", "稍微", "完全", "直接", "本来", "原来",
    "之后", "之前", "以后", "以前", "最后", "首先", "其次", "另外", "还有", "同时",
    "并且", "但是", "然而", "所以", "于是", "因此", "因为", "由于", "虽然", "即使",
    "就算", "如果", "要是", "假如", "只要", "除非", "无论", "不管", "尽管", "反正",
    "大概", "也许", "估计", "应该", "必须", "一定", "绝对", "居然", "竟然", "居然",
    "果然", "终于", "刚刚", "刚才", "马上", "立刻", "赶紧", "顺便", "随便", "正好",
    "刚好", "恰恰", "简直", "实在", "确实", "的确", "真是", "实在", "特别", "十分",
    "极其", "相当", "挺好", "还好", "太好", "最好", "第一", "第二", "第三",
}


BROKEN_FRAGMENTS: set[str] = {"是不", "也应", "能帮", "想的", "打的", "够了"}
SEQ_SINGLE_OK: set[str] = set("我你他她它的了在是不有也就都还又会要能把被给和与跟")


def is_seq_token(word: str) -> bool:
    """
    Valid token for the Real Sequential Transition Graph (`seq` edges — NO TF-IDF filtering!):
    Preserves real spoken connectives & transitions (就是/但是/所以/觉得/时候/没有/自动/上屏/bug/AI),
    blocking only obvious single-char fragments or broken typing splits.
    """
    w = (word or "").strip()
    if not w:
        return False
    if EN_NODE_RE.fullmatch(w):
        return True
    if w in BROKEN_FRAGMENTS:
        return False
    # Only a supplied token can become a 6/8-key word. Never concatenate neighbours here.
    if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", w):
        return True
    if len(w) == 1 and w in SEQ_SINGLE_OK:
        return True
    return False


def is_graph_concept(word: str) -> bool:
    """
    True only for meaningful Personal Knowledge Graph concepts:
    - English technical/habit terms (len 2..24, e.g. bug, AI, Qwen, GPU, Python)
    - 2-char Chinese content words that are NOT discourse stopwords and don't start/end with broken particles (e.g. 打的/想的/够了)
    """
    w = (word or "").strip()
    if not w:
        return False
    if EN_NODE_RE.fullmatch(w):
        return True
    if not ZH_2CHAR_RE.fullmatch(w):
        return False
    if w in GRAPH_STOPWORDS:
        return False
    if w[0] in PARTICLE_EDGE_CHARS or w[-1] in PARTICLE_EDGE_CHARS:
        return False
    return True


def tokens_with_boundaries(words: list[str], text: str) -> list[str]:
    """Insert a boundary for punctuation or missing material. Never invent adjacency."""
    if not text:
        return words
    pos = 0
    out: list[str] = []
    for word in words:
        at = text.find(word, pos)
        if not word or at < 0:
            # Old records may have stale segmentations after edits.
            return []
        if at > pos:
            out.append("")
        out.append(word)
        pos = at + len(word)
    return out


class PersonalGraph:
    def __init__(self, storage: FlowStorage) -> None:
        self.storage = storage
        self._lock = threading.RLock()
        self._nodes: dict[str, dict[str, Any]] = {}
        # adj[src] -> list of (dst, edge_type, weight)
        self._adj: dict[str, dict[tuple[str, str], float]] = defaultdict(dict)
        self.reload()

    def reload(self) -> None:
        nodes, edges = self.storage.load_all_graph()
        with self._lock:
            self._nodes = {n["node_id"]: n for n in nodes}
            self._adj = defaultdict(dict)
            for e in edges:
                self._adj[e["src"]][(e["dst"], e["edge_type"])] = float(e["weight"])

    def record_word(self, word: str, code: str = "", prev_word: str = "", scene: str = "general") -> None:
        """
        Records a word into the Real Sequential Transition Graph (`seq` edges — NO TF-IDF stopword filtering!)
        so consecutive spoken habits (e.g. 问题->就是, 但是->好像, 自动->上屏) are preserved faithfully.
        """
        w = word.strip()
        if not is_seq_token(w):
            return
        is_en = bool(EN_NODE_RE.fullmatch(w))
        if not code:
            if is_en:
                code = w.lower()
            else:
                cs = word_to_zrm_codes(w, 1)
                code = cs[0] if cs else ""
        self.storage.upsert_graph_node(w, "word", code, 1)
        with self._lock:
            cur = self._nodes.get(w)
            if cur:
                cur["freq"] = int(cur.get("freq", 1)) + 1
                if code:
                    cur["code"] = code
            else:
                self._nodes[w] = {"node_id": w, "node_type": "word", "code": code, "freq": 1}

        if prev_word and prev_word != w and is_seq_token(prev_word):
            self.add_edge(prev_word, w, "seq", delta=0.55)

    def compute_corpus_idf(self, extra_doc: list[str] | None = None, max_docs: int = 400) -> tuple[int, dict[str, int], dict[str, float]]:
        """
        Compute smooth IDF over the user's own cleaned sentence corpus:
          idf(w) = ln((N + 1) / (df(w) + 1)) + 1.0
        Returns (N, df_map, idf_map).
        """
        sents = self.storage.list_sentences(limit=max_docs)
        docs: list[set[str]] = []
        for s in sents:
            ws = {w.strip() for w in (s.get("words") or []) if is_graph_concept(w)}
            if ws:
                docs.append(ws)
        if extra_doc:
            ew = {w.strip() for w in extra_doc if is_graph_concept(w)}
            if ew:
                docs.append(ew)

        n_docs = len(docs)
        df: dict[str, int] = defaultdict(int)
        for doc in docs:
            for w in doc:
                df[w] += 1
        idf = {w: math.log((n_docs + 1.0) / (cnt + 1.0)) + 1.0 for w, cnt in df.items()}
        return n_docs, dict(df), idf

    def extract_sentence_keywords(
        self, words: list[str], max_df_ratio: float = 0.45, min_docs_for_idf: int = 8
    ) -> list[tuple[str, float]]:
        """
        Filter non-keywords using static concept check + dynamic personal TF-IDF salience.
        Once corpus has >= min_docs_for_idf sentences, any personal verbal tic appearing in > 45% of all
        sentences (low IDF) is automatically filtered out even if it isn't in GRAPH_STOPWORDS!
        Returns [(word, salience_weight_in_[0.45, 1.45])].
        """
        raw = [w.strip() for w in words if is_graph_concept(w)]
        if not raw:
            return []

        n_docs, df, idf = self.compute_corpus_idf(extra_doc=raw)
        if n_docs < min_docs_for_idf:
            return [(w, 1.0) for w in raw]

        # Compute TF-IDF for each word in this sentence
        tf_counts: dict[str, int] = defaultdict(int)
        for w in raw:
            tf_counts[w] += 1
        total_len = float(len(raw))

        tfidf: dict[str, float] = {}
        for w, cnt in tf_counts.items():
            doc_ratio = df.get(w, 1) / float(n_docs)
            if doc_ratio > max_df_ratio:
                continue  # Personal high-DF non-keyword / verbal tic -> drop!
            tf = cnt / total_len
            tfidf[w] = tf * idf.get(w, 1.0)

        if not tfidf:
            return []

        max_score = max(tfidf.values()) or 1.0
        # Keep words with meaningful relative TF-IDF (avoid bottom-tail noise in long sentences)
        out: list[tuple[str, float]] = []
        for w in raw:
            sc = tfidf.get(w)
            if sc is None:
                continue
            rel = sc / max_score
            if len(tfidf) >= 6 and rel < 0.25:
                continue
            salience = round(0.45 + 1.0 * rel, 3)  # [0.45, 1.45]
            out.append((w, salience))
        return out

    def prune_low_idf_hubs(self, max_df_ratio: float = 0.45, min_docs_for_idf: int = 10) -> list[str]:
        """
        Retroactively detects personal non-keyword hubs (words appearing in > 45% of all sentences)
        and removes ONLY their noisy `topic` edges — keeping the `seq` Real Transition Graph intact!
        """
        n_docs, df, _ = self.compute_corpus_idf()
        if n_docs < min_docs_for_idf:
            return []
        ubiquitous = [w for w, cnt in df.items() if (cnt / float(n_docs)) > max_df_ratio]
        if not ubiquitous:
            return []
        removed: set[str] = set()
        stale: list[tuple[str, str]] = []
        hubs = set(ubiquitous)
        with self._lock:
            for src, neighbors in self._adj.items():
                for dst, kind in neighbors:
                    if kind == "topic" and (src in hubs or dst in hubs):
                        stale.append((src, dst))
        for src, dst in stale:
            self.delete_edge(src, dst, "topic")
            removed.update(hubs.intersection((src, dst)))
        return sorted(removed)

    def learn_sentence(self, words: list[str], scene: str = "general", *, text: str = "") -> None:
        """
        Dual-Graph ingestion:
        1. Real Sequential Transition Graph (`seq`): preserves ALL real consecutive transitions (NO TF-IDF drop!)
           so next-word prediction accurately reflects your real phrasing & connectives.
        2. Topic Keyword Graph (`topic`): strictly filtered by stopwords + personal TF-IDF salience
           so long-distance topic spreading activation & visual concept graph stay clean and sharp!
        """
        # Graph A: Real sequential transitions (unfiltered by TF-IDF)
        prev = ""
        for word in tokens_with_boundaries(words, text):
            w = word.strip()
            if not is_seq_token(w):
                prev = ""
                continue
            self.record_word(w, prev_word=prev, scene=scene)
            prev = w

        # Graph B: TF-IDF weighted topic keyword co-occurrence
        kw_pairs = self.extract_sentence_keywords(words)
        n = len(kw_pairs)
        for i in range(n):
            a, sa = kw_pairs[i]
            for j in range(i + 1, min(n, i + 5)):
                b, sb = kw_pairs[j]
                if a == b:
                    continue
                dist_decay = 1.0 / (1.0 + 0.4 * (j - i))
                salience_mult = math.sqrt(sa * sb)
                self.add_edge(a, b, "topic", delta=round(0.42 * dist_decay * salience_mult, 3))

    def add_edge(self, src: str, dst: str, edge_type: str, delta: float = 0.5) -> None:
        src, dst = src.strip(), dst.strip()
        if not src or not dst or src == dst:
            return
        with self._lock:
            missing = [word for word in (src, dst) if word not in self._nodes]
        for word in missing:
            self.storage.upsert_graph_node(word, "scene" if word.startswith("scene:") else "word", "", 1)
        self.storage.upsert_graph_edge(src, dst, edge_type, delta)
        with self._lock:
            old = self._adj[src].get((dst, edge_type), 0.0)
            self._adj[src][(dst, edge_type)] = max(0.05, min(10.0, old + delta))
            if src not in self._nodes:
                self._nodes[src] = {"node_id": src, "node_type": "scene" if src.startswith("scene:") else "word", "code": "", "freq": 1}
            if dst not in self._nodes:
                self._nodes[dst] = {"node_id": dst, "node_type": "word", "code": "", "freq": 1}

    def penalize_edge(self, src: str, dst: str, edge_type: str = "seq", penalty: float = 0.8) -> None:
        if not src or not dst or penalty <= 0:
            return
        with self._lock:
            if (dst, edge_type) not in self._adj.get(src, {}):
                return
            new_w = max(0.05, self._adj[src][(dst, edge_type)] - penalty)
            self._adj[src][(dst, edge_type)] = new_w
        self.storage.upsert_graph_edge(src, dst, edge_type, -penalty)

    def delete_edge(self, src: str, dst: str, edge_type: str) -> None:
        self.storage.delete_graph_edge(src, dst, edge_type)
        with self._lock:
            self._adj.get(src, {}).pop((dst, edge_type), None)

    def activate(
        self,
        sentence_words: list[str],
        scene: str = "general",
        limit: int = 12,
        prev_words: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Spreading activation over the current sentence and decayed same-window previous sentence
        (topic edges only, no cross-sentence seq bleed) + active scene.
        Returns ranked candidate words with normalized confidence and activation sources.
        """
        scores: dict[str, float] = defaultdict(float)
        sources: dict[str, list[str]] = defaultdict(list)

        with self._lock:
            n = len(sentence_words)
            # 1. Every word in current sentence diffuses along topic edges (and last word strongly along seq edges)
            for idx, w in enumerate(sentence_words):
                dist_from_end = (n - 1) - idx
                recency = math.exp(-0.22 * dist_from_end)
                neighbors = self._adj.get(w)
                if not neighbors:
                    continue
                for (dst, etype), weight in neighbors.items():
                    if dst.startswith("scene:"):
                        continue
                    if etype == "seq":
                        if dist_from_end == 0:
                            contrib = weight * 1.45
                        elif dist_from_end == 1:
                            contrib = weight * 0.45
                        else:
                            continue
                    elif etype == "topic":
                        contrib = weight * (0.75 + 0.45 * recency)
                    else:
                        contrib = weight * 0.5 * recency
                    scores[dst] += contrib
                    if len(sources[dst]) < 3 and w not in sources[dst]:
                        sources[dst].append(w)

            # 1b. Same-window previous sentence diffuses softly along topic edges only (0.45x decay)
            if prev_words:
                seen_prev: set[str] = set()
                for pw in reversed(prev_words[-12:]):
                    pw = (pw or "").strip()
                    if not pw or pw in seen_prev:
                        continue
                    seen_prev.add(pw)
                    neighbors = self._adj.get(pw)
                    if not neighbors:
                        continue
                    for (dst, etype), weight in neighbors.items():
                        if dst.startswith("scene:") or etype != "topic":
                            continue
                        scores[dst] += weight * 0.45
                        tag = f"上句:{pw}"
                        if len(sources[dst]) < 3 and tag not in sources[dst]:
                            sources[dst].append(tag)

            # 2. Active scene diffuses along scene edges
            if scene and scene != "general":
                s_neighbors = self._adj.get(f"scene:{scene}")
                if s_neighbors:
                    for (dst, etype), weight in s_neighbors.items():
                        if not dst.startswith("scene:"):
                            scores[dst] += weight * 0.45
                            if len(sources[dst]) < 3:
                                sources[dst].append(f"场景:{scene}")

            ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:limit]
            out: list[dict[str, Any]] = []
            for word, raw_score in ranked:
                # Smooth logistic normalization into [0.65, 0.97]
                conf = round(0.62 + 0.35 * (1.0 - math.exp(-raw_score / 2.2)), 4)
                node = self._nodes.get(word, {})
                code = node.get("code") or ""
                if not code:
                    cs = word_to_zrm_codes(word, 1)
                    code = cs[0] if cs else ""
                out.append(
                    {
                        "word": word,
                        "code": code,
                        "score": round(raw_score, 3),
                        "confidence": conf,
                        "activated_by": sources[word],
                    }
                )
            return out

    def snapshot_for_ui(self, query: str = "", max_edges: int = 80, graph_view: str = "topic") -> dict[str, Any]:
        q = query.strip().lower()
        view = graph_view if graph_view in ("topic", "seq", "all") else "topic"
        with self._lock:
            edges_list: list[dict[str, Any]] = []
            topic_cnt = 0
            seq_cnt = 0
            for src, nbrs in self._adj.items():
                for (dst, etype), wgt in nbrs.items():
                    if etype == "seq":
                        seq_cnt += 1
                    else:
                        topic_cnt += 1
                    if view == "topic" and etype == "seq":
                        continue
                    if view == "seq" and etype != "seq":
                        continue
                    if q and (q not in src.lower() and q not in dst.lower() and q not in etype.lower()):
                        continue
                    edges_list.append({"src": src, "dst": dst, "edge_type": etype, "weight": round(wgt, 2)})
            edges_list.sort(key=lambda x: -x["weight"])
            top_edges = edges_list[:max_edges]

            # Build compact node set for SVG rendering (top 26 nodes in selected graph view)
            node_degrees: dict[str, int] = defaultdict(int)
            for e in top_edges[:36]:
                node_degrees[e["src"]] += 1
                node_degrees[e["dst"]] += 1
            vis_nodes = [
                {
                    "id": nid,
                    "type": "scene" if nid.startswith("scene:") else "word",
                    "degree": deg,
                }
                for nid, deg in sorted(node_degrees.items(), key=lambda x: -x[1])[:26]
            ]
            vis_ids = {n["id"] for n in vis_nodes}
            vis_edges = [e for e in top_edges[:40] if e["src"] in vis_ids and e["dst"] in vis_ids]

            return {
                "view": view,
                "node_count": len(self._nodes),
                "edge_count": topic_cnt + seq_cnt,
                "topic_edge_count": topic_cnt,
                "seq_edge_count": seq_cnt,
                "edges": top_edges,
                "viz": {"nodes": vis_nodes, "edges": vis_edges},
            }
