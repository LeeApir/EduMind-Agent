"""Packaged cumulative approved DTOs; runtime needs no repository docs directory."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]

from app.services.free_course_snapshots import SnapshotError

CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "contracts/free_course.openapi.json").read_text()
)
SCHEMAS: dict[str, Any] = CONTRACT["components"]["schemas"]


def contract_validator(name: str) -> Draft202012Validator:
    schema = json.loads(
        json.dumps({**SCHEMAS[name], "$defs": SCHEMAS}).replace("#/components/schemas/", "#/$defs/")
    )
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate(name: str, value: Any) -> None:
    if not contract_validator(name).is_valid(value):
        raise SnapshotError("INVALID_API_INPUT")


def public_openapi(base: dict[str, Any]) -> dict[str, Any]:
    extra = deepcopy(CONTRACT)
    # Namespace avoids colliding with existing catalog/legacy component names.
    extra = json.loads(
        json.dumps(extra)
        .replace("#/components/schemas/", "#/components/schemas/FreeCourse")
        .replace("#/components/parameters/", "#/components/parameters/FreeCourse")
        .replace("#/components/securitySchemes/", "#/components/securitySchemes/FreeCourse")
    )
    for kind, values in extra["components"].items():
        base.setdefault("components", {}).setdefault(kind, {}).update(
            {"FreeCourse" + k: v for k, v in values.items()}
        )
    retired_posts = {
        "/api/free-courses",
        "/api/free-courses/{course_id}/operations",
        "/api/free-courses/{course_id}/tutor-turns",
    }
    for path, methods in extra["paths"].items():
        for method, item in methods.items():
            if method == "post" and path in retired_posts:
                item["deprecated"] = True
                item["description"] = "Legacy course generation has been retired."
                item["responses"] = {
                    code: response
                    for code, response in item["responses"].items()
                    if not code.startswith("2")
                }
            # Authentication is cookie-backed; security scheme name references are keys.
            for security in item.get("security", []):
                for key in list(security):
                    security["FreeCourse" + key] = security.pop(key)
        base["paths"][path] = methods
    return base
