"""Generate the small labelled evaluation set in eval/dataset/.

Every sample is rendered from a known ground-truth string, so labels are exact.
Categories:
  printed      clean typeset text (serif / sans / monospace)
  handwritten  HANDWRITING-STYLE FONTS (Ink Free, Segoe Print, Segoe Script) with jitter.
               These are a synthetic proxy, NOT real handwriting. For a real HTR benchmark
               add scans from e.g. the IAM Handwriting Database (licence required) using the
               same manifest format.
  mixed        printed form labels + handwriting-style filled-in values on one page
  degraded     printed text with blur, noise, rotation, low contrast and JPEG artefacts

Fonts: uses Windows fonts if present (C:\\Windows\\Fonts), otherwise any path given with
--font-dir. The committed dataset was generated on Windows; re-running elsewhere may pick
different fonts and therefore produce slightly different images (labels are unchanged).
"""
from __future__ import annotations

import argparse
import io
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

HERE = Path(__file__).parent
OUT = HERE / "dataset"

PRINTED = {
    "p01": ("times.ttf", "Invoice No. 2041\nAcme Plumbing Ltd, 12 Harbour Street, Bristol\n"
            "Date: 3 March 2024\nBoiler service and pressure valve replacement\n"
            "Labour 2 hours at 45.00 GBP\nParts: pressure relief valve 38.50 GBP\nTotal due: 128.50 GBP"),
    "p02": ("arial.ttf", "Library Notice\nThe reading room on the second floor will close on\n"
            "Friday 19 April for carpet cleaning. Rare manuscripts\nremain available by appointment "
            "in the archive office.\nPlease return overdue atlases to the front desk."),
    "p03": ("consola.ttf", "Recipe: Lentil and Spinach Soup\n200 g red lentils\n1 onion, finely chopped\n"
            "2 cloves garlic\n1 litre vegetable stock\n100 g fresh spinach\nSimmer for 25 minutes, "
            "then season with cumin."),
}
HANDWRITTEN = {
    "h01": ("Inkfree.ttf", "Dear Margaret,\nThank you for the lovely postcard from Lisbon.\n"
            "The garden is full of tulips this year and\nthe cat has learned to open the shed door.\n"
            "See you at the reunion in June.\nLove, Arthur"),
    "h02": ("segoepr.ttf", "Shopping list\nmilk, eggs, sourdough bread\ntomatoes and basil\n"
            "batteries for the smoke alarm\nbirthday card for Grandma\nbin bags"),
    "h03": ("segoesc.ttf", "Lab notebook 14 May\nSample B7 turned cloudy after centrifuge.\n"
            "Repeat titration tomorrow with fresh buffer.\nAsk Dr Okafor about the spectrometer booking."),
}
MIXED = {
    "m01": [("arial.ttf", "PATIENT INTAKE FORM"), ("arial.ttf", "Name:"), ("Inkfree.ttf", "Joanna Whitfield"),
            ("arial.ttf", "Reason for visit:"), ("Inkfree.ttf", "persistent knee pain after hiking"),
            ("arial.ttf", "Allergies:"), ("Inkfree.ttf", "penicillin")],
    "m02": [("times.ttf", "EXPENSE CLAIM"), ("times.ttf", "Employee:"), ("segoepr.ttf", "Rahul Mehta"),
            ("times.ttf", "Purpose:"), ("segoepr.ttf", "train to Manchester client workshop"),
            ("times.ttf", "Amount:"), ("segoepr.ttf", "86.40")],
    "m03": [("calibri.ttf", "EQUIPMENT LOAN SLIP"), ("calibri.ttf", "Item:"), ("segoesc.ttf", "tripod and telephoto lens"),
            ("calibri.ttf", "Borrower:"), ("segoesc.ttf", "Ines Carvalho"),
            ("calibri.ttf", "Return by:"), ("segoesc.ttf", "28 September")],
}
DEGRADED = {
    "d01": ("times.ttf", "Minutes of the Allotment Committee\nThe committee agreed to replace the water pump\n"
            "before July. Budget approved: 350 GBP.\nPriya will collect three quotes.", "blur_noise"),
    "d02": ("georgia.ttf", "Warranty Certificate\nThis dishwasher is covered for 24 months\nfrom the date "
            "of purchase against defects\nin materials and workmanship.", "rotate_lowcontrast"),
    "d03": ("cour.ttf", "Field report: bridge inspection\nCorrosion found on the eastern bearing.\n"
            "Recommend repainting girders within six months.\nNext inspection scheduled for March.", "jpeg_speckle"),
}
QUERIES = [
    {"q": "boiler pressure valve", "relevant": ["p01"]},
    {"q": "rare manuscripts archive", "relevant": ["p02"]},
    {"q": "lentil soup cumin", "relevant": ["p03"]},
    {"q": "postcard Lisbon tulips", "relevant": ["h01"]},
    {"q": "smoke alarm batteries", "relevant": ["h02"]},
    {"q": "centrifuge titration buffer", "relevant": ["h03"]},
    {"q": "knee pain penicillin", "relevant": ["m01"]},
    {"q": "Manchester workshop expense", "relevant": ["m02"]},
    {"q": "tripod telephoto lens", "relevant": ["m03"]},
    {"q": "water pump allotment", "relevant": ["d01"]},
    {"q": "dishwasher warranty", "relevant": ["d02"]},
    {"q": "bridge corrosion girders", "relevant": ["d03"]},
]


