from PyInstaller.archive.readers import CArchiveReader

ORIG = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
FIX  = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client-1407fix-20260823-1748.exe"

ar_o = CArchiveReader(ORIG)
ar_f = CArchiveReader(FIX)

to_o = ar_o.toc
to_f = ar_f.toc

print(f"orig entries={len(to_o)} fix entries={len(to_f)}")

# 比较每个 entry 的元数据
import collections
diffs = 0
only_o = [k for k in to_o if k not in to_f]
only_f = [k for k in to_f if k not in to_o]
print(f"只在原版: {only_o}")
print(f"只在重建: {only_f}")

for name in to_o:
    if name not in to_f:
        continue
    o = to_o[name]
    f = to_f[name]
    # o/f = (offset, csize, usize, flag, typecode)
    if o != f:
        diffs += 1
        if diffs <= 20:
            print(f"DIFF {name!r}: orig={o} fix={f}")
print(f"元数据差异条目数: {diffs}")

# 比较实际解压内容（仅对比非 style.css 的 b/m/z 类型）
print("\n--- 内容逐条对比 (非 style.css) ---")
content_diff = 0
for name in to_o:
    if name not in to_f:
        continue
    if name == 'public\\css\\style.css':
        continue
    try:
        eo = ar_o.extract(name)
        ef = ar_f.extract(name)
    except Exception as ex:
        print(f"  extract异常 {name!r}: {ex}")
        continue
    if eo != ef:
        content_diff += 1
        if content_diff <= 20:
            print(f"CONTENT DIFF {name!r}: orig_len={len(eo)} fix_len={len(ef)} type={to_o[name][4]!r}")
print(f"内容差异(不含style.css): {content_diff}")
