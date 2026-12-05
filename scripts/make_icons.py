"""アイコン画像を作る（紺地に6艇の色の丸と波線）。"""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "site" / "icons"
COLORS = ["#ffffff", "#222222", "#e03131", "#1c7ed6", "#f2c200", "#2f9e44"]


def icon(size: int) -> Image.Image:
    s = 4  # 縮小前に大きく描いてなめらかにする
    S = size * s
    im = Image.new("RGB", (S, S), "#0b3a6e")
    d = ImageDraw.Draw(im)
    r = S * 0.085
    for i, c in enumerate(COLORS):
        cx = S * (0.27 + 0.23 * (i % 3))
        cy = S * (0.33 + 0.2 * (i // 3))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c, outline="#9fb3c8", width=max(1, S // 200))
    # 波線
    import math
    pts = [(S * x / 100, S * (0.76 + 0.035 * math.sin(x / 100 * 4 * math.pi))) for x in range(10, 91)]
    d.line(pts, fill="#7fb8ff", width=int(S * 0.035), joint="curve")
    return im.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    icon(192).save(OUT / "icon-192.png")
    icon(512).save(OUT / "icon-512.png")
    icon(180).save(OUT / "apple-touch-icon.png")
    print("ok")
