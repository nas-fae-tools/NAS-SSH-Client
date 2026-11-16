"""v2.22 终端快照模块单测：Recorder / list_all / to_text / cleanup / 开关。"""
import os
import sys
import tempfile
import time
import unittest
import json
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "source"))
import term_snapshot as ts  # noqa: E402


class TermSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.container = Path(tempfile.mkdtemp(prefix="termsnap-test-"))
        self.root = self.container / 'term-snapshots'
        self.root.mkdir()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.container, ignore_errors=True)

    def test_new_install_exclusion_initialized_once(self):
        self.assertEqual(ts.get_exclude_ips(self.root), ['192.168.0.0/16'])
        self.assertTrue(ts.host_excluded(self.root, '192.168.101.46'))
        cfg = json.loads(ts._cfg_path(self.root).read_text('utf-8'))
        self.assertTrue(cfg['exclude_ips_initialized'])
        ts.set_exclude_ips(self.root, [])
        self.assertEqual(ts.get_exclude_ips(self.root), [])
        ts.set_enabled(self.root, False)
        self.assertEqual(ts.get_exclude_ips(self.root), [])
        ts.set_exclude_ips(self.root, ['10.0.0.0/8'])
        self.assertEqual(ts.get_exclude_ips(self.root), ['10.0.0.0/8'])

    def test_existing_empty_config_and_legacy_choices_not_overwritten(self):
        for saved in [{}, {'exclude_ips': []}, {'exclude_ips': ['10.0.0.0/8']}]:
            ts._cfg_path(self.root).write_text(json.dumps(saved))
            self.assertEqual(ts.get_exclude_ips(self.root), saved.get('exclude_ips', []))
            self.assertEqual(json.loads(ts._cfg_path(self.root).read_text()), saved)

    def test_recorder_write_and_close(self):
        rec = ts.Recorder(self.root, "abcd1234", "kfnas-6800 (.33)")
        rec.write(b"hello ")
        rec.write(b"\x1b[31mworld\x1b[0m\r\n")
        rec.close()
        raw = rec.path.read_bytes()
        self.assertEqual(raw, b"hello \x1b[31mworld\x1b[0m\r\n")
        self.assertEqual(rec.path.parent.name, "kfnas-6800 (.33)-abcd1234")
        self.assertTrue(rec.name.endswith(".snap"))

    def test_recorder_zero_bytes_removed_on_close(self):
        rec = ts.Recorder(self.root, "abcd1234", "host")
        rec.close()
        self.assertFalse(rec.path.exists())

    def test_recorder_overflow_protection(self):
        rec = ts.Recorder(self.root, "abcd1234", "host")
        chunk = b"x" * (1024 * 1024)
        for _ in range(ts.MAX_SEG_BYTES // (1024 * 1024) + 1):
            rec.write(chunk)
        rec.close()
        self.assertTrue(rec.overflowed)
        self.assertLessEqual(rec.path.stat().st_size, ts.MAX_SEG_BYTES + 1024 * 1024)

    def test_list_all_groups_and_sorts(self):
        r1 = ts.Recorder(self.root, "aaaa1111", "hostA")
        r1.write(b"one")
        r1.close()
        time.sleep(0.02)
        r2 = ts.Recorder(self.root, "aaaa1111", "hostA")
        r2.write(b"two")
        r2.close()
        r3 = ts.Recorder(self.root, "bbbb2222", "hostB")
        r3.write(b"three")
        r3.close()
        data = ts.list_all(self.root)
        hosts = {h["dir"]: h for h in data["hosts"]}
        self.assertEqual(len(hosts), 2)
        self.assertEqual(len(hosts["hostA-aaaa1111"]["segs"]), 2)
        # 最新段排前
        segs = hosts["hostA-aaaa1111"]["segs"]
        self.assertTrue(segs[0]["start"] >= segs[1]["start"])
        self.assertEqual(data["stats"]["segments"], 3)

    def test_to_text_strips_ansi(self):
        raw = b"\x1b[32mPASSED\x1b[0m  plain\r\n\x1b[1;33mwarn\x1b[0m\tx\x07"
        text = ts.to_text(raw)
        self.assertIn("PASSED", text)
        self.assertIn("warn", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)

    def test_enabled_toggle_default_on(self):
        self.assertTrue(ts.is_enabled(self.root))
        ts.set_enabled(self.root, False)
        self.assertFalse(ts.is_enabled(self.root))
        ts.set_enabled(self.root, True)
        self.assertTrue(ts.is_enabled(self.root))

    def test_cleanup_by_age(self):
        rec = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec.write(b"old")
        rec.close()
        old = time.time() - (ts.KEEP_DAYS + 1) * 86400
        os.utime(rec.path, (old, old))
        rec2 = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec2.write(b"new")
        rec2.close()
        result = ts.cleanup(self.root)
        self.assertEqual(result["removed"], 1)
        self.assertTrue(rec2.path.exists())
        self.assertFalse(rec.path.exists())

    def test_read_raw_rejects_traversal(self):
        with self.assertRaises(Exception):
            ts.read_raw(self.root, "..%2F..", "x.snap")

    def test_exclude_ips(self):
        clean = ts.set_exclude_ips(self.root, ["192.168.101.5", " 10.0.0.0/24 ", "bad!!", ""])
        self.assertEqual(clean, ["192.168.101.5", "10.0.0.0/24"])
        self.assertEqual(ts.get_exclude_ips(self.root), ["192.168.101.5", "10.0.0.0/24"])
        self.assertTrue(ts.host_excluded(self.root, "192.168.101.5"))    # 精确命中
        self.assertTrue(ts.host_excluded(self.root, "10.0.0.77"))        # CIDR 段命中
        self.assertFalse(ts.host_excluded(self.root, "192.168.1.5"))     # 未命中
        self.assertFalse(ts.host_excluded(self.root, "8800plus"))        # 主机名不参与 IP 匹配
        ts.set_exclude_ips(self.root, [])
        self.assertFalse(ts.host_excluded(self.root, "192.168.101.5"))

    def test_safe_name(self):
        # 连续非法字符合并为单个下划线
        self.assertEqual(ts._safe_name('a/b\\c:d*e?"<>|'), "a_b_c_d_e_")
        self.assertEqual(ts._safe_name(""), "unknown")

    def test_smart_utf8_gbk_fallback(self):
        # 纯 UTF-8 原样返回
        self.assertEqual(ts._smart_utf8("中文abc".encode("utf-8")), "中文abc".encode("utf-8"))
        # 纯 GBK（"哈维尔"）重编码为 UTF-8
        gbk = "哈维尔·瓦尔洪尔".encode("gbk")
        self.assertEqual(ts._smart_utf8(gbk).decode("utf-8"), "哈维尔·瓦尔洪尔")
        # 混合行：UTF-8 中文 + GBK 段共存
        mixed = "目录:".encode("utf-8") + "摄影大师".encode("gbk") + b" /volume1"
        self.assertEqual(ts._smart_utf8(mixed).decode("utf-8"), "目录:摄影大师 /volume1")
        # 非法字节（GBK 首字节配不上的尾字节）替换 U+FFFD，不抛异常
        bad = b"ok \xff\xfe end"
        out = ts._smart_utf8(bad).decode("utf-8")
        self.assertTrue(out.startswith("ok "))
        # GBK 序列不含换行/ESC（行级处理安全性前提）
        for enc in ("gbk", "gb2312"):
            for ch in "哈维尔摄影大师":
                b = ch.encode(enc)
                self.assertNotIn(0x0A, b)
                self.assertNotIn(0x1B, b)

    def test_get_lines_gbk_correction(self):
        rec = ts.Recorder(self.root, "bbbb2222", "hostB")
        rec.write(b"082 " + "摄影大师".encode("gbk") + b" 453\nplain utf8 \xe4\xb8\xad\xe6\x96\x87\n")
        rec.close()
        lines, total = ts.get_lines(self.root, "hostB-bbbb2222", rec.name)
        self.assertEqual(total, 3)  # 尾部空段
        self.assertEqual(lines[0].decode("utf-8"), "082 摄影大师 453")
        self.assertEqual(lines[1].decode("utf-8"), "plain utf8 中文")
        # 搜索也能命中修正后的中文
        res = ts.search(self.root, "hostB-bbbb2222", rec.name, "摄影大师")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["hits"][0], 1)

    def test_get_lines_and_search(self):
        rec = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec.write(b"first line\nERROR something\nsecond\nerror again\nlast \x1b[31mline\x1b[0m")
        rec.close()
        lines, total = ts.get_lines(self.root, "hostA-aaaa1111", rec.name)
        self.assertEqual(total, 5)
        self.assertEqual(lines[1], b"ERROR something")
        res = ts.search(self.root, "hostA-aaaa1111", rec.name, "error")
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["hits"], [2, 4])

    def test_search_literal_phrase_and_regex(self):
        rec = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec.write(b"app_serv INFO a\nINFO b\napp INFO serv c\nserv INFO d\napp serv exact")
        rec.close()
        # 普通查找按文本短语处理，空格不再被拆成 AND 条件。
        res = ts.search(self.root, "hostA-aaaa1111", rec.name, "app serv")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["hits"], [5])
        # 正则：app_.*?INFO
        res2 = ts.search(self.root, "hostA-aaaa1111", rec.name, r"app_\w+ INFO", regex=True)
        self.assertEqual(res2["total"], 1)
        self.assertEqual(res2["hits"], [1])
        # 无效正则抛 ValueError
        with self.assertRaises(ValueError):
            ts.search(self.root, "hostA-aaaa1111", rec.name, "app(", regex=True)

    def test_search_real_total_with_limit(self):
        rec = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec.write(b"\n".join([b"hit"] * 30))
        rec.close()
        res = ts.search(self.root, "hostA-aaaa1111", rec.name, "hit", limit=10)
        self.assertEqual(res["total"], 30)
        self.assertEqual(len(res["hits"]), 10)
        self.assertTrue(res["limited"])

    def test_export_to_writes_clean_text(self):
        rec = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec.write(b"\x1b[31mred\x1b[0m plain\nline2")
        rec.close()
        dest = self.root / "out" / "export.txt"
        written = ts.export_to(self.root, "hostA-aaaa1111", rec.name, str(dest))
        self.assertGreater(written, 0)
        data = dest.read_bytes()
        self.assertIn(b"red plain", data)
        self.assertNotIn(b"\x1b", data)

    def test_export_rejects_relative_path(self):
        rec = ts.Recorder(self.root, "aaaa1111", "hostA")
        rec.write(b"data")
        rec.close()
        with self.assertRaises(ValueError):
            ts.export_to(self.root, "hostA-aaaa1111", rec.name, "relative/path.txt")


if __name__ == "__main__":
    unittest.main()
