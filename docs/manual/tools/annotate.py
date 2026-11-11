#!/usr/bin/env python3
"""Add numbered callouts and a DEMO badge to the sanitized screenshots."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DOCS = Path(__file__).resolve().parents[1]
RAW = DOCS / "out/screenshots/raw"
LAYOUT = DOCS / "out/screenshots/layout.json"
TARGET = Path(__file__).resolve().parents[3] / "docs/images/manual/screenshots"
MANIFEST = TARGET.parent / "manifest.json"
TARGET_WIDTH = 1800
FONT_PATH = "/System/Library/Fonts/Hiragino Sans GB.ttc"
GOLD = "#c99a3d"
INK = "#132a20"
WHITE = "#ffffff"
BADGE_FILL = (10, 20, 16, 205)


def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def main() -> int:
    TARGET.mkdir(parents=True, exist_ok=True)
    layout = json.loads(LAYOUT.read_text(encoding="utf-8"))
    manifest = []
    for item in layout:
        raw = DOCS / "out/screenshots" / item["raw"]
        image = Image.open(raw).convert("RGB")
        ratio = TARGET_WIDTH / image.width
        image = image.resize((TARGET_WIDTH, round(image.height * ratio)), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(image)
        width, height = image.size
        # Rectangles use normalized positions, so the capture and the annotation
        # cannot drift apart when the console gains another field.
        for box in item["boxes"]:
            x, y = box["x"] * width, box["y"] * height
            w, h = box["w"] * width, box["h"] * height
            draw.rounded_rectangle([x, y, x + w, y + h], radius=10, outline=GOLD, width=5)
            radius = 17
            # Put the number in the margin beside the box, aligned with its top edge,
            # so it never covers a label or the first characters of a value. Tiny
            # controls (tabs, badges, icon buttons) get the number above them instead.
            if w < width * 0.08 and h < height * 0.09 and y > radius * 2 + 10:
                cx, cy = x + w / 2, y - radius - 14
            else:
                cx = x - radius - 8 if x >= radius * 2 + 12 else x + radius + 8
                cy = min(height - radius - 2, y + radius + 1)
            draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=GOLD, outline=INK, width=2)
            text = str(box["index"])
            bbox = draw.textbbox((0, 0), text, font=font(22))
            draw.text((cx - (bbox[2] - bbox[0]) / 2, cy - (bbox[3] - bbox[1]) / 2 - 2), text, font=font(22), fill=INK)
        label = "DEMO · 虚构演示数据"
        label_font = font(24)
        box = draw.textbbox((0, 0), label, font=label_font)
        tw, th = box[2] - box[0], box[3] - box[1]
        pad = 12
        draw.rounded_rectangle([width - tw - pad * 2 - 26, height - th - pad * 2 - 26,
                                width - 20, height - 20], radius=8, fill=BADGE_FILL)
        draw.text((width - tw - pad - 26, height - th - pad - 30), label, font=label_font, fill=WHITE)
        output = TARGET / f"{item['id']}.jpg"
        image.save(output, "JPEG", quality=89, optimize=True, progressive=True)
        manifest.append({
            "id": item["id"],
            "file": f"screenshots/{output.name}",
            "width": width,
            "height": height,
            "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "source": "Synthetic demo console (fictional data)",
            "alt_zh": item["alt_zh"],
            "alt_en": item["alt_en"],
            "callouts": len(item["boxes"]),
        })
    existing = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    existing["screenshots"] = manifest
    MANIFEST.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "annotated", "count": len(manifest), "output": str(TARGET)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
