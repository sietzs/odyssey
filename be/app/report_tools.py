from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

MIME_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".png": "image/png",
}
CHART_MIME_TYPE = "application/vnd.odyssey.chart+json"
CHART_KINDS = {
    "line",
    "area",
    "bar",
    "horizontal_bar",
    "stacked_bar",
    "pie",
    "doughnut",
    "radar",
}

_SCALAR_SCHEMA = {"type": ["string", "number", "boolean", "null"]}
_ROWS_SCHEMA = {
    "type": "array",
    "maxItems": 10_000,
    "items": {"type": "array", "maxItems": 200, "items": _SCALAR_SCHEMA},
}

REPORT_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "create_docx",
            "description": "Create a readable Word report at a workspace-relative .docx path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative .docx path."},
                    "title": {"type": "string", "maxLength": 300},
                    "sections": {
                        "type": "array",
                        "maxItems": 100,
                        "items": {
                            "type": "object",
                            "properties": {
                                "heading": {"type": "string", "maxLength": 300},
                                "paragraphs": {
                                    "type": "array",
                                    "maxItems": 500,
                                    "items": {"type": "string", "maxLength": 20_000},
                                },
                            },
                            "required": ["heading", "paragraphs"],
                            "additionalProperties": False,
                        },
                    },
                    "tables": {
                        "type": "array",
                        "maxItems": 50,
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "maxLength": 300},
                                "headers": {
                                    "type": "array",
                                    "maxItems": 50,
                                    "items": {"type": "string", "maxLength": 500},
                                },
                                "rows": _ROWS_SCHEMA,
                            },
                            "required": ["headers", "rows"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path", "title", "sections", "tables"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_xlsx",
            "description": "Create a simple formatted Excel workbook at a workspace-relative .xlsx path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative .xlsx path."},
                    "title": {"type": "string", "maxLength": 300},
                    "sheets": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 50,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "maxLength": 31},
                                "rows": _ROWS_SCHEMA,
                            },
                            "required": ["name", "rows"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path", "title", "sheets"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_pptx",
            "description": "Create a restrained title-and-bullets PowerPoint deck at a workspace-relative .pptx path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative .pptx path."},
                    "title": {"type": "string", "maxLength": 300},
                    "slides": {
                        "type": "array",
                        "maxItems": 100,
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "maxLength": 300},
                                "bullets": {
                                    "type": "array",
                                    "maxItems": 12,
                                    "items": {"type": "string", "maxLength": 1_000},
                                },
                            },
                            "required": ["title", "bullets"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path", "title", "slides"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_chart",
            "description": "Create an interactive inline chart with a downloadable PNG at a workspace-relative .png path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative .png path."},
                    "kind": {"type": "string", "enum": sorted(CHART_KINDS)},
                    "title": {"type": "string", "maxLength": 300},
                    "labels": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 100,
                        "items": {"type": "string", "maxLength": 300},
                    },
                    "series": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "maxLength": 300},
                                "values": {
                                    "type": "array",
                                    "minItems": 1,
                                    "maxItems": 100,
                                    "items": {"type": "number"},
                                },
                            },
                            "required": ["name", "values"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path", "kind", "title", "labels", "series"],
                "additionalProperties": False,
            },
        },
    },
]


