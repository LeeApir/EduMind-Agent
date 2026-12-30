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
    "TABLE_SOURCE_AMBIGUOUS",
    "TABLE_NUMBER_PRECISION",
    "INVALID_CHART",
    "INVALID_CODE",
    "INVALID_IMAGE",
    "INVALID_ACTION_TARGET",
    "INVALID_ACTION_STATE",
    "INVALID_ACTION_FIELDS",
    "INVALID_WIDGET",
    "DIAGRAM_CONFIG",
    "DIAGRAM_NODES",
    "DIAGRAM_EDGES",
    "DIAGRAM_EDGE_FIELDS",
    "DIAGRAM_EDGE_ENDPOINTS",
    "DIAGRAM_EDGE_DUPLICATE",
    "DIAGRAM_EDGE_HIERARCHY",
    "DIAGRAM_EDGE_CONNECTIVITY",
    "DIAGRAM_REVEAL_ORDER",
    "DIAGRAM_TARGETS",
    "DIAGRAM_INTERACTION",
    "DIAGRAM_HTML_INCOMPLETE",
    "DIAGRAM_SCRIPT_MISSING",
    "DIAGRAM_SCRIPT_SYNTAX",
    "DIAGRAM_SCRIPT_TYPE",
    "DIAGRAM_DOM_ID",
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


def native_diagram_outline(plan: dict, order: int) -> str | None:
    outlines = plan.get("generation_outlines", [])
    if not plan.get("diagram_profile") or plan.get("issues") or not 1 <= order <= len(outlines):
        return None
    outline = outlines[order - 1]
    if (
        outline.get("order") == order and outline.get("type") == "interactive"
        and outline.get("widgetType") == "diagram"
    ):
        return outline["id"]
    return None


class PlaybackDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    reason: Reason
    field: FieldName | None = None
    element: Index | None = None
    row: Index | None = None
    cell: Index | None = None
    action: Index | None = None
    action_type: (
        Literal[
            "speech", "widget_highlight", "widget_annotation", "widget_reveal", "widget_setState"
        ]
        | None
    ) = None


def safe_diagnostic(value: object) -> PlaybackDiagnostic | None:
    try:
        return PlaybackDiagnostic.model_validate(value)
    except ValidationError:
        return None


class PlaybackCheckError(SnapshotError):
    def __init__(self, reason: Reason, **location: object) -> None:
        super().__init__("INVALID_OM_CLASSROOM")
        self.diagnostic = PlaybackDiagnostic.model_validate({"reason": reason, **location})


DIAGRAM_REPAIR_GUIDANCE: dict[Reason, str] = {
    "DIAGRAM_CONFIG": (
        "Use one application/json widget-config script. Include only nodes, edges, revealOrder, "
        "and optionally type=diagram. Keep layout and hierarchy metadata outside the config."
    ),
    "DIAGRAM_NODES": (
        "Copy every prescribed node ID and each supplied label, icon and details verbatim. "
        "Use only supported node fields, with unique simple IDs. If none are prescribed, "
        "use 1 to 12 nodes and respect the requested maximum."
    ),
    "DIAGRAM_EDGES": (
        "Make one connected graph with up to 36 edges between declared nodes. "
        "No self-links or repeated directed pairs. Encode each prescribed parentId as an edge."
    ),
    "DIAGRAM_REVEAL_ORDER": "In revealOrder list every declared node ID exactly once.",
    "DIAGRAM_TARGETS": (
        "Declare one static SVG destination id=node-{id} for each configured node. "
        "A node may start hidden, but do not create, assign or rename its ID at runtime."
    ),
    "DIAGRAM_INTERACTION": (
        "Include visible SVG content and a working local student control. Wire the control "
        "to a display change in the document. Teacher messaging is optional."
    ),
    "DIAGRAM_EDGE_FIELDS": (
        "Return an edges array with at most 36 objects. Use only from, to and optional label "
        "(text up to 100 characters). Keep styling, routes and hierarchy metadata outside the "
        "edges."
    ),
    "DIAGRAM_EDGE_ENDPOINTS": (
        "Set from and to to two distinct IDs from the nodes array. Correct undeclared IDs and "
        "replace self-links with the intended link between separate nodes."
    ),
    "DIAGRAM_EDGE_DUPLICATE": (
        "Keep only one edge for each directed from/to pair. Merge repeated labels into that edge."
    ),
    "DIAGRAM_EDGE_HIERARCHY": (
        "Add the prescribed parent-to-child edges using the supplied IDs and direction. Do not "
        "put parentId in widget-config."
    ),
    "DIAGRAM_EDGE_CONNECTIVITY": (
        "Connect every node to the rest of the diagram, treating each directed link as a "
        "connection between its two endpoints. Link isolated nodes and disconnected groups."
    ),
    "DIAGRAM_HTML_INCOMPLETE": (
        "Return the entire HTML document, with closed tags, quoted attribute values and complete "
        "inline scripts. Include the SVG and the widget-config JSON."
    ),
    "DIAGRAM_SCRIPT_MISSING": (
        "Include a nonempty inline JavaScript script outside the SVG for local clicks and teacher "
        "messages. The application/json widget-config script is only data."
    ),
    "DIAGRAM_SCRIPT_SYNTAX": (
        "Return syntactically valid JavaScript in every script and inline event handler. Close "
        "quotes and delimiters and use regular local DOM event listeners."
    ),
    "DIAGRAM_SCRIPT_TYPE": (
        "Use one application/json script named widget-config. Use a supported inline JavaScript "
        "script for the controls, without nomodule or a non-JavaScript type."
    ),
    "DIAGRAM_DOM_ID": (
        "Give each ID a unique and nonempty value. Keep one widget-config ID and one static "
        "node-{id} target per configured node, and update references to any renamed IDs."
    ),
}
REPAIRABLE_DIAGRAM_REASONS = frozenset(DIAGRAM_REPAIR_GUIDANCE)


