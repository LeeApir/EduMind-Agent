"""Recompute the native widget manifest before admitting a private scene."""

import base64
import hashlib
import json
import re
from html.parser import HTMLParser
from typing import Any

from app.services.free_course_snapshots import SnapshotError

_DIAGRAM_EXTERNAL_CSS = re.compile(r"@import|url\(\s*(?!['\"]?#)", re.IGNORECASE)


def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(items)) != len(items):
        raise ValueError
    return dict(items)


class Manifest(HTMLParser):
    def __init__(self, *, game: bool, standalone_diagram: bool) -> None:
        super().__init__()
        self.game = game
        self.standalone_diagram = standalone_diagram
        self.in_style = False
        self.surface = False
        self.messages = False
        self.ids: set[str] = set()
        self.targets: set[str] = set()
        self.events: set[str] = set()
        self.config: Any = None
        self.in_config = False
        self.in_script = False
        self.interactive = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        if len(fields) != len(attrs) or tag in {
            "base",
            "link",
            "iframe",
            "frame",
            "object",
            "embed",
            "portal",
            "fencedframe",
            "form",
            "template",
        }:
            raise ValueError
        if self.game and (
            tag in {"a", "area", "audio", "video", "track", "source"}
            or {"ping", "formaction", "action"}.intersection(fields)
        ):
            raise ValueError
        if "http-equiv" in fields or "src" in fields or "srcset" in fields:
            raise ValueError
        if self.standalone_diagram:
            self.surface |= tag in ("svg", "canvas")
            self.in_style = tag == "style"
            if (
                {"ping", "formaction", "action"}.intersection(fields)
                or _DIAGRAM_EXTERNAL_CSS.search(fields.get("style") or "")
            ):
                raise ValueError
        for key, value in attrs:
            if key in ("href", "xlink:href") and not (value or "").startswith("#"):
                raise ValueError
            if re.fullmatch("on[a-z]+", key) and value and value.strip():
                self.events.add(base64.b64encode(hashlib.sha256(value.encode()).digest()).decode())
                self.interactive = True
        name = fields.get("id")
        if name is not None:
            if name in self.ids:
                raise ValueError
            self.ids.add(name)
            if tag not in {"meta", "script", "style"} and re.fullmatch(
                "[a-zA-Z][a-zA-Z0-9_-]{0,63}", name
            ):
                self.targets.add(name)
        if tag == "script":
            self.in_script = fields.get("type", "") in (
                "",
                "text/javascript",
                "application/javascript",
                "module",
            )
            if self.standalone_diagram and (fields.get("type") or "").strip().lower() in {
                "importmap", "speculationrules",
            }:
                raise ValueError
            self.in_config = not self.standalone_diagram and name == "widget-config"
            if self.in_config and fields.get("type") != "application/json":
                raise ValueError

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self.in_style = False
        if tag == "script":
            self.in_script = False
            self.in_config = False

    def handle_data(self, data: str) -> None:
        if self.in_style and _DIAGRAM_EXTERNAL_CSS.search(data):
            raise ValueError
        if self.in_config:
            self.config = json.loads(data, object_pairs_hook=unique)
        elif self.in_script:
            if (self.standalone_diagram and data.strip()) or re.search(
                r"addEventListener|\.on\w+\s*=", data,
            ):
                self.interactive = True
            if re.search(r"""\bonmessage\s*=|addEventListener\s*\(\s*['"]message['"]""", data):
                self.messages = True


def check_native_widget(data: dict[str, Any]) -> None:
    source = data["html"]
    game = data["messageProfile"] in ("game-v1", "three-v1", "skill-v1")
    standalone = data["messageProfile"] == "diagram-v1" and data["config"] is None
    manifest = Manifest(game=game, standalone_diagram=standalone)
    try:
        manifest.feed(source.replace("\r\n", "\n").replace("\r", "\n"))
        manifest.close()
        config = manifest.config
        if standalone:
            if (
                not manifest.surface
                or not re.search(r"<html[\s>]", source, re.IGNORECASE)
                or not re.search(r"</html\s*>\s*$", source, re.IGNORECASE)
            ):
                raise ValueError
        elif not isinstance(config, dict):
            raise ValueError
        elif game:
            if not manifest.messages or not manifest.targets:
                raise ValueError
            _check_game_config(config)
            if data["messageProfile"] == "skill-v1":
                steps = config["steps"]
                if (
                    len({step["id"] for step in steps}) != len(steps)
                    or not {
                        "feedback-panel",
                        "state-panel",
                        "progress-display",
                        "success-criteria",
                        "reset-btn",
                    }.issubset(manifest.targets)
                    or any(step["id"] + "-control" not in manifest.targets for step in steps)
                ):
                    raise ValueError
            if data["messageProfile"] == "three-v1" and len(
                {item["id"] for item in config["objects"]}
            ) != len(config["objects"]):
                raise ValueError
        else:
            config.setdefault("type", "diagram")
            for node in config["nodes"]:
                node.setdefault("icon", "")
                node.setdefault("details", "")
            for edge in config["edges"]:
                edge.setdefault("label", "")
            if any("node-" + node["id"] not in manifest.targets for node in config["nodes"]):
                raise ValueError
        if (
            hashlib.sha256(source.encode()).hexdigest() != data["sha256"]
            or config != data["config"]
            or manifest.targets != set(data["targets"])
            or manifest.events != set(data["eventHashes"])
            or not manifest.interactive
        ):
            raise ValueError
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError, AssertionError):
        raise SnapshotError("INVALID_OM_CLASSROOM") from None


def _check_game_config(config: dict[str, Any]) -> None:
    if (
        len(json.dumps(config, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
        > 32768
    ):
        raise ValueError
    achievements = config.get("achievements", [])
    if len({item["id"] for item in achievements}) != len(achievements):
        raise ValueError
    pending = [(config, 0)]
    for value, depth in pending:
        if len(pending) > 1024 or depth > 8 or (isinstance(value, str) and len(value) > 2000):
            raise ValueError
        if isinstance(value, dict):
            if {"__proto__", "prototype", "constructor"}.intersection(value):
                raise ValueError
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