def resolve_output_path(workspace_root: str | Path, raw_path: str, extension: str) -> Path:
    """Return a contained output path before any artifact dependency is imported."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise ValueError("Output path must be a non-empty workspace-relative path.")
    if (
        Path(raw_path).is_absolute()
        or PurePosixPath(raw_path).is_absolute()
        or PureWindowsPath(raw_path).is_absolute()
        or PureWindowsPath(raw_path).drive
    ):
        raise ValueError("Only workspace-relative output paths are allowed.")
    root = Path(workspace_root).resolve()
    if not root.is_dir():
        raise ValueError("Workspace root must be an existing directory.")
    target = (root / raw_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as error:
        raise ValueError("Output path escapes the workspace.") from error
    if target.suffix.lower() != extension:
        raise ValueError(f"Output path must end with {extension}.")
    return target


def create_docx(workspace_root: str | Path, arguments: Mapping[str, Any]) -> dict[str, Any]:
    target = resolve_output_path(workspace_root, arguments.get("path", ""), ".docx")
    title = _required_text(arguments.get("title"), "title")
    sections = _mapping_list(arguments.get("sections"), "sections", 100)
    tables = _mapping_list(arguments.get("tables"), "tables", 50)

    try:
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.shared import Inches, Pt, RGBColor
    except ImportError as error:
        raise RuntimeError(
            "create_docx requires python-docx. Install the backend report dependencies first."
        ) from error

    def write(path: Path) -> None:
        document = Document()
        document.core_properties.title = title
        for section in document.sections:
            section.orientation = WD_ORIENT.PORTRAIT
            section.page_width, section.page_height = Inches(8.5), Inches(11)
            section.top_margin = section.bottom_margin = Inches(0.8)
            section.left_margin = section.right_margin = Inches(0.85)
        normal = document.styles["Normal"]
        normal.font.name, normal.font.size = "Arial", Pt(11)
        for style_name, size in (("Title", 24), ("Heading 1", 16), ("Heading 2", 13)):
            style = document.styles[style_name]
            style.font.name, style.font.size, style.font.color.rgb = (
                "Arial",
                Pt(size),
                RGBColor(0, 0, 0),
            )
        document.add_heading(title, level=0)
        for section_data in sections:
            heading = _required_text(section_data.get("heading"), "section heading")
            paragraphs = _text_list(section_data.get("paragraphs"), "section paragraphs", 500)
            document.add_heading(heading, level=1)
            for paragraph in paragraphs:
                document.add_paragraph(paragraph)
        for table_data in tables:
            table_title = table_data.get("title")
            if table_title:
                document.add_heading(_required_text(table_title, "table title"), level=2)
            headers = _text_list(table_data.get("headers"), "table headers", 50)
            rows = _rows(table_data.get("rows"), len(headers), "table rows")
            if not headers:
                raise ValueError("A DOCX table must have at least one header.")
            table = document.add_table(rows=1, cols=len(headers))
            table.style = "Light Shading Accent 1"
            for cell, header in zip(table.rows[0].cells, headers, strict=True):
                cell.text = header
                for run in cell.paragraphs[0].runs:
                    run.bold = True
            for row in rows:
                cells = table.add_row().cells
                for cell, value in zip(cells, row, strict=True):
                    cell.text = "" if value is None else str(value)
        document.save(path)

    def validate(path: Path) -> None:
        reopened = Document(path)
        if reopened.core_properties.title != title or not reopened.paragraphs:
            raise RuntimeError("Generated DOCX failed structural validation.")

    return _generate(target, Path(workspace_root), write, validate)


def create_xlsx(workspace_root: str | Path, arguments: Mapping[str, Any]) -> dict[str, Any]:
    target = resolve_output_path(workspace_root, arguments.get("path", ""), ".xlsx")
    title = _required_text(arguments.get("title"), "title")
    sheets = _mapping_list(arguments.get("sheets"), "sheets", 50)
    if not sheets:
        raise ValueError("At least one worksheet is required.")

    try:
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as error:
        raise RuntimeError(
            "create_xlsx requires openpyxl. Install the backend report dependencies first."
        ) from error

    prepared: list[tuple[str, list[list[Any]]]] = []
    seen_names: set[str] = set()
    for sheet in sheets:
        name = _required_text(sheet.get("name"), "sheet name")
        if len(name) > 31 or any(character in name for character in "[]:*?/\\"):
            raise ValueError(f"Invalid Excel sheet name: {name}")
        if name.casefold() in seen_names:
            raise ValueError(f"Duplicate Excel sheet name: {name}")
        seen_names.add(name.casefold())
        prepared.append((name, _rows(sheet.get("rows"), None, f"rows for {name}")))

    def write(path: Path) -> None:
        workbook = Workbook()
        workbook.remove(workbook.active)
        workbook.properties.title = title
        for name, rows in prepared:
            sheet = workbook.create_sheet(name)
            for row in rows:
                sheet.append(row)
            if rows:
                for cell in sheet[1]:
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.fill = PatternFill("solid", fgColor="1F4E78")
                    cell.alignment = Alignment(vertical="center")
                sheet.freeze_panes = "A2"
                sheet.auto_filter.ref = sheet.dimensions
                for column in range(1, max(len(row) for row in rows) + 1):
                    width = max(
                        len(str(row[column - 1]))
                        if column <= len(row) and row[column - 1] is not None
                        else 0
                        for row in rows[:200]
                    )
                    sheet.column_dimensions[get_column_letter(column)].width = min(
                        max(width + 2, 10), 40
                    )
            sheet.sheet_view.showGridLines = False
        workbook.save(path)

    def validate(path: Path) -> None:
        reopened = load_workbook(path, read_only=True, data_only=False)
        try:
            if reopened.sheetnames != [name for name, _ in prepared]:
                raise RuntimeError("Generated XLSX failed structural validation.")
        finally:
            reopened.close()

    return _generate(target, Path(workspace_root), write, validate)


def create_pptx(workspace_root: str | Path, arguments: Mapping[str, Any]) -> dict[str, Any]:
    target = resolve_output_path(workspace_root, arguments.get("path", ""), ".pptx")
    title = _required_text(arguments.get("title"), "title")
    slides = _mapping_list(arguments.get("slides"), "slides", 100)

    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except ImportError as error:
        raise RuntimeError(
            "create_pptx requires python-pptx. Install the backend report dependencies first."
        ) from error

    prepared: list[tuple[str, list[str]]] = []
    for slide in slides:
        slide_title = _required_text(slide.get("title"), "slide title")
        bullets = _text_list(slide.get("bullets"), "slide bullets", 12)
        prepared.append((slide_title, bullets))

    def write(path: Path) -> None:
        deck = Presentation()
        deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
        deck.core_properties.title = title
        title_slide = deck.slides.add_slide(deck.slide_layouts[0])
        title_slide.shapes.title.text = title
        title_slide.shapes.title.text_frame.paragraphs[0].font.size = Pt(44)
        for slide_title, bullets in prepared:
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            slide.shapes.title.text = slide_title
            slide.shapes.title.text_frame.paragraphs[0].font.size = Pt(32)
            frame = slide.placeholders[1].text_frame
            frame.clear()
            for index, bullet in enumerate(bullets):
                paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
                paragraph.text, paragraph.level = bullet, 0
                paragraph.font.size = Pt(20)
                paragraph.space_after = Pt(8)
        deck.save(path)

    def validate(path: Path) -> None:
        reopened = Presentation(path)
        if reopened.core_properties.title != title or len(reopened.slides) != len(prepared) + 1:
            raise RuntimeError("Generated PPTX failed structural validation.")

    return _generate(target, Path(workspace_root), write, validate)


def create_chart(workspace_root: str | Path, arguments: Mapping[str, Any]) -> dict[str, Any]:
    target = resolve_output_path(workspace_root, arguments.get("path", ""), ".png")
    kind = arguments.get("kind")
    if kind not in CHART_KINDS:
        raise ValueError(f"Chart kind must be one of: {', '.join(sorted(CHART_KINDS))}.")
    title = _required_text(arguments.get("title"), "title")
    labels = _text_list(arguments.get("labels"), "labels", 100)
    series = _mapping_list(arguments.get("series"), "series", 20)
    if not labels or not series:
        raise ValueError("Chart labels and series must not be empty.")
    prepared: list[tuple[str, list[float]]] = []
    for item in series:
        name = _required_text(item.get("name"), "series name")
        raw_values = item.get("values")
        if not isinstance(raw_values, list) or len(raw_values) != len(labels):
            raise ValueError("Each chart series must contain one value per label.")
        values = [float(value) for value in raw_values if _is_finite_number(value)]
        if len(values) != len(raw_values):
            raise ValueError("Chart values must be finite numbers.")
        prepared.append((name, values))
    if kind in {"pie", "doughnut"} and (
        len(prepared) != 1 or any(value < 0 for value in prepared[0][1]) or not any(prepared[0][1])
    ):
        raise ValueError("A pie or doughnut chart requires one non-negative series with a positive total.")
    if kind == "radar" and any(value < 0 for _, values in prepared for value in values):
        raise ValueError("A radar chart requires non-negative values.")

    spec = {
        "version": 1,
        "kind": kind,
        "title": title,
        "labels": labels,
        "series": [{"name": name, "values": values} for name, values in prepared],
    }
    content = json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
    return {
        "path": target.relative_to(Path(workspace_root).resolve()).as_posix(),
        "mime_type": CHART_MIME_TYPE,
        "size": len(content.encode()),
        "_content": content,
    }


REPORT_TOOL_HANDLERS: dict[str, Callable[[str | Path, Mapping[str, Any]], dict[str, Any]]] = {
    "create_docx": create_docx,
    "create_xlsx": create_xlsx,
    "create_pptx": create_pptx,
    "create_chart": create_chart,
}


def execute_report_tool(
    name: str, workspace_root: str | Path, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    try:
        handler = REPORT_TOOL_HANDLERS[name]
    except KeyError as error:
        raise ValueError(f"Unknown report tool: {name}") from error
    if not isinstance(arguments, Mapping):
        raise TypeError("Report tool arguments must be a JSON object.")
    return handler(workspace_root, arguments)


def _generate(
    target: Path,
    workspace_root: Path,
    writer: Callable[[Path], None],
    validator: Callable[[Path], None],
) -> dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".agent-report-", suffix=target.suffix, dir=target.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        writer(temporary)
        validator(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    root = workspace_root.resolve()
    return {
        "path": target.relative_to(root).as_posix(),
        "mime_type": MIME_TYPES[target.suffix.lower()],
        "size": target.stat().st_size,
    }


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label.capitalize()} must be a non-empty string.")
    return value.strip()


def _text_list(value: Any, label: str, maximum: int) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > maximum
        or not all(isinstance(item, str) for item in value)
    ):
        raise ValueError(f"{label.capitalize()} must be a list of at most {maximum} strings.")
    return value


def _mapping_list(value: Any, label: str, maximum: int) -> list[Mapping[str, Any]]:
    if (
        not isinstance(value, list)
        or len(value) > maximum
        or not all(isinstance(item, Mapping) for item in value)
    ):
        raise ValueError(f"{label.capitalize()} must be a list of at most {maximum} objects.")
    return value


def _rows(value: Any, width: int | None, label: str) -> list[list[Any]]:
    if not isinstance(value, list) or len(value) > 10_000:
        raise ValueError(f"{label.capitalize()} must be a list of at most 10000 rows.")
    rows: list[list[Any]] = []
    for row in value:
        if not isinstance(row, list) or len(row) > 200:
            raise ValueError(f"Each {label} entry must be a list of at most 200 cells.")
        if width is not None and len(row) != width:
            raise ValueError(f"Each {label} entry must have {width} cells.")
        if not all(item is None or isinstance(item, (str, int, float, bool)) for item in row):
            raise ValueError(f"{label.capitalize()} cells must be JSON scalar values.")
        rows.append(row)
    return rows


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
