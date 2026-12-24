"""Generate a clean, minimalist corporate RecallDesk icon (.png and .ico)."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


from doc_finder.paths import get_assets_dir

ASSETS_DIR = get_assets_dir()
ICON_PNG_PATH = ASSETS_DIR / "recalldesk_v2.png"
ICON_ICO_PATH = ASSETS_DIR / "recalldesk_v2.ico"


def generate_app_icons(assets_dir: Path = ASSETS_DIR) -> tuple[Path, Path]:
    """Render a 4x supersampled corporate geometric emblem (16..256px)."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    png_path = assets_dir / "recalldesk_v2.png"
    ico_path = assets_dir / "recalldesk_v2.ico"

    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer dark corporate obsidian-navy squircle
    m = 56
    draw.rounded_rectangle([m, m, size - m, size - m], radius=220, fill=(12, 20, 38, 255))

    # Subtle metallic inner hairline border
    draw.rounded_rectangle(
        [m + 10, m + 10, size - m - 10, size - m - 10],
        radius=210,
        outline=(71, 85, 105, 140),
        width=8,
    )

    # Subtle corporate sapphire top-left ambient glow bar (geometric accent)
    draw.rounded_rectangle([190, 210, 834, 244], radius=17, fill=(37, 99, 235, 255))

    # Minimalist layered archive/folio monoliths (3 clean precision bars + geometric "R" spine)
    # Left vertical spine (corporate platinum)
    draw.rounded_rectangle([240, 310, 336, 790], radius=24, fill=(241, 245, 249, 255))

    # Upper bowl / arch of geometric R (precision corporate blue -> ice)
    draw.rounded_rectangle([372, 310, 760, 404], radius=24, fill=(241, 245, 249, 255))
    draw.rounded_rectangle([666, 310, 760, 560], radius=24, fill=(241, 245, 249, 255))
    draw.rounded_rectangle([372, 476, 760, 566], radius=24, fill=(241, 245, 249, 255))

    # Clean diagonal leg + precision sapphire accent node
    draw.polygon(
        [(460, 566), (575, 566), (784, 790), (664, 790)],
        fill=(56, 189, 248, 255),
    )

    # Subtle bottom precision rule
    draw.rounded_rectangle([240, 826, 480, 846], radius=10, fill=(100, 116, 139, 180))

    final_png = img.resize((256, 256), Image.Resampling.LANCZOS)
    final_png.save(png_path, format="PNG")
    final_png.save(
        ico_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return png_path, ico_path


if __name__ == "__main__":
    p, i = generate_app_icons()
    print(f"Generated corporate icons: {p} and {i}")
