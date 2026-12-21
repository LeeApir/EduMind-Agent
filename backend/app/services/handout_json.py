"""Recover formatting only. Keep duplicate keys visible until strict admission."""

import json
import re
import subprocess
from shutil import which
from typing import Any

from app.services.course_engine import ENGINE_DIR

MAX_BYTES = 65536
FIELDS = frozenset(
    "outlines version core title paragraphs outlineIds cases outlineId question summary "
    "reflection hint analysis reading sourceId extension".split()
)


class DraftError(ValueError):
    def __init__(self, code: str, reason: str, path: tuple[Any, ...] = ()):
        super().__init__(reason)
        self.offset: int | None = None
        self.code = code
        self.reason = reason
        self.path = "$" + "".join(
            f"[{key}]" if isinstance(key, int) else "." + (key if key in FIELDS else "?")
            for key in path[:10]
        )


class Pairs(list[tuple[str, Any]]):
    """Retain field order and duplicates, distinct from a JSON array."""


def unpack(value: Any, path: tuple[Any, ...] = ()) -> Any:
    if len(path) > 32:
        raise DraftError("DRAFT_STRUCTURE", "too_deep", path)
    if isinstance(value, Pairs):
        obj = {}
        for key, item in value:
            if key in obj:
                raise DraftError("DRAFT_STRUCTURE", "Duplicate field", (*path, key))
            obj[key] = unpack(item, (*path, key))
        return obj
    if isinstance(value, list):
        return [unpack(item, (*path, i)) for i, item in enumerate(value)]
    if isinstance(value, str) and ("\0" in value or not valid_unicode(value)):
        raise DraftError("DRAFT_STRUCTURE", "invalid_text", path)
    return value


def valid_unicode(value: str) -> bool:
    return not re.search(r"[\ud800-\udfff]", value)


def repair(candidate: str) -> bytes:
    node = which("node")
    if not node:
        raise DraftError("JSON_REPAIR", "engine_unavailable")
    try:
        return subprocess.run(
            [
                node,
                "--permission",
                f"--allow-fs-read={ENGINE_DIR}",
                str(ENGINE_DIR / "handout-repair.mjs"),
            ],
            input=candidate.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={},
            check=True,
            timeout=3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise DraftError("JSON_REPAIR", "repair_failed") from None


def parse_response(text: str) -> Any:
    if not valid_unicode(text) or len(text.encode()) > MAX_BYTES or "\0" in text:
        raise DraftError("DRAFT_STRUCTURE", "invalid_text_or_size")
    try:
        return decode(text)
    except DraftError:
        raise
    except (ValueError, RecursionError):
        raise DraftError("JSON_PARSE", "decoder_limit") from None


def decode(text: str) -> Any:
    # Prefer a complete JSON document. Never select a nested object from a valid array.
    decoder = json.JSONDecoder(object_pairs_hook=Pairs)
    body = text.strip()
    if not body.startswith(("{", "[")):
        fence = re.search(r"```(?:json)?\s*(?=[{\[])", body, re.I)
        if fence:
            body = body[fence.end() :]
        else:
            start = body.find("{")
            if start == -1:
                raise DraftError("JSON_PARSE", "no_document")
            body = body[start:]
    try:
        value, end = decoder.raw_decode(body)
    except json.JSONDecodeError as exc:
        try:
            value, end = recover(body, exc)
        except DraftError as failure:
            failure.offset = exc.pos
            raise failure from None
    if re.search(r"[{}\[\]]", body[end:]):
        raise DraftError("JSON_PARSE", "ambiguous_suffix")
    return unpack(value)


def recover(body: str, exc: json.JSONDecodeError) -> tuple[Any, int]:
    end = body.rfind("}" if body.startswith("{") else "]") + 1
    if not end or exc.pos >= len(body) or exc.msg.startswith("Unterminated string"):
        raise DraftError("OUTPUT_TRUNCATED", "unexpected_end") from None
    if exc.pos >= end:
        raise DraftError("OUTPUT_TRUNCATED", "missing_root_end") from None
    candidate = body[:end]
    fixed = repair(candidate)
    # jsonrepair can silently close a truncated object. Permit only lexical
    # corrections, never inserted/removed containers (including empty arrays).
    original = re.findall(rb"[{}\[\]]", candidate.encode())
    repaired = re.findall(rb"[{}\[\]]", fixed)
    if repaired != original:
        if repaired[: len(original)] == original:
            raise DraftError("OUTPUT_TRUNCATED", "missing_container_end")
        raise DraftError("JSON_REPAIR", "changed_containers")
    if len(fixed) > MAX_BYTES:
        raise DraftError("JSON_REPAIR", "oversize")
    try:
        value = json.loads(fixed, object_pairs_hook=Pairs)
    except (ValueError, RecursionError):
        raise DraftError("JSON_REPAIR", "invalid_repair") from None
    return value, end
