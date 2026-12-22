"""Recompute the native widget manifest before admitting a private scene."""

import base64
import hashlib
import json
import re
from html.parser import HTMLParser
from typing import Any

from app.services.free_course_snapshots import SnapshotError


def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(items)) != len(items):
        raise ValueError
    return dict(items)


class Manifest(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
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
        if "http-equiv" in fields or "src" in fields or "srcset" in fields:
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
            self.in_config = name == "widget-config"
            if self.in_config and fields.get("type") != "application/json":
                raise ValueError

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.in_script = False
            self.in_config = False

    def handle_data(self, data: str) -> None:
        if self.in_config:
            self.config = json.loads(data, object_pairs_hook=unique)
        elif self.in_script and re.search(r"addEventListener|\.on\w+\s*=", data):
            self.interactive = True


def check_native_widget(data: dict[str, Any]) -> None:
    source = data["html"]
    manifest = Manifest()
    try:
        manifest.feed(source.replace("\r\n", "\n").replace("\r", "\n"))
        manifest.close()
        config = manifest.config
        if not isinstance(config, dict):
            raise ValueError
        config.setdefault("type", "diagram")
        for node in config["nodes"]:
            node.setdefault("icon", "")
            node.setdefault("details", "")
        for edge in config["edges"]:
            edge.setdefault("label", "")
        if (
            hashlib.sha256(source.encode()).hexdigest() != data["sha256"]
            or config != data["config"]
            or manifest.targets != set(data["targets"])
            or manifest.events != set(data["eventHashes"])
            or not manifest.interactive
            or any("node-" + n["id"] not in manifest.targets for n in config["nodes"])
        ):
            raise ValueError
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError, AssertionError):
        raise SnapshotError("INVALID_OM_CLASSROOM") from None