REPAIR_GUIDANCE: dict[Reason, str] = {
    "INVALID_FIELDS": "Return all required fields with their declared types.",
    "EMPTY_CONTENT": "Return complete, nonempty scene content in the requested format.",
    "MISSING_NARRATION": "Include a valid nonempty teacher speech.",
    "INVALID_ELEMENT": "Return supported, complete elements without dropping teaching material.",
    "DUPLICATE_ELEMENT_ID": "Use unique element IDs within the scene.",
    "INVALID_TABLE_LAYOUT": "Use positive column width ratios summing to one and consistent rows.",
    "TABLE_MISSING_COLUMNS": (
        "Every table row must cover every declared column using explicit cells or valid spans. "
        "Preserve all teaching values, row and column labels and the intended merges."
    ),
    "DUPLICATE_CELL_ID": "Use unique table cell IDs; preserve cell content and position.",
    "INVALID_CELL": "Use valid cell text and positive, in-bounds row and column spans.",
    "TABLE_SOURCE_AMBIGUOUS": "Return a complete JSON table without duplicate or ambiguous fields.",
    "TABLE_NUMBER_PRECISION": "Return exact numeric cell values as plain text.",
    "TABLE_OVERLAP": "Use non-overlapping explicit table spans and complete row coverage.",
    "INVALID_CHART": "Match series lengths to labels and legends; preserve data values.",
    "INVALID_CODE": "Use unique code line IDs and one source line per entry.",
    "INVALID_IMAGE": "Use supported inline raster images without external resources.",
    "INVALID_ACTION_TARGET": "Use actual targets and matching types from the new scene content.",
    "INVALID_ACTION_STATE": "Set declared widget variables to supported, in-range values.",
    "INVALID_ACTION_FIELDS": "Return teacher actions with only declared fields and types.",
    "INVALID_WIDGET": "Use the declared widget type, valid configuration and supported controls.",
    **DIAGRAM_REPAIR_GUIDANCE,
    "SCENE_BINDING": "Follow the supplied scene outline and teaching goals exactly.",
    "COURSE_STRUCTURE": "Return the requested scene in its original outline position.",
    "SIZE_LIMIT": "Return a more compact complete scene within the output size limit.",
}


def repair_instruction(diagnostic: PlaybackDiagnostic, stage: str) -> str:
    action_failure = diagnostic.reason in (
        "INVALID_ACTION_TARGET",
        "INVALID_ACTION_STATE",
        "INVALID_ACTION_FIELDS",
        "MISSING_NARRATION",
    ) or (diagnostic.action is not None or diagnostic.field == "actions")
    if stage != ("scene-actions" if action_failure else "scene-content"):
        return ""
    position = diagnostic.model_dump(exclude_none=True)
    reason = position.pop("reason")
    return (
        f"\n\n## Repair this scene ({reason})\n"
        + (
            "Previous check location: " + ", ".join(f"{k}={v}" for k, v in position.items()) + ".\n"
            if position
            else ""
        )
        + REPAIR_GUIDANCE[diagnostic.reason]
        + "\nKeep the original scene topic and teaching goals. Return the complete replacement "
        "for this request only."
    )
