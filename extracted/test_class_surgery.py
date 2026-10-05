"""验证：能否对 exe CArchive 顶层 main 条目（zlib(marshal(module)))做类级手术。"""
import sys, types, marshal, zlib
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader

SOURCE = r"C:/Users/2721/Desktop/workbuddy/NAS-SSH-Client-dev-kit/source/main.py"
EXE = r"C:/Users/2721/Desktop/workbuddy/ugreen-NAS-SSH-Client.exe"

# 1) 编译新 main.py，提取新 WindowApi
new_main_code = compile(open(SOURCE, encoding="utf-8").read(), "main.py", "exec")
def find_class(code, name):
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            if c.co_name == name: return c
            r = find_class(c, name)
            if r: return r
    return None
new_wapi = find_class(new_main_code, "WindowApi")
print("新 WindowApi 找到:", new_wapi is not None, "方法数:", len([x for x in new_wapi.co_consts if isinstance(x, types.CodeType)]))
new_methods = sorted(x.co_name for x in new_wapi.co_consts if isinstance(x, types.CodeType))
print("新方法集:", new_methods)
assert "window_start_drag" in new_methods, "新方法未编译进 WindowApi"

# 2) 提取 exe 的 main 条目（decompressed），解 marshal
ar = CArchiveReader(EXE)
old_raw = ar.extract("main")  # 已解压
old_module = marshal.loads(old_raw)
old_wapi = find_class(old_module, "WindowApi")
old_methods = sorted(x.co_name for x in old_wapi.co_consts if isinstance(x, types.CodeType))
print("旧方法集:", old_methods)
assert "window_start_drag" not in old_methods

# 3) 类级手术：在旧模块的 co_consts 中找到旧 WindowApi 的位置，用新 WindowApi 替换
def find_class_index(code, name):
    """返回 name 类在 code.co_consts 中的索引（顶层直系），找不到返回 -1"""
    for i, c in enumerate(code.co_consts):
        if isinstance(c, types.CodeType) and c.co_name == name:
            return i
    return -1

idx = find_class_index(old_module, "WindowApi")
print("WindowApi 在 co_consts 索引:", idx)
assert idx >= 0

old_consts = list(old_module.co_consts)
old_consts[idx] = new_wapi
new_module_code = old_module.replace(co_consts=tuple(old_consts))
print("新 module 编译回 marshal 长度:", len(marshal.dumps(new_module_code)))

# 4) 验证：再解一次，确认 WindowApi 有新方法
v_wapi = find_class(new_module_code, "WindowApi")
v_methods = sorted(x.co_name for x in v_wapi.co_consts if isinstance(x, types.CodeType))
print("验证新方法集:", v_methods)
assert "window_start_drag" in v_methods
print("\n✅ 类级手术验证通过")
