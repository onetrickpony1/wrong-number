"""Draw the chat pictures in src/wrong_number/pictures.

Each picture is one emoji from Noto Color Emoji (SIL Open Font License 1.1) on a plain colour.
Run with: uv run --with pillow scripts/make_pictures.py [path to NotoColorEmoji.ttf]
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# (emoji, background): every picture has its own animal and its own colour, so two chats
# never look alike at a glance. No purples.
PICTURES = [
    ("🦊", "#1f6f8b"), ("🐢", "#e0a526"), ("🐙", "#2a9d8f"), ("🦉", "#c8553d"), ("🐝", "#264653"),
    ("🐧", "#f4a261"), ("🦀", "#3a7d44"), ("🐳", "#d9b44a"), ("🦔", "#457b9d"), ("🐸", "#e76f51"),
    ("🦁", "#1d3557"), ("🐼", "#8ab17d"), ("🦜", "#b5838d"), ("🐌", "#0b7a75"), ("🦒", "#5c7cfa"),
    ("🐨", "#ee9b00"), ("🦩", "#005f73"), ("🐞", "#94d2bd"), ("🦦", "#ca6702"), ("🐴", "#4d908e"),
    ("🦋", "#f6bd60"), ("🐻", "#577590"), ("🦈", "#f28482"), ("🐰", "#2b9348"), ("🦕", "#bc4749"),
    ("🐯", "#3d5a80"), ("🦭", "#d4a373"), ("🐮", "#06d6a0"), ("🦘", "#118ab2"), ("🐷", "#6a994e"),
]

LOBBY = ("🛎️", "#3d4b59")  # the lobby: a front-desk bell

SIZE = 256


def main() -> None:
    font_path = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/noto/NotoColorEmoji.ttf"
    font = ImageFont.truetype(font_path, 109)  # the only size this bitmap font has
    out = Path(__file__).resolve().parent.parent / "src" / "wrong_number" / "pictures"
    out.mkdir(exist_ok=True)
    for n, (emoji, colour) in [*enumerate(PICTURES, 1), ("lobby", LOBBY)]:
        glyph = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(glyph).text((80, 80), emoji, font=font, embedded_color=True, anchor="mm")
        glyph = glyph.crop(glyph.getbbox()).resize((150, 150), Image.LANCZOS)
        picture = Image.new("RGB", (SIZE, SIZE), colour)
        picture.paste(glyph, ((SIZE - 150) // 2, (SIZE - 150) // 2), glyph)
        picture.save(out / (f"{n:02}.png" if isinstance(n, int) else f"{n}.png"), optimize=True)
    print(f"{len(PICTURES)} pictures in {out}")


if __name__ == "__main__":
    main()
