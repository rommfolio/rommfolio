"""Build the GitHub social preview from the reviewed README grid, without a display."""

from pathlib import Path

import cairo

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / ".github/images"


def place(context, path, x, center_y, width):
    image = cairo.ImageSurface.create_from_png(str(path))
    scale = width / image.get_width()
    context.save()
    context.translate(x, center_y - image.get_height() * scale / 2)
    context.scale(scale, scale)
    context.set_source_surface(image)
    # Sample the full source area per pixel so fine UI strokes survive reduction.
    context.get_source().set_filter(cairo.FILTER_BEST)
    context.paint()
    context.restore()


def main():
    card = cairo.ImageSurface(cairo.FORMAT_RGB24, 1280, 640)
    context = cairo.Context(card)
    context.set_source_rgb(16 / 255, 28 / 255, 50 / 255)
    context.paint()
    place(context, ROOT / "data/icons/io.github.rommfolio.rommfolio.png", 50, 192, 128)
    place(context, IMAGES / "grid.png", 462, 320, 752)

    context.set_source_rgb(1, 1, 1)
    context.select_font_face("DejaVu Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    context.set_font_size(64)
    context.move_to(56, 326)
    context.show_text("Rommfolio")

    context.set_source_rgb(170 / 255, 205 / 255, 245 / 255)
    context.select_font_face("DejaVu Sans")
    context.set_font_size(28)
    for index, line in enumerate(("The missing link", "between RomM and", "your Linux desktop.")):
        context.move_to(60, 388 + 35 * index)
        context.show_text(line)
    card.write_to_png(str(IMAGES / "social.png"))


if __name__ == "__main__":
    main()
