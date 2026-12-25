"""Generate crisp dark-slate & glowing-amber icon assets for 风暴之城-总督之手."""
from __future__ import annotations

import pathlib
from PIL import Image, ImageDraw


def main() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark slate background
    draw.rounded_rectangle([12, 12, 244, 244], radius=48, fill=(15, 18, 24, 255), outline=(245, 158, 11, 255), width=8)
    # Inner subtle ring
    draw.rounded_rectangle([24, 24, 232, 232], radius=38, outline=(56, 189, 248, 80), width=2)

    # Stylized crown / brazier base (slate-gold)
    crown = [
        (56, 186),
        (68, 126),
        (98, 150),
        (128, 92),
        (158, 150),
        (188, 126),
        (200, 186),
    ]
    draw.polygon(crown, fill=(217, 119, 6, 255), outline=(251, 191, 36, 255))
    draw.rounded_rectangle([54, 184, 202, 206], radius=6, fill=(251, 191, 36, 255))

    # Central hearth flame
    flame_outer = [
        (128, 42),
        (156, 84),
        (146, 116),
        (128, 126),
        (110, 116),
        (100, 84),
    ]
    draw.polygon(flame_outer, fill=(245, 158, 11, 255))
    flame_inner = [
        (128, 62),
        (142, 90),
        (128, 114),
        (114, 90),
    ]
    draw.polygon(flame_inner, fill=(254, 240, 138, 255))

    png_path = assets / "app_icon.png"
    ico_path = assets / "app_icon.ico"
    img.save(png_path, format="PNG")
    img.save(ico_path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    main()
