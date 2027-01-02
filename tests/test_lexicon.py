"""Build and inspect synthetic rime-ice data offline."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.build_lexicon import build_lexicon


class LexiconTests(unittest.TestCase):
    def test_guard_uses_extension_only_for_ambiguous_third_characters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base, ext = root/"base.dict.yaml", root/"ext.dict.yaml"
            base.write_text("鸡蛋\tji dan\t343015\n理想\tli xiang\t500312\n理想化\tli xiang hua\t16185\n"
                            "今天\tjin tian\t501272\n今天的\tjin tian de\t9999\n", encoding="utf-8")
            dest = root/"lexicon"
            self.assertEqual(build_lexicon(base, dest)["guarded"], 1)
            original = (dest/"zrm.idx").read_bytes()
            ext.write_text("鸡蛋羹\tji dan geng\t100\n鸡蛋糕\tji dan gao\t100\n"
                           "理想国\tli xiang guo\t99\n一杯羹\tyi bei geng\t100\n", encoding="utf-8")
            self.assertEqual(build_lexicon(base, dest)["guarded"], 2)
            self.assertEqual((dest/"zrm.idx").read_bytes(), original)
            bits = (dest/"guard5.bin").read_bytes()
            self.assertEqual(len(bits), (26**5+7)//8)
            for prefix in ("jidjg", "lixdh"):
                i = sum((ord(c)-97)*26**n for n,c in enumerate(reversed(prefix)))
                self.assertTrue(bits[i//8] & (1 << (i%8)))
            # A failed rebuild leaves the working pair of files intact.
            with self.assertRaises(OSError):
                build_lexicon(base, dest, root/"missing.dict.yaml")
            self.assertEqual((dest/"guard5.bin").read_bytes(), bits)
            self.assertEqual((dest/"zrm.idx").read_bytes(), original)

    def test_weighted_shards_prefixes_and_validated_text(self):
        rows = [
            "今天\tjin tian\t120", "金田\tjin tian\t90", "津田\tjin tian\t17",
            "进田\tjin tian\t30", "金田\tjin tian\t104", "金田\tjin tian\t30",
            "为什么\twei shen me\t345", "为什么呀\twei shen me ya\t150",
            "乱七八糟\tluan qi ba zao\t440", "自然码\tzi ran ma\t29",
            "错\tcuo\t42", "空白\tkong bai\t", '甲"\tjia yi\t9000', "无效\tw u xiao\t1",
            "#忽略\thu lue\t5", "格式\tge shi\t-2",
        ]
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "base.dict.yaml"
            dest = Path(directory) / "shards"
            src.write_text("---\nname: sample\n...\n" + "\n".join(rows), encoding="utf-8-sig")
            report = build_lexicon(src, dest)
            self.assertEqual(report["rows"], 10)
            def shard(key):
                with (dest / "zrm.idx").open("rb") as f:
                    self.assertEqual(f.readline(), b"RimeFlow-2\n")
                    while header := f.readline():
                        group, size = header.split()
                        data = f.read(int(size))
                        if group.decode() == key:
                            return data.decode()
                return ""
            self.assertIn('jntm\t今天:120,金田:104,进田:30', shard("jn"))
            self.assertIn('jnt\t120', shard("jn"))
            self.assertIn('wzsfm\t345', shard("wz"))
            self.assertIn('wzsfmey\t150', shard("wz"))
            self.assertIn('lrqibazk\t乱七八糟:440', shard("lr"))
            self.assertIn('zirjma\t自然码:29', shard("zi"))
            self.assertEqual(shard("zz"), "")
            src.write_text("# empty\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_lexicon(src, dest)
            self.assertIn("今天", shard("jn"))


if __name__ == "__main__":
    unittest.main()
