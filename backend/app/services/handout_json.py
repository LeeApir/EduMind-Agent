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
    # A fence is decoration, not permission to discard an earlier document.
    start = re.search(r"[{\[]", text)
    if not start:
        raise DraftError("JSON_PARSE", "no_document")
    body = text[start.start() :]
    try:
        value, end = decoder.raw_decode(body)
    except json.JSONDecodeError as exc:
        try:
            value, end = recover(body, exc)
        except DraftError as failure:
            failure.offset = exc.pos
            raise failure from None
    if re.search(r'''[{}\[\]]|[,，]\s*["'“][^"'”\n]+["'”]\s*:''', body[end:]):
        raise DraftError("JSON_PARSE", "ambiguous_suffix")
    return unpack(value)


# A second, deliberately narrow reading of the source. Only punctuation and
# quoting conventions may differ from the repaired document. Never infer a
# separator between adjacent strings in an array (it might split a paragraph).
QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’"}
PRIMITIVE = re.compile(r"null|true|false|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
BARE_KEY = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?=\s*:)")


def lexical_form(source: str) -> list[str]:
    tokens: list[str] = []
    depth = 0
    i = 0
    while i < len(source):
        char = source[i]
        if char.isspace():
            i += 1
            continue
        if tokens and depth == 0:
            raise DraftError("JSON_PARSE", "ambiguous_suffix")
        if char in "{}[]:,":
            if char in "{[":
                depth += 1
            elif char in "}]":
                depth -= 1
                if tokens and tokens[-1] == ",":
                    tokens.pop()
            tokens.append(char)
            i += 1
            continue

        if char in QUOTES:
            end = i + 1
            while end < len(source) and source[end] != QUOTES[char]:
                end += 2 if source[end] == "\\" else 1
            if end >= len(source):
                raise DraftError("JSON_REPAIR", "ambiguous_quote")
            literal = source[i + 1 : end]
            if char != '"' and '"' in literal:
                raise DraftError("JSON_REPAIR", "mixed_quotes")
            try:
                value = json.loads('"' + literal + '"', strict=False)
            except json.JSONDecodeError:
                raise DraftError("JSON_REPAIR", "invalid_escape") from None
            i = end + 1
        elif match := BARE_KEY.match(source, i):
            value = match.group()
            i = match.end()
        elif match := PRIMITIVE.match(source, i):
            tokens.append(match.group())
            i = match.end()
            continue
        else:
            raise DraftError("JSON_REPAIR", "ambiguous_token")
        while i < len(source) and source[i].isspace():
            i += 1
        if i < len(source) and source[i] == ":" and tokens and tokens[-1] not in ("{", ","):
            tokens.append(",")
        tokens.append(json.dumps(value))
    if depth > 0:
        raise DraftError("OUTPUT_TRUNCATED", "missing_container_end")
    return tokens


def recover(body: str, exc: json.JSONDecodeError) -> tuple[Any, int]:
    end = body.rfind("}" if body.startswith("{") else "]") + 1
    if not end or exc.pos >= len(body) or exc.msg.startswith("Unterminated string"):
        raise DraftError("OUTPUT_TRUNCATED", "unexpected_end") from None
    if exc.pos >= end:
        raise DraftError("OUTPUT_TRUNCATED", "missing_root_end") from None
    candidate = body[:end]
    original = lexical_form(candidate)
    fixed = repair(candidate)
    if len(fixed) > MAX_BYTES:
        raise DraftError("JSON_REPAIR", "oversize")
    if original != lexical_form(fixed.decode()):
        raise DraftError("JSON_REPAIR", "changed_content")
    try:
        value = json.loads(fixed, object_pairs_hook=Pairs)
    except (ValueError, RecursionError):
        raise DraftError("JSON_REPAIR", "invalid_repair") from None
    return value, end
