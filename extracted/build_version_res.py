"""生成标准 VERSIONINFO 资源字节（UTF-16LE 对齐到 32-bit）。

返回完整资源数据（含 VS_VERSION_INFO 头 + VS_FIXEDFILEINFO + StringFileInfo + VarFileInfo）。
参考微软 PE 资源标准结构。
"""


def _u16(s):
    return s.encode("utf-16-le")


def _pad4(b):
    while len(b) % 4:
        b += b"\x00"
    return b


def _string(key, value):
    # 一个 String：WORD wLength(含本长度字段) + WORD wValueLength(=len(value utf16)/2) + WORD wType(1=text)
    #   + Key (utf16 key + \0) + Value (utf16 value + \0) + 4字节对齐
    key_b = _u16(key + "\x00")
    val_b = _u16(value + "\x00")
    wValueLength = len(val_b) // 2
    # 先拼 key（对齐到 4）
    head = struct_pack("<HHH", 0, wValueLength, 1) + key_b
    head = _pad4(head)
    body = head + val_b
    body = _pad4(body)
    wLength = len(body) + 2  # +wLength 字段自身
    return struct_pack("<H", wLength) + body[2:]


def _string_table(entries, lang_codepage="040904B0"):
    inner = b""
    for k, v in entries:
        inner += _string(k, v)
    name = _u16(lang_codepage + "\x00")
    block = name + inner
    block = _pad4(block)
    wLength = len(block) + 2
    return struct_pack("<H", wLength) + block[2:]


def _string_file_info(entries):
    st = _string_table(entries)
    name = _u16("StringFileInfo\x00")
    block = name + st
    block = _pad4(block)
    wLength = len(block) + 2
    return struct_pack("<H", wLength) + block[2:]


def _var_file_info():
    # Var: WORD wLength + WORD wValueLength(=4) + WORD wType(0) + Key "Translation\0" + Value(0409 04B0)
    val = struct_pack("<HH", 0x0409, 0x04B0)
    key = _u16("Translation\x00")
    head = struct_pack("<HHH", 0, 4, 0) + key
    head = _pad4(head)
    body = head + val
    body = _pad4(body)
    wLength = len(body) + 2
    var = struct_pack("<H", wLength) + body[2:]
    name = _u16("VarFileInfo\x00")
    block = name + var
    block = _pad4(block)
    wLength = len(block) + 2
    return struct_pack("<H", wLength) + block[2:]


def _fixed_file_info(file_ver, prod_ver):
    fv_ms = (file_ver[0] << 16) | file_ver[1]
    fv_ls = (file_ver[2] << 16) | file_ver[3]
    pv_ms = (prod_ver[0] << 16) | prod_ver[1]
    pv_ls = (prod_ver[2] << 16) | prod_ver[3]
    return struct_pack(
        "<4sIIIIIIIIIIII",
        struct_pack("<I", 0xFEEF04BD),  # Signature
        0x00010000,                       # StrucVersion
        fv_ms, fv_ls,                     # FileVersion
        pv_ms, pv_ls,                     # ProductVersion
        0x0000003F,                       # FileFlagsMask
        0x00000000,                       # FileFlags
        0x00000004,                       # FileOS = VOS__WINDOWS32
        0x00000001,                       # FileType = VFT_APP
        0x00000000,                       # FileSubtype
        0x00000000,                       # FileDateMS
        0x00000000,                       # FileDateLS
    )


def struct_pack(fmt, *a):
    import struct
    return struct.pack(fmt, *a)


def build(file_ver, prod_ver, entries):
    ff = _fixed_file_info(file_ver, prod_ver)
    sfi = _string_file_info(entries)
    vfi = _var_file_info()
    # VS_VERSION_INFO 头
    key = _u16("VS_VERSION_INFO\x00")
    # 头部 = wLength(占位) + wValueLength(=len(ff)) + wType(0) + key
    # 先拼 value(ff) 对齐
    ff_aligned = _pad4(ff)
    head = struct_pack("<HHH", 0, len(ff), 0) + key
    head = _pad4(head)
    body = head + ff_aligned + sfi + vfi
    body = _pad4(body)
    wLength = len(body) + 2
    return struct_pack("<H", wLength) + body[2:]


if __name__ == "__main__":
    fv = (1, 6, 0, 2026)
    entries = [
        ("CompanyName", "UGREEN"),
        ("FileDescription", "UGREEN NAS SSH Client"),
        ("FileVersion", "1.6.0.20260823"),
        ("InternalName", "ugreen-NAS-SSH-Client"),
        ("LegalCopyright", "Copyright (C) 2026 UGREEN"),
        ("OriginalFilename", "ugreen-NAS-SSH-Client.exe"),
        ("ProductName", "UGREEN NAS SSH Client"),
        ("ProductVersion", "1.6.0.20260823"),
        ("Comments", "v1.6 built 20260823"),
    ]
    data = build(fv, fv, entries)
    open("version_res_v16.bin", "wb").write(data)
    print("wrote version_res_v16.bin len=", len(data))
