"""纯标准库 CArchive 提取器（不依赖 PyInstaller）。
仅用于读取/校验，不写。格式依据 PyInstaller 6.x CArchive：
- 文件末尾 88 字节 cookie: !8sIIII64s = magic, archive_length, toc_offset(abs), toc_length, pyvers, pylib_name
- TOC 位于 cookie 之前 toc_length 字节；每个 entry:
    header 18 字节: !IIIIBc = (entry_length, data_offset, comp_len, uncomp_len, flag, typecode)
    name: 长度 = entry_length - 18, 含 null 结尾, 16 字节对齐(整体 entry_length 是 16 倍数)
- data_offset 相对 CArchive 起点(= bootloader 之后)
- entry 的 data 是 zlib 压缩(comp_len) 或 裸(typecode 决定)；我们用 zlib 解，失败则裸。
"""
import struct, zlib, os

class LiteCArchive:
    def __init__(self, path):
        self.data = open(path, "rb").read()
        self.filelen = len(self.data)
        cookie = self.data[-88:]
        (self.magic, self.alen, self.toc_abs, self.toc_len,
         self.pyvers, self.pylib) = struct.unpack("!8sIIII64s", cookie)
        print(f"[DBG] cookie: magic={self.magic!r} alen={self.alen} toc_abs={self.toc_abs:#x} toc_len={self.toc_len} pyvers={self.pyvers} pylib={self.pylib!r}")
        # bootloader 起点 = 文件总长度 - archive_length
        self.archive_start = self.filelen - self.alen
        # TOC 在 archive 内 data 区末尾、cookie 之前：起点 = archive_start + (alen - 88 - toc_len)
        self.toc_start = self.archive_start + (self.alen - 88 - self.toc_len)
        self.toc = {}  # name -> (data_offset, comp_len, uncomp_len, flag, typecode)
        self._parse_toc()

    def _parse_toc(self):
        p = self.toc_start
        end = self.toc_start + self.toc_len
        print(f"[DBG] toc_start={p:#x} toc_len={self.toc_len} archive_start={self.archive_start:#x}")
        count = 0
        while p < end:
            if count < 3:
                print(f"[DBG] p={p:#x} bytes={self.data[p:p+30].hex()}")
            entry_len, data_off, comp_len, uncomp_len, flag, tc = struct.unpack(
                "!IIIIBc", self.data[p:p+18])
            if count < 3:
                print(f"[DBG] entry_len={entry_len} data_off={data_off} comp_len={comp_len} ulen={uncomp_len} flag={flag} tc={tc!r}")
            if entry_len < 18 or entry_len > 4096:
                print(f"[DBG] BAD entry_len={entry_len} at p={p:#x}, stop")
                break
            name_field = self.data[p+18:p+entry_len]
            z = name_field.find(b"\x00")
            name = name_field[:z].decode("utf-8", "replace")
            self.toc[name] = (data_off, comp_len, uncomp_len, flag, tc.decode("ascii", "replace"))
            p += entry_len
            count += 1

    def extract(self, name):
        if name not in self.toc:
            raise KeyError(name)
        data_off, comp_len, uncomp_len, flag, tc = self.toc[name]
        abs_off = self.archive_start + data_off
        raw = self.data[abs_off:abs_off+comp_len]
        try:
            return zlib.decompress(raw)
        except Exception:
            return raw

if __name__ == "__main__":
    exe = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
    ar = LiteCArchive(exe)
    print("entries:", len(ar.toc))
    js_entries = [n for n in ar.toc if "app.js" in n or n.endswith(".js")]
    print("js-like entries:", js_entries[:20])
    name = js_entries[0] if js_entries else "public/js/app.js"
    raw = ar.extract(name).decode("utf-8", "replace")
    print("app.js len:", len(raw))
    i = raw.find("function computeGeometry")
    print("computeGeometry at", i)
    print(raw[i:i+750])
    print("---- checks ----")
    print("ny = startY:", ("ny = startY" in raw) or ("ny=startY" in raw))
    print("nh = startOH - dy:", "nh = startOH - dy" in raw)
    print("nh = startOH + dy:", "nh = startOH + dy" in raw)
