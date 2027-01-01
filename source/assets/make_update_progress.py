"""Rebuild the optional native updater artwork (Windows, Edge, Playwright, Pillow).

Run this file only after editing update-progress.html. The checked-in atlas is
used directly at runtime, so no renderer, browser or image library is bundled.
"""

from pathlib import Path
from playwright.sync_api import sync_playwright
from PIL import Image
import io

out = Path(__file__).with_name('update-progress.png')
with sync_playwright() as pw:
    b = pw.chromium.launch(channel='msedge', headless=True, args=['--disable-lcd-text'])
    p = b.new_page(viewport={'width': 480, 'height': 408}, device_scale_factor=2)
    p.goto(out.with_suffix('.html').resolve().as_uri())
    p.add_style_tag(content='#middle,#chip,.copy{visibility:hidden}')
    atlas = Image.new('RGBA', (960, 6448))

    def shot(x=0, y=0, width=480, height=408):
        return Image.open(io.BytesIO(p.screenshot(clip=locals(), omit_background=True)))

    for i in (0, 1):
        p.evaluate('i=>document.body.classList.toggle("light",!!i)', i)
        atlas.paste(shot(), (0, i * 816))
    p.add_style_tag(
        content='#panel{background:none!important;box-shadow:none!important}.art{visibility:hidden}.copy{visibility:visible}'
    )
    for i in (0, 1):
        p.evaluate('i=>document.body.classList.toggle("light",!!i)', i)
        for k in range(8):
            p.evaluate('k=>state(k)', k)
            atlas.paste(shot(48, 185, 384, 144), (0, 1632 + 288 * (8 * i + k)))
    p.add_style_tag(
        content='.copy{visibility:hidden}.art{width:340px;height:142px;left:-48px;top:-32px}'
    )
    for i in range(4):
        p.evaluate(
            """i=>{for (const id of ['middle','chip']){const el=document.getElementById(id);el.style.visibility=(id==='middle')===(i===0)?'visible':'hidden';el.setAttribute('transform','translate(56 29)')}
  if(i>1)document.querySelector('#glyph path').setAttribute('d',i===2?'m-13 0 9 8L13-8':'M-13-9V1h11M-13 1Q-7-9 4-6T14 5Q10 12-3 9')}""",
            i,
        )
        tile = shot(0, 0, 112, 64)
        assert tile.getbbox()[0] > 0
        atlas.paste(tile, (i * 224, 6240))
    for i, clr in enumerate(('#84c0ff', '#146ada', '#ffc685', '#ae550b')):
        p.evaluate(
            """color=>{document.body.innerHTML=`<div style="position:absolute;top:4px;left:4px;width:32px;height:32px;box-shadow:inset 0 0 0 4px ${color};opacity:.25;border-radius:50%"></div>`}""",
            clr,
        )
        atlas.paste(shot(0, 0, 40, 40), (i * 80, 6368))
    atlas.save(out, optimize=True)
    b.close()
    print(out.stat().st_size)
