"""Publish Steve's art from ``art/`` into the site and the game (see docs/assets.md).

``python scripts/build_art.py site|game``, run by ``make css`` / ``make game-css`` (and so by every
deploy). For each slot it looks for ``art/<name>.{png,jpg,jpeg,webp}``, center-crops/resizes it to
the slot's exact size and writes the served file. Outputs are build products (gitignored), like
the built CSS.

- Icons and link-preview images always exist: with no source file a simple placeholder is drawn,
  so browsers and link scrapers never hit a 404.
- Optional art (hero, splashes, logo, team icons, tutorial slides) is only written when its
  source exists, and a generated ``art.gen.css`` (imported by the Tailwind input) switches it on.
  Without it the pages keep their CSS/text rendering and never request the file.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
ART = ROOT / "art"
SITE_PUBLIC = ROOT / "site" / "public"
SITE_GEN_CSS = ROOT / "site" / "src" / "art.gen.css"
GAME_ART = ROOT / "mad_xix" / "web" / "static" / "art"
GAME_GEN_CSS = ROOT / "mad_xix" / "web" / "src" / "art.gen.css"
GAME_URL = "/mad-xix/static/art"

EXTS = (".png", ".jpg", ".jpeg", ".webp")
DEEP = (1, 1, 138)
BLUE = (6, 12, 233)
GOLD = (255, 204, 0)
INK = (7, 7, 12)

SPLASH = (2300, 1000)  # the board's main area (stage minus podiums) is ~2.3:1
TEAMS = ("left", "center", "right")
TUT_SLIDES = ("no-question", "daily-double", "wait", "anyone")  # board.js TUT_SLIDES ids


def source(*names: str) -> Path | None:
    for name in names:
        for ext in EXTS:
            p = ART / f"{name}{ext}"
            if p.is_file():
                return p
    return None


def load(path: Path) -> Image.Image:
    with Image.open(path) as f:
        return ImageOps.exif_transpose(f).convert("RGBA")


def cover(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Scale to fill ``size`` and crop the overflow evenly (keeps the center)."""
    return ImageOps.fit(img, size, Image.Resampling.LANCZOS, centering=(0.5, 0.5))


