"""向现有 exe 注入 VERSIONINFO 资源（仅 PE 资源段，不动 CArchive / main 内核）。

用法：
  python inject_version.py <exe路径> <文件版本主> <次> <修订> <构建>
例如：
  python inject_version.py "ugreen-NAS-SSH-Client.exe" 1 6 0 20260823
"""
import sys
import struct
import ctypes
from ctypes import wintypes

# ---------- Win32 资源 API ----------
k32 = ctypes.windll.kernel32
BeginUpdateResourceW = k32.BeginUpdateResourceW
BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
BeginUpdateResourceW.restype = wintypes.HANDLE

UpdateResourceW = k32.UpdateResourceW
UpdateResourceW.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
    wintypes.WORD, wintypes.LPVOID, wintypes.DWORD,
]
UpdateResourceW.restype = wintypes.BOOL

EndUpdateResourceW = k32.EndUpdateResourceW
EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
EndUpdateResourceW.restype = wintypes.BOOL

RT_VERSION = 16
MAKEINTRESOURCE = lambda x: ctypes.cast(ctypes.c_void_p(x), ctypes.c_void_p)


def pad(data, align=4):
    """按 align 字节补齐（VS 资源字符串按 32-bit word 对齐，UTF-16 已天然 2 字节）"""
    while len(data) % align != 0:
        data += b"\x00"
    return data


def utf16(s):
    return s.encode("utf-16-le")


def fixed_file_info(file_ver, prod_ver):
    # VS_FIXEDFILEINFO: 4s(签名) + 4I + 2H(文件版本) + 2H(产品版本) + 4I(标志) + 4I(系统/类型/子类型/日期)
    # 签名 "VS_FF" = b'\xbd\x04\xef\xfe'  (0xfeef04bd 小端)
    fv_ms = (file_ver[0] << 16) | file_ver[1]
    fv_ls = (file_ver[2] << 16) | file_ver[3]
    pv_ms = (prod_ver[0] << 16) | prod_ver[1]
    pv_ls = (prod_ver[2] << 16) | prod_ver[3]
    sig = 0xFEEF04BD
    struc_ver = 0x00010000  # 1.0
    ff = struct.pack(
        "<4sIIIIIIIIIIII",
        struct.pack("<I", sig),  # Signature
        struc_ver,                # StrucVersion
        fv_ms, fv_ls,            # FileVersion
        pv_ms, pv_ls,            # ProductVersion
        0x0000003F,              # FileFlagsMask
        0x00000000,              # FileFlags
        0x00000004,              # FileOS = VOS__WINDOWS32
        0x00000001,              # FileType = VFT_APP
        0x00000000,              # FileSubtype
        0x00000000,              # FileDateMS
        0x00000000,              # FileDateLS
    )
    return struc_ver, ff


def version_string_table(entries):
    """
    entries: list of (key, value)  -> 生成 VarFileInfo + StringFileInfo
    结构：
      StringFileInfo
        StringTable (lang/codepage: 040904B0)
          String (key, value) ...
      VarFileInfo
        Var (Translation: 0409 04B0)
    """
    # 每个 String: 长度word(含自身) + 对齐到 32-bit 的 utf16(key\0) + utf16(value\0)
    strings = b""
    for k, v in entries:
        ks = utf16(k + "\x00")
        vs = utf16(v + "\x00")
        # 2 字节长度 = len(ks)+len(vs)+2 (长度字段本身)
        slen = len(ks) + len(vs) + 2
        # 对齐到 4 字节
        block = struct.pack("<H", slen) + ks + vs
        block = pad(block, 4)
        strings += block

    # StringTable: 长度 + 对齐 + "040904B0\0" + strings
    tbl_name = utf16("040904B0\x00")
    tbl_block = tbl_name + strings
    tbl_block = pad(tbl_block, 4)
    tbl_len = len(tbl_block) + 2
    string_table = struct.pack("<H", tbl_len) + tbl_block

    # StringFileInfo: 长度 + 对齐 + "StringFileInfo\0" + StringTable
    sfi_block = utf16("StringFileInfo\x00") + string_table
    sfi_block = pad(sfi_block, 4)
    sfi_len = len(sfi_block) + 2
    string_file_info = struct.pack("<H", sfi_len) + sfi_block

    # VarFileInfo: 长度 + 对齐 + "VarFileInfo\0" + Var
    var_data = struct.pack("<HH", 0x0409, 0x04B0)  # lang=0409 en-US, codepage=04B0 UTF-16
    var_block = utf16("Translation\x00") + var_data
    var_block = pad(var_block, 4)
    var_block = struct.pack("<H", len(var_block) + 2) + var_block
    vfi_block = utf16("VarFileInfo\x00") + var_block
    vfi_block = pad(vfi_block, 4)
    vfi_len = len(vfi_block) + 2
    var_file_info = struct.pack("<H", vfi_len) + vfi_block

    return string_file_info + var_file_info


