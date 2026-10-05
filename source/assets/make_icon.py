from PIL import Image, ImageDraw

src = r"C:\Users\2721\Desktop\NAS-SSH-Client-transfer-2026-08-21\source\assets\niulai_source.png"
out_png = r"C:\Users\2721\Desktop\NAS-SSH-Client-transfer-2026-08-21\source\assets\app-icon.png"
out_ico = r"C:\Users\2721\Desktop\NAS-SSH-Client-transfer-2026-08-21\source\assets\app-icon.ico"


def round_mask(size, radius):
    w, h = size
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    return mask


img = Image.open(src).convert("RGBA")
W, H = img.size

# 截图四周带宣传文字：顶部「牛来/2026动画电影」、左右「猎奇/牛来」
# 先按百分比裁剪掉边缘文字，保留中间角色主体
left_rel = 0.32
right_rel = 0.70
top_rel = 0.35
bottom_rel = 0.88
x1 = int(W * left_rel)
y1 = int(H * top_rel)
x2 = int(W * right_rel)
y2 = int(H * bottom_rel)
cropped = img.crop((x1, y1, x2, y2))
cw, ch = cropped.size

# 取最大内接正方形并缩放
side = min(cw, ch)
left = (cw - side) // 2
top = (ch - side) // 2
square = cropped.crop((left, top, left + side, top + side))

# 图标参数
OUT = 512
PAD = 36
INNER = OUT - 2 * PAD
RADIUS = 80
INNER_RADIUS = 72
BRAND_GREEN = (0, 169, 113, 255)

# 绿色圆角方块底
canvas = Image.new("RGBA", (OUT, OUT), (0, 0, 0, 0))
draw = ImageDraw.Draw(canvas)
draw.rounded_rectangle([0, 0, OUT - 1, OUT - 1], radius=RADIUS, fill=BRAND_GREEN)

# 牛图缩放并裁剪圆角
cow = square.resize((INNER, INNER), Image.Resampling.LANCZOS)
mask = round_mask((INNER, INNER), INNER_RADIUS)
cow_r = Image.new("RGBA", (INNER, INNER), (0, 0, 0, 0))
cow_r.paste(cow, (0, 0), mask)

# 居中合成
canvas.paste(cow_r, (PAD, PAD), cow_r)

# 保存 PNG 预览
canvas.save(out_png, "PNG")

# 保存多尺寸 ICO
# 注意：Pillow 保存 ICO 时只要传 sizes 即可自动缩放；传 append_images 反而会
# 导致只写入第一帧（Pillow 12.x 行为）。
sizes = [16, 24, 32, 48, 64, 128, 256]
canvas.save(out_ico, format="ICO", sizes=[(s, s) for s in sizes])
print("saved", out_png, out_ico)