def font(font_dir: Path, name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(font_dir / name), size)


def render_lines(lines, font_dir, jitter=False, width=1400, line_h=70, size=40, seed=0):
    rng = random.Random(seed)
    h = 120 + line_h * len(lines)
    img = Image.new("RGB", (width, h), "white")
    d = ImageDraw.Draw(img)
    y = 60
    for fname, text in lines:
        f = font(font_dir, fname, size + (rng.randint(-3, 3) if jitter else 0))
        x = 70 + (rng.randint(-8, 8) if jitter else 0)
        ink = (rng.randint(10, 40), rng.randint(20, 50), rng.randint(60, 110)) if jitter else (0, 0, 0)
        d.text((x, y + (rng.randint(-5, 5) if jitter else 0)), text, font=f, fill=ink)
        y += line_h
    return img


def degrade(img: Image.Image, mode: str, seed: int) -> Image.Image:
    rng = random.Random(seed)
    if mode == "blur_noise":
        img = img.filter(ImageFilter.GaussianBlur(1.6))
        px = img.load()
        for _ in range(img.width * img.height // 25):
            x, y = rng.randrange(img.width), rng.randrange(img.height)
            v = rng.randint(90, 200)
            px[x, y] = (v, v, v)
    elif mode == "rotate_lowcontrast":
        img = img.rotate(2.5, expand=True, fillcolor="white")
        img = ImageEnhance.Contrast(img).enhance(0.35)
        img = ImageEnhance.Brightness(img).enhance(1.15)
    elif mode == "jpeg_speckle":
        img = img.resize((img.width // 2, img.height // 2)).resize((img.width, img.height))
        px = img.load()
        for _ in range(img.width * img.height // 60):
            x, y = rng.randrange(img.width), rng.randrange(img.height)
            px[x, y] = (0, 0, 0)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=18)
        img = Image.open(io.BytesIO(buf.getvalue())).convert("RGB")
    return img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--font-dir", default="C:/Windows/Fonts")
    args = ap.parse_args()
    fd = Path(args.font_dir)
    OUT.mkdir(exist_ok=True)
    samples = []

    def save(sid, category, img, gt, note, fmt="PNG"):
        ext = "jpg" if fmt == "JPEG" else "png"
        path = OUT / f"{sid}.{ext}"
        img.save(path, fmt, **({"quality": 85} if fmt == "JPEG" else {}))
        (OUT / f"{sid}.gt.txt").write_text(gt + "\n", encoding="utf-8")
        samples.append({"id": sid, "category": category, "file": path.name, "ground_truth": f"{sid}.gt.txt",
                        "notes": note})

    for i, (sid, (f, txt)) in enumerate(PRINTED.items()):
        save(sid, "printed", render_lines([(f, l) for l in txt.split("\n")], fd, seed=i), txt, f"clean, font {f}")
    for i, (sid, (f, txt)) in enumerate(HANDWRITTEN.items()):
        save(sid, "handwritten", render_lines([(f, l) for l in txt.split("\n")], fd, jitter=True, size=44, seed=10 + i),
             txt, f"SYNTHETIC handwriting-style font {f} with jitter - not real handwriting", fmt="JPEG")
    for i, (sid, parts) in enumerate(MIXED.items()):
        # label + handwritten value on one line where applicable
        lines, gt_lines = [], []
        it = iter(parts)
        title = next(it)
        lines.append([title]); gt_lines.append(title[1])
        for label, value in zip(it, it):
            lines.append([label, value]); gt_lines.append(f"{label[1]} {value[1]}")
        img = Image.new("RGB", (1400, 140 + 90 * len(lines)), "white")
        d = ImageDraw.Draw(img)
        rng = random.Random(20 + i)
        y = 60
        for segs in lines:
            x = 70
            for j, (fname, text) in enumerate(segs):
                hand = j == 1
                f = font(fd, fname, 46 if hand else 38)
                d.text((x, y + (rng.randint(-6, 6) if hand else 0)), text, font=f,
                       fill=(20, 30, 120) if hand else (0, 0, 0))
                x += int(d.textlength(text, font=f)) + 30
            if len(segs) == 2:
                d.line((70 + 250, y + 52, 1330, y + 52), fill=(150, 150, 150), width=2)
            y += 90
        save(sid, "mixed", img, "\n".join(gt_lines), "printed labels + handwriting-style values (synthetic)")
    for i, (sid, (f, txt, mode)) in enumerate(DEGRADED.items()):
        img = render_lines([(f, l) for l in txt.split("\n")], fd, seed=30 + i)
        save(sid, "degraded", degrade(img, mode, 30 + i), txt, f"font {f}, degradation={mode}",
             fmt="JPEG" if mode == "jpeg_speckle" else "PNG")

    manifest = {"version": 1, "description": "DocMemory evaluation set (synthetic, exact labels)",
                "samples": samples, "queries": QUERIES}
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"wrote {len(samples)} samples and {len(QUERIES)} queries to {OUT}")


if __name__ == "__main__":
    main()
