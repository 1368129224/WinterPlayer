import argparse
import io
from pathlib import Path

import resvg_py  # pyright: ignore[reportMissingImports]
from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description='从统一图形生成安卓图标与电视横幅；需要 Pillow 和 resvg-py。')
parser.add_argument('--output', type=Path, default=root)
options = parser.parse_args()
output = options.output
source = (root / 'scripts/brand_icon.svg').read_text(encoding='utf-8')

def render(svg):
    png = resvg_py.svg_to_bytes(svg_string=svg, width=1024, height=1024)
    return Image.open(io.BytesIO(bytes(png))).convert('RGBA')

foreground = render(source)
silhouette = render(source.replace(' filter="url(#shadow)"', ''))

def background(size=1024):
    top = (12, 34, 60)
    bottom = (30, 110, 168)
    strip = Image.new('RGB', (1, size))
    for y in range(size):
        t = y / (size - 1)
        strip.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)))
    canvas = strip.resize((size, size), Image.Resampling.BILINEAR).convert('RGBA')
    glow = Image.new('L', (128, 128))
    for y in range(128):
        for x in range(128):
            distance = ((x - 42) ** 2 + (y - 30) ** 2) ** 0.5 / 128
            glow.putpixel((x, y), max(0, round(72 * max(0.0, 1 - distance * 1.7))))
    light = Image.new('RGBA', (size, size), (255, 255, 255, 0))  # pyright: ignore[reportArgumentType]
    light.putalpha(glow.resize((size, size), Image.Resampling.BICUBIC))
    canvas.alpha_composite(light)
    return canvas

icon = background()
icon.alpha_composite(foreground)
rounded = icon.copy()
corners = Image.new('L', (1024, 1024), 0)
ImageDraw.Draw(corners).rounded_rectangle((0, 0, 1023, 1023), radius=236, fill=255)
rounded.putalpha(corners)
icon = icon.convert('RGB')
adaptive = Image.new('RGBA', (1536, 1536))
adaptive.paste(foreground, (256, 256))
monochrome = Image.new('RGBA', (1536, 1536))
monochrome.paste(silhouette, (256, 256))

def save(image, name):
    destination = output / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination)

for density, scale in [('mdpi', 1), ('hdpi', 1.5), ('xhdpi', 2), ('xxhdpi', 3), ('xxxhdpi', 4)]:
    legacy = round(48 * scale)
    layer = round(108 * scale)
    save(rounded.resize((legacy, legacy), Image.Resampling.LANCZOS),
         f'android/app/src/main/res/mipmap-{density}/ic_launcher.png')
    save(adaptive.resize((layer, layer), Image.Resampling.LANCZOS),
         f'android/app/src/main/res/mipmap-{density}/ic_launcher_foreground.png')
    save(monochrome.resize((layer, layer), Image.Resampling.LANCZOS),
         f'android/app/src/main/res/mipmap-{density}/ic_launcher_monochrome.png')
banner = Image.new('RGB', (640, 360), '#E8F1FA')  # pyright: ignore[reportArgumentType]
badge = rounded.resize((220, 220), Image.Resampling.LANCZOS)
banner.paste(badge, (210, 70), badge)
save(banner, 'android/app/src/main/res/drawable-xhdpi/tv_banner.png')
