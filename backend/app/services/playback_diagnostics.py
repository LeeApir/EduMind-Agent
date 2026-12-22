"""Closed, content-free diagnostics shared by generation, storage and the job API."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.services.free_course_snapshots import SnapshotError

Reason = Literal[
    "INVALID_FIELDS",
    "EMPTY_CONTENT",
    "MISSING_NARRATION",
    "INVALID_ELEMENT",
    "DUPLICATE_ELEMENT_ID",
    "INVALID_TABLE_LAYOUT",
    "TABLE_MISSING_COLUMNS",
    "DUPLICATE_CELL_ID",
    "INVALID_CELL",
    "TABLE_OVERLAP",
    "INVALID_CHART",
    "INVALID_CODE",
    "INVALID_IMAGE",
    "INVALID_ACTION_TARGET",
    "INVALID_WIDGET",
    "SCENE_BINDING",
    "COURSE_STRUCTURE",
    "SIZE_LIMIT",
]
FieldName = Literal[
    "id",
    "type",
    "content",
    "canvas",
    "elements",
    "actions",
    "data",
    "colWidths",
    "rowspan",
    "colspan",
    "text",
    "elementId",
    "stageId",
    "outlineId",
    "order",
    "title",
    "widgetType",
    "width",
    "height",
    "left",
    "top",
    "src",
    "lines",
    "language",
    "chartType",
    "themeColors",
    "series",
    "labels",
    "legends",
    "questions",
    "background",
    "html",
    "target",
    "state",
]
Index = Annotated[int, Field(strict=True, ge=1, le=10000)]


class PlaybackDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    reason: Reason
    field: FieldName | None = None
    element: Index | None = None
    row: Index | None = None
    cell: Index | None = None
    action: Index | None = None


def safe_diagnostic(value: object) -> PlaybackDiagnostic | None:
    try:
        return PlaybackDiagnostic.model_validate(value)
    except ValidationError:
        return None


class PlaybackCheckError(SnapshotError):
    def __init__(self, reason: Reason, **location: object) -> None:
        super().__init__("INVALID_OM_CLASSROOM")
        self.diagnostic = PlaybackDiagnostic.model_validate({"reason": reason, **location})