def build_version_resource(file_ver, prod_ver, string_entries):
    struc_ver, ff = fixed_file_info(file_ver, prod_ver)
    # VS_VERSION_INFO 头：长度 + 值长度(=VS_FIXEDFILEINFO 大小=52) + 类型(0=二进制) + "VS_VERSION_INFO\0"
    key = utf16("VS_VERSION_INFO\x00")
    value = ff
    # 头部：wLength(自身2) + wValueLength(52) + wType(0) + key
    # 先拼 value 并 4 字节对齐
    val_aligned = pad(value, 4)
    hdr = struct.pack("<HHH", 0, len(value), 0) + key
    hdr = pad(hdr, 4)
    # 注意：wLength 是整段总长，先算后面
    body = string_file_info = version_string_table(string_entries)
    # 完整：hdr + val_aligned + string_file_info
    # 但 wLength 要包住全部
    # 重新计算：真实结构 = VS_VERSION_INFO 头(含 key) + 对齐 + fixedinfo + 对齐 + stringtable区
    # 标准做法：
    full = struct.pack("<HHH", 0, len(value), 0) + key
    full = pad(full, 4)
    full += val_aligned
    full += version_string_table(string_entries)
    wlen = len(full)
    full = struct.pack("<H", wlen) + full[2:]  # 把 wLength 填进去
    # 最终 4 字节对齐
    full = pad(full, 4)
    return full


def main():
    if len(sys.argv) < 6:
        print("usage: inject_version.py <exe> <maj> <min> <rev> <build>")
        sys.exit(1)
    exe = sys.argv[1]
    fv = (int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]))
    pv = fv

    file_ver_str = "%d.%d.%d.%d" % fv
    # 用日期作为 product version 可读性补充
    date_str = sys.argv[5] if len(sys.argv) > 5 else ""

    entries = [
        ("CompanyName", "UGREEN"),
        ("FileDescription", "UGREEN NAS SSH Client"),
        ("FileVersion", file_ver_str),
        ("InternalName", "ugreen-NAS-SSH-Client"),
        ("LegalCopyright", "Copyright (C) UGREEN"),
        ("OriginalFilename", "ugreen-NAS-SSH-Client.exe"),
        ("ProductName", "UGREEN NAS SSH Client"),
        ("ProductVersion", file_ver_str),
        ("Comments", "v%s built %s" % (file_ver_str, date_str)),
    ]

    res = build_version_resource(fv, pv, entries)

    h = BeginUpdateResourceW(exe, False)
    if not h:
        print("BeginUpdateResource failed, err=", ctypes.GetLastError())
        sys.exit(1)
    ok = UpdateResourceW(
        h,
        MAKEINTRESOURCE(RT_VERSION),
        MAKEINTRESOURCE(1),
        0x0409,  # LANG_ENGLISH
        ctypes.create_string_buffer(res, len(res)),
        len(res),
    )
    if not ok:
        print("UpdateResource failed, err=", ctypes.GetLastError())
        sys.exit(1)
    ok = EndUpdateResourceW(h, False)
    if not ok:
        print("EndUpdateResource failed, err=", ctypes.GetLastError())
        sys.exit(1)
    print("OK: version %s injected into %s" % (file_ver_str, exe))


if __name__ == "__main__":
    main()
