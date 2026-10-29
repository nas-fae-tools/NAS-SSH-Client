"""Draw the terminal app mark and its Windows icon frames without external assets."""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
SIZES = [16, 24, 32, 48, 64, 128, 256]
SVG = '''<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <rect x="16" y="16" width="480" height="480" rx="100" fill="#121c20" stroke="#375d53" stroke-width="10"/>
  <path d="M62 136H450" stroke="#2c4241" stroke-width="8"/>
  <g fill="#68b58a"><circle cx="80" cy="90" r="9"/><circle cx="112" cy="90" r="9"/><circle cx="144" cy="90" r="9"/></g>
  <path d="M142 210L230 274L142 338" fill="none" stroke="#79f2a9" stroke-width="42" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M290 338H380" stroke="#f1fff6" stroke-width="36" stroke-linecap="round"/>
</svg>
'''

def terminal_mark(size=512):
    scale = 4
    canvas = Image.new('RGBA', (512 * scale, 512 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    box = lambda values: tuple(round(value * scale) for value in values)
    draw.rounded_rectangle(box((11, 11, 501, 501)), radius=105 * scale, fill='#375d53')
    draw.rounded_rectangle(box((21, 21, 491, 491)), radius=95 * scale, fill='#121c20')
    draw.line(box((62, 136, 450, 136)), fill='#2c4241', width=8 * scale)
    for x in (80, 112, 144):
        draw.ellipse(box((x - 9, 81, x + 9, 99)), fill='#68b58a')
    points = [(142, 210), (230, 274), (142, 338)]
    draw.line([box(point) for point in points], fill='#79f2a9', width=42 * scale, joint='curve')
    for x, y in points:
        draw.ellipse(box((x - 21, y - 21, x + 21, y + 21)), fill='#79f2a9')
    draw.line(box((290, 338, 380, 338)), fill='#f1fff6', width=36 * scale)
    for x in (290, 380):
        draw.ellipse(box((x - 18, 320, x + 18, 356)), fill='#f1fff6')
    return canvas.resize((size, size), Image.Resampling.LANCZOS)

def main():
    mark = terminal_mark()
    mark.save(ROOT / 'app-icon.png')
    mark.save(ROOT / 'app-icon.ico', format='ICO', sizes=[(size, size) for size in SIZES])
    (ROOT / 'app-icon.svg').write_text(SVG, encoding='utf-8')
    with Image.open(ROOT / 'app-icon.ico') as icon:
        assert icon.ico.sizes() == {(size, size) for size in SIZES}
        for size in SIZES:
            frame = icon.ico.getimage((size, size)).convert('RGBA')
            assert frame.getpixel((0, 0))[3] == 0
            assert frame.getbbox() is not None
    print('Terminal PNG/SVG and seven ICO sizes written to', ROOT)

if __name__ == '__main__':
    main()
