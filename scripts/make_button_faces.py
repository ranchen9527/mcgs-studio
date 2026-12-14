"""Generate unlettered PNG faces for a rounded standard button."""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageColor


def face(size, radius, fill, outline):
    width, height = size
    scale = 4
    image = Image.new("RGBA", (width * scale, height * scale))
    ImageDraw.Draw(image).rounded_rectangle(
        (0, 0, image.width - 1, image.height - 1), radius=radius * scale,
        fill=ImageColor.getcolor(fill, "RGBA"), outline=ImageColor.getcolor(outline, "RGBA"), width=scale,
    )
    image = image.resize(size, Image.Resampling.LANCZOS)
    for x in (0, width - 1):
        for y in (0, height - 1):
            image.putpixel((x, y), (0, 0, 0, 0))
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", nargs=2, type=int, required=True, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--radius", type=int, required=True)
    parser.add_argument("--up-fill", required=True)
    parser.add_argument("--down-fill", required=True)
    parser.add_argument("--up-border", required=True)
    parser.add_argument("--down-border", required=True)
    parser.add_argument("--prefix", type=Path, required=True)
    args = parser.parse_args()
    if min(args.size) < 4 or not 2 <= args.radius <= min(args.size) // 2:
        parser.error("圆角半径须为 2 至按钮短边的一半")
    args.prefix.parent.mkdir(parents=True, exist_ok=True)
    for state, fill, border in (("up", args.up_fill, args.up_border),
                                ("down", args.down_fill, args.down_border)):
        face(tuple(args.size), args.radius, fill, border).save(
            args.prefix.with_name(f"{args.prefix.name}-{state}.png"))


if __name__ == "__main__":
    main()