def contain(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Scale down to fit inside ``size`` keeping the aspect ratio (no crop, keeps alpha)."""
    out = img.copy()
    out.thumbnail(size, Image.Resampling.LANCZOS)
    return out


def flatten(img: Image.Image, bg: tuple[int, int, int]) -> Image.Image:
    base = Image.new("RGB", img.size, bg)
    base.paste(img, mask=img.getchannel("A"))
    return base


def save_jpg(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flatten(img, INK).save(path, "JPEG", quality=84, optimize=True, progressive=True)


def save_png(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)


def placeholder(size: tuple[int, int], text: str, rounded: bool = False) -> Image.Image:
    """Deep-blue card with gold text: stands in until Steve's art lands."""
    w, h = size
    img = Image.new("RGBA", size, DEEP + (255,))
    # soft blue glow from the top
    for i in range(24, 0, -1):
        r = max(w, h) * 0.9 * i / 24
        glow = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(glow).ellipse((w / 2 - r, -r * 0.6, w / 2 + r, r * 0.6), fill=BLUE + (14,))
        img = Image.alpha_composite(img, glow)
    draw = ImageDraw.Draw(img)
    lines = text.split("\n")
    font_px = int(min(h * 0.62 / len(lines), w * 1.5 / max(len(s) for s in lines)))
    font = ImageFont.load_default(size=font_px)
    shadow = max(2, font_px // 18)
    draw.multiline_text(
        (w / 2 + shadow, h / 2 + shadow), text, font=font, fill=(0, 0, 0), anchor="mm",
        align="center", spacing=font_px // 6,
    )  # fmt: skip
    draw.multiline_text(
        (w / 2, h / 2), text, font=font, fill=GOLD, anchor="mm", align="center",
        spacing=font_px // 6,
    )  # fmt: skip
    if rounded:
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=w // 5, fill=255)
        img.putalpha(mask)
    return img


def write_icons(master: Image.Image, out: Path, prefix: str = "") -> None:
    """favicon.ico (16/32/48), icon-192.png, icon-512.png, apple-touch-icon.png (opaque)."""
    sq = cover(master, (512, 512))
    out.mkdir(parents=True, exist_ok=True)
    sq.save(out / f"{prefix}favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    save_png(sq.resize((192, 192), Image.Resampling.LANCZOS), out / f"{prefix}icon-192.png")
    save_png(sq, out / f"{prefix}icon-512.png")
    apple = flatten(sq.resize((180, 180), Image.Resampling.LANCZOS), DEEP)
    apple.save(out / f"{prefix}apple-touch-icon.png", "PNG", optimize=True)


def remove(*paths: Path) -> None:
    for p in paths:
        p.unlink(missing_ok=True)


# ---- site -------------------------------------------------------------------------------------


def build_site() -> list[str]:
    log: list[str] = []

    icon = source("icon")
    master = load(icon) if icon else placeholder((512, 512), "Z", rounded=True)
    write_icons(master, SITE_PUBLIC)
    log.append(f"icon: {icon.name if icon else 'placeholder'}")

    for name, text in (("og", "Z911\nEMPIRE"), ("og-mad-xix", "MAD XIX")):
        src = source(name)
        img = cover(load(src), (1200, 630)) if src else placeholder((1200, 630), text)
        save_jpg(img, SITE_PUBLIC / "img" / f"{name}.jpg")
        log.append(f"{name}: {src.name if src else 'placeholder'}")

    css: list[str] = []
    hero = source("hero")
    hero_out = SITE_PUBLIC / "img" / "hero.jpg"
    if hero:
        save_jpg(cover(load(hero), (2048, 1152)), hero_out)
        css.append(
            "html #hero-art { background: url(/img/hero.jpg) center / cover no-repeat; "
            "border-style: none; }\n"
            "html #hero-art > span { display: none; }\n"
            "@media (max-width: 639px) { html #hero-art { aspect-ratio: 4 / 3; } }"
        )
    else:
        remove(hero_out)
    log.append(f"hero: {hero.name if hero else '- (placeholder box)'}")

    write_css(SITE_GEN_CSS, css)
    return log


# ---- game -------------------------------------------------------------------------------------


def build_game() -> list[str]:
    log: list[str] = []
    if GAME_ART.exists():
        shutil.rmtree(GAME_ART)  # wholly owned by this script: no stale art survives
    GAME_ART.mkdir(parents=True)

    icon = source("mad-xix-icon", "icon")
    master = load(icon) if icon else placeholder((512, 512), "XIX", rounded=True)
    write_icons(master, GAME_ART)
    log.append(f"game icon: {icon.name if icon else 'placeholder'}")

    css: list[str] = []
    u = GAME_URL

    logo = source("mad-xix-logo")
    if logo:
        save_png(contain(load(logo), (1600, 800)), GAME_ART / "logo.png")
        css.append(
            f"html .art-logo {{ display: block; background: url({u}/logo.png) center / contain "
            "no-repeat; }\n"
            "html .logo-text { position: absolute; width: 1px; height: 1px; overflow: hidden; "
            "clip-path: inset(50%); white-space: nowrap; }"
        )

    start = source("board-start")
    if start:
        save_jpg(cover(load(start), (1920, 1080)), GAME_ART / "board-start.jpg")
        css.append(
            "html .start-screen { background: linear-gradient(rgb(0 0 0 / 0.35), "
            f"rgb(0 0 0 / 0.35)), url({u}/board-start.jpg) center / cover no-repeat; }}"
        )

    splashes = (
        ("daily-double", "splash-dd", "html #v-dd"),
        ("double-jeopardy", "splash-double", 'html #v-splash[data-kind="double"]'),
        ("final-jeopardy", "splash-final", 'html #v-splash[data-kind="final"]'),
    )
    for name, out, selector in splashes:
        src = source(name)
        if src:
            save_jpg(cover(load(src), SPLASH), GAME_ART / f"{out}.jpg")
            css.append(f"{selector} {{ background: url({u}/{out}.jpg) center / cover no-repeat; }}")

    # Pregame tutorial slides (16:9, the whole stage): tut-stage is the default for every slide,
    # so it's emitted before the per-slide rules (same specificity, later wins).
    stage = source("tut-stage")
    if stage:
        save_jpg(cover(load(stage), (1920, 1080)), GAME_ART / "tut-stage.jpg")
        css.append(
            f"html #tutorial .tut-slide {{ background: url({u}/tut-stage.jpg) center / cover "
            "no-repeat; }"
        )
    for slide in TUT_SLIDES:
        src = source(f"tut-{slide}")
        if src:
            save_jpg(cover(load(src), (1920, 1080)), GAME_ART / f"tut-{slide}.jpg")
            css.append(
                f'html #tutorial .tut-slide[data-slide="{slide}"] {{ '
                f"background: url({u}/tut-{slide}.jpg) center / cover no-repeat; }}"
            )

    for team in TEAMS:
        src = source(f"team-{team}")
        if src:
            save_png(contain(load(src), (256, 256)), GAME_ART / f"team-{team}.png")
            img = f"url({u}/team-{team}.png)"
            css.append(
                f'html .podium[data-team="{team}"] .podium-name {{ '
                "padding-left: calc(var(--u) * 4); "
                f"background: {img} calc(var(--u) * 0.6) center / calc(var(--u) * 2.8) "
                "no-repeat; }\n"
                f'html button[data-team="{team}"] {{ background-image: {img}, '
                "linear-gradient(180deg, #0a12f0 0%, var(--color-jeopardy-blue) 45%, "
                "#0408b8 100%); "
                "background-repeat: no-repeat; background-position: 1.25rem center, center; "
                "background-size: 3rem, cover; padding-inline: 4.75rem; }"
            )

    found = [
        n
        for n in (
            "mad-xix-logo", "board-start", "daily-double", "double-jeopardy", "final-jeopardy",
            *(f"team-{t}" for t in TEAMS), "tut-stage", *(f"tut-{t}" for t in TUT_SLIDES),
        )
        if source(n)
    ]  # fmt: skip
    log.append(f"game art: {', '.join(found) if found else '- (CSS/text fallbacks)'}")
    write_css(GAME_GEN_CSS, css)
    return log


def write_css(path: Path, rules: list[str]) -> None:
    head = "/* Generated by scripts/build_art.py from art/ (see docs/assets.md). Do not edit. */\n"
    path.write_text(head + "\n".join(rules) + ("\n" if rules else ""))


def main(argv: list[str]) -> int:
    targets = {"site": build_site, "game": build_game}
    if len(argv) != 2 or argv[1] not in targets:
        print("usage: build_art.py site|game", file=sys.stderr)
        return 2
    for line in targets[argv[1]]():
        print(f"  art/{argv[1]}: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
