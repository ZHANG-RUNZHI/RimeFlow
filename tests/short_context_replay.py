"""Offline check of short contexts and two-key spelling ambiguity.
No training, IME events, user history, or network. A local RimeFlow base
index and model are required only for --gguf.
"""
import argparse
import itertools
from pathlib import Path
import string
import sys
from collections import Counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.conditional import Lexicon, WordScorer, ConditionalWorker, MIN_GAP
from core.keymap import canonical, keyboard_tables
from core.zrm_codec import word_to_zrm_codes

PAIRS = '''线上 会议
美好 回忆
童年 回忆
视频 会议
数学 公式
入职 公司
网上 公示
化学 反应
及时 反映
如实 反映
受教育 权利
滥用 权力
基本 权利
绝对 权力
过期 食品
录制 视频
上传 视频
安全 食品
突发 事件
开会 时间
社会 实践
一点 食盐
科学 实验
扮演 饰演
工作 经历
旺盛 精力
经济 形势
具体 形式
环游 世界
我的 师姐
打破 纪录
会议 记录
美好 未来
屏幕 显示
提出 建议
并不 介意
出乎 意料
接受 治疗
身体 健康
珍惜 时间
参加 比赛
轻松 解决
重要 意义
电影 导演
改变 计划
需要 帮助
从事 研究
人工 智能
孩子 成长
相互 理解
深入 思考
阅读 文章
检查 结果
公开 透明
真诚 感谢
产生 影响
用户 输入
本地 模型
合理 使用
快速 恢复'''


def keyspace():
    tables = keyboard_tables()
    alphabet = {a+b for a,b in itertools.product(string.ascii_lowercase, repeat=2)}
    valid = {c for c in alphabet if canonical(c) in tables["syllables"]}
    dead = alphabet-valid
    left = set("qwertasdfgzxcvb")
    cross = {c for c in valid if (c[0] in left) != (c[1] in left)}
    print("valid / invalid", len(valid), len(dead))
    for label, codes in [("all", valid), ("cross-hand (B left)", cross)]:
        print(label, Counter("same" if a==b else "valid" if b+a in valid else "invalid" for a,b in codes))
    def alternatives(c):
        return {a for a in valid if a == c[::-1] or any(
            a[i]==c[i] and a[1-i] in tables["neighbors"][c[1-i]] for i in (0,1))}
    print("Possible one-neighbor or reversed corrections", sorted(Counter(len(alternatives(c)) for c in dead).items()))
    print("dt", sorted(alternatives("dt")))


def replay(index, scorer):
    # Bound this microbenchmark to the first three dictionary entries.
    # No IPC, latency cutoff, fourth candidate, or personalized weights.
    results = []
    for row in PAIRS.splitlines():
        prompt, target = row.split()
        for code in word_to_zrm_codes(target, 12):
            words = dict(index.groups(code[:3], [])).get(code, [])[:3]
            if target in words:
                break
        else:
            print("outside top three", row)
            continue
        chosen = [words[0]]
        for boundary in (False, True):
            scorer.reset()
            if boundary:
                ConditionalWorker._prepare(scorer, prompt)
            else:
                scorer.prepare(prompt)
            values = scorer.score(words)
            best, second = sorted(words, key=lambda w: -values[w])[:2]
            chosen.append(best if values[best]-values[second]>=MIN_GAP else words[0])
        if chosen[1] != chosen[2]:
            print(row, chosen[1], "->", chosen[2])
        results.append([w==target for w in chosen])
    print("eligible / total", len(results), len(PAIRS.splitlines()))
    print("dictionary / original / short context", [sum(col) for col in zip(*results)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gguf")
    parser.add_argument("--index", type=Path, default=Path.home()/".zrm-flow/lexicon/zrm.idx")
    args = parser.parse_args()
    keyspace()
    if args.gguf:
        if not args.index.is_file():
            parser.error("Provide a base dictionary index with --index")
        model = WordScorer(args.gguf)
        try:
            print("device", model.device)
            replay(Lexicon(args.index), model)
        finally:
            model.close()
