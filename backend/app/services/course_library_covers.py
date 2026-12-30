"""First-scene cover keys and a bounded, static PNG renderer."""

import re
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Lock
from uuid import UUID

import mistune
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import document_digest, one
from app.services.free_course_snapshots import SnapshotError, SnapshotRepository
from app.services.free_scene_availability import read_ready_scene

DEFAULT = {"kind": "default"}
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_SIZE = (320, 180)
_TEMPLATE = "first-scene-png-v2"
_WHITE = "#ffffff"
_INK = "#24365e"
_COLORS = re.compile(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?")
_BOX_PATH = "M 0 0 L 1 0 L 1 1 L 0 1 Z"
_ELLIPSE_PATH = "M 1 0.5 A 0.5 0.5 0 1 1 0 0.5 A 0.5 0.5 0 1 1 1 0.5 Z"
_BLOCK_TAGS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6"}
_HIDDEN_TAGS = {
    "script", "style", "svg", "math", "iframe", "template", "object", "video", "pre", "code",
}
_MARKDOWN = mistune.create_markdown(renderer="ast")
_FONTS = (
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)
_pngs: OrderedDict[str, bytes] = OrderedDict()
_cache_lock = Lock()


@dataclass(frozen=True)
class Element:
    kind: str
    box: tuple[int, int, int, int]
    color: str
    text: str = ""
    font_size: int = 12
    align: str = "left"


@dataclass(frozen=True)
class Cover:
    key: str
    background: str
    elements: tuple[Element, ...]

    def descriptor(self) -> dict[str, str]:
        return {"kind": "first_scene", "key": self.key}


def _cover(binding: list, scene: dict, background: str, elements: list[Element]) -> Cover | None:
    if not elements:
        return None
    try:
        key = document_digest([_TEMPLATE, binding, scene])
    except (ValueError, TypeError):
        return None
    return Cover(key, background, tuple(elements))


def _color(value: object, fallback: str) -> str:
    return value if isinstance(value, str) and _COLORS.fullmatch(value) else fallback


def _visible_lines(value: str) -> str:
    value = re.sub(r"(?:https?://|data:|javascript:)[^\s]+", "", value, flags=re.IGNORECASE)
    return "\n".join(" ".join(line.split()) for line in value.splitlines()).strip()[:360]


class _SlideText(HTMLParser):
    """Extract bounded glyphs and the first block's simple styling, never markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.style: dict[str, str] = {}
        self.hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN_TAGS:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag in _BLOCK_TAGS or tag in {"span", "strong", "b", "em"}:
            for field, value in attrs:
                if field == "style" and value:
                    for declaration in value.split(";"):
                        name, _, rule = declaration.partition(":")
                        self.style.setdefault(name.lower().strip(), rule.strip())

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if self.hidden[-1] == tag:
                self.hidden.pop()
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, value: str) -> None:
        if not self.hidden:
            self.parts.append(value)


def _number(value: object) -> bool:
    return type(value) in (int, float) and abs(value) <= 10_000 and isfinite(value)


def _slide_element(raw: object, scale: float, origin: tuple[float, float]) -> Element | None:
    if not isinstance(raw, dict) or raw.get("type") not in ("text", "shape"):
        return None
    if (raw.get("rotate", 0) != 0 or not all(
        _number(raw.get(name)) for name in ("left", "top", "width", "height")
    )):
        return None
    x, y = raw["left"], raw["top"]
    width, height = raw["width"], raw["height"]
    left, top = origin
    box = (
        round(left + x * scale), round(top + y * scale),
        round(left + (x + width) * scale), round(top + (y + height) * scale),
    )
    if width <= 0 or height <= 0 or box[0] >= box[2] or box[1] >= box[3]:
        return None
    if box[2] <= 0 or box[3] <= 0 or box[0] >= _SIZE[0] or box[1] >= _SIZE[1]:
        return None
    if raw["type"] == "shape":
        path = raw.get("path", _BOX_PATH)
        fill = _color(raw.get("fill"), "")
        if path not in (_BOX_PATH, _ELLIPSE_PATH) or not fill:
            return None
        return Element("ellipse" if path == _ELLIPSE_PATH else "rectangle", box, fill)

    content = raw.get("content")
    if not isinstance(content, str) or len(content) > 16_384:
        return None
    parser = _SlideText()
    try:
        parser.feed(content)
        parser.close()
    except (AssertionError, ValueError):
        return None
    text = _visible_lines("".join(parser.parts))
    if not text:
        return None
    color = _color(parser.style.get("color"), _color(raw.get("defaultColor"), _INK))
    size = re.fullmatch(r"([0-9]{1,3})(?:px|pt)", parser.style.get("font-size", ""))
    font_size = min(36, max(7, round(int(size[1]) * scale))) if size else max(
        7, min(18, round(28 * scale))
    )
    return Element("text", box, color, text, font_size, parser.style.get("text-align", "left"))


def slide_cover(course: UUID, binding: list, scene: object) -> Cover | None:
    if (
        not isinstance(scene, dict)
        or scene.get("stageId") != str(course)
        or scene.get("type") != "slide"
        or scene.get("order") != 1
    ):
        return None
    content = scene.get("content")
    canvas = content.get("canvas") if isinstance(content, dict) else None
    if not isinstance(canvas, dict) or not isinstance(canvas.get("elements"), list):
        return None
    width, ratio = canvas.get("viewportSize", 1000), canvas.get("viewportRatio", 0.5625)
    if (
        not _number(width) or not 100 <= width <= 4000
        or not _number(ratio) or not .25 <= ratio <= 4
    ):
        return None
    height = width * ratio
    scale = min(_SIZE[0] / width, _SIZE[1] / height)
    origin = ((_SIZE[0] - width * scale) / 2, (_SIZE[1] - height * scale) / 2)
    elements = [
        element for raw in canvas["elements"][:48]
        if (element := _slide_element(raw, scale, origin)) is not None
    ]
    background = canvas.get("background")
    color = _WHITE
    if isinstance(background, dict) and background.get("type") == "solid":
        color = _color(background.get("color"), _WHITE)
    return _cover(binding, scene, color, elements)


def _markdown_words(nodes: list[dict]) -> str:
    parts: list[str] = []
    for node in nodes:
        kind = node["type"]
        if kind == "text":
            parts.append(node["raw"])
        elif kind in {
            "paragraph", "heading", "strong", "emphasis", "list", "list_item", "block_text",
        }:
            parts.append(_markdown_words(node.get("children", [])))
        elif kind in {"softbreak", "linebreak"}:
            parts.append(" ")
    return " ".join(parts)


def legacy_cover(binding: list, title: object, scene: dict) -> Cover | None:
    # A legacy presentation has ordered text blocks, with no slide coordinates.
    blocks = []
    for block in scene["blocks"]:
        value = block.get("markdown")
        if block["kind"] == "text" and isinstance(value, str):
            text = _visible_lines(_markdown_words(_MARKDOWN(value[:4096])))
            if text:
                blocks.append(text)
    if not blocks:
        return None
    elements = [Element("text", (24, 63, 296, 157), _INK, "\n".join(blocks)[:360], 13)]
    if isinstance(title, str):
        heading = Element("text", (24, 20, 296, 58), _INK, _visible_lines(title[:120]), 22)
        elements.insert(0, heading)
    return _cover(binding, scene, "#f5f7ff", elements)


async def personal_cover(
    db: AsyncSession, owner: UUID, course: UUID, edition: str | int | None,
    version: str | int | None,
) -> Cover | None:
    binding = ["personal", str(owner), str(course), edition, version]
    if isinstance(edition, int):
        try:
            row = await one(db, """
                SELECT v.plan_id FROM free_courses c
                JOIN free_course_versions v ON v.id=c.head_version_id
                  AND v.user_id=c.user_id AND v.course_id=c.id
                WHERE c.id=:course AND c.user_id=:owner AND v.version=:version
            """, owner=owner, course=course, version=edition)
            if row is None:
                return None
            plan = await SnapshotRepository(db, owner).get_plan(course, row["plan_id"])
            first = plan["scenes"][0]
            scene = await read_ready_scene(
                db, owner, course, version=edition, scene_id=UUID(first["scene_id"]),
            )
            return legacy_cover(binding, first["title"], scene)
        except (SnapshotError, IndexError, KeyError, ValueError, TypeError, AttributeError):
            return None

    if edition in ("om", "om_single"):
        row = await one(db, """
            SELECT CASE WHEN :edition='om' THEN om_classroom->'scenes'->0
                        ELSE om_classroom->'scene' END AS scene
            FROM free_courses WHERE id=:course AND user_id=:owner
        """, owner=owner, course=course, edition=edition)
    else:
        row = await one(db, """
            SELECT id, plan_revision, progress->'scenes'->0 AS scene FROM om_course_jobs
            WHERE course_id=:course AND user_id=:owner AND state IN ('queued','running','failed')
        """, owner=owner, course=course)
        if row is not None:
            binding.extend([str(row["id"]), row["plan_revision"]])
    return slide_cover(course, binding, row["scene"]) if row is not None else None


@lru_cache(maxsize=32)
def _font(size: int, ascii_only: bool) -> ImageFont.ImageFont | ImageFont.FreeTypeFont | None:
    if ascii_only:
        return ImageFont.load_default(size=size)
    for candidate in _FONTS:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return None


def render(cover: Cover) -> bytes:
    with _cache_lock:
        cached = _pngs.get(cover.key)
        if cached is not None:
            _pngs.move_to_end(cover.key)
            return cached
    png = _draw(cover)
    with _cache_lock:
        _pngs[cover.key] = png
        _pngs.move_to_end(cover.key)
        if len(_pngs) > 128:
            _pngs.popitem(last=False)
    return png


def _draw_text(layer: Image.Image, element: Element) -> bool:
    font = _font(element.font_size, element.text.isascii())
    if font is None:
        return False
    draw = ImageDraw.Draw(layer)
    line_height = element.font_size + 2
    y = 0
    for paragraph in element.text.splitlines():
        line = ""
        for char in paragraph:
            if line and draw.textlength(line + char, font=font) > layer.width:
                _text_line(draw, layer.width, element, font, line, y)
                line = ""
                y += line_height
                if y >= layer.height:
                    return True
            line += char
        if line:
            _text_line(draw, layer.width, element, font, line, y)
            y += line_height
        if y >= layer.height:
            break
    return y > 0


def _text_line(
    draw: ImageDraw.ImageDraw, width: int, element: Element,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont, line: str, y: int,
) -> None:
    remaining = max(0, width - draw.textlength(line, font=font))
    x = {"right": remaining, "center": remaining / 2}.get(element.align, 0.0)
    draw.text((x, y), line, font=font, fill=element.color, anchor="lt")


def _draw(cover: Cover) -> bytes:
    """Paint only bounded native geometry and glyphs into a local raster."""
    image = Image.new("RGB", _SIZE, cover.background)
    draw = ImageDraw.Draw(image)
    painted = False
    for element in cover.elements:
        left, top, right, bottom = element.box
        if element.kind == "text":
            # Limit the temporary layer to the visible area; no off-screen allocations.
            width, height = min(right, image.width) - left, min(bottom, image.height) - top
            if width > 2 * image.width or height > 2 * image.height:
                continue
            layer = Image.new("RGBA", (width, height))
            if not _draw_text(layer, element):
                continue
            image.paste(layer, (left, top), layer)
        elif element.kind == "ellipse":
            draw.ellipse((left, top, right - 1, bottom - 1), fill=element.color)
        else:
            draw.rectangle((left, top, right - 1, bottom - 1), fill=element.color)
        painted = True

    if not painted:
        raise ValueError("No first-scene elements could be rendered")
    with BytesIO() as out:
        image.save(out, format="PNG")
        return out.getvalue()
