"""给图片加坐标网格，读坐标用。用法：python kit/grid.py inputs/ref.png work/grid.png [--step 32] [--box 左,上,右,下] [--scale 2]"""
import argparse

from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("output")
    parser.add_argument("--step", type=int, default=32)
    parser.add_argument("--box", default="")
    parser.add_argument("--scale", type=float, default=1)
    args = parser.parse_args()
    with Image.open(args.image) as opened:
        source = opened.convert("RGBA")
    box = [int(value) for value in args.box.split(",")] if args.box else [0, 0, *source.size]
    base = Image.new("RGB", (box[2] - box[0], box[3] - box[1]), "#ffffff")
    crop = source.crop(box)
    base.paste(crop, (0, 0), crop)
    base = base.resize((round(base.width * args.scale), round(base.height * args.scale)), Image.LANCZOS)
    draw, font = ImageDraw.Draw(base, "RGBA"), ImageFont.truetype(FONT, 13)
    for x in range(-(-box[0] // args.step) * args.step, box[2], args.step):
        at = (x - box[0]) * args.scale
        draw.line([(at, 0), (at, base.height)], fill=(255, 0, 80, 110))
        draw.text((at + 2, 2), str(x), fill=(255, 0, 80, 255), font=font)
    for y in range(-(-box[1] // args.step) * args.step, box[3], args.step):
        at = (y - box[1]) * args.scale
        draw.line([(0, at), (base.width, at)], fill=(0, 120, 255, 110))
        draw.text((2, at + 2), str(y), fill=(0, 90, 255, 255), font=font)
    base.save(args.output)
