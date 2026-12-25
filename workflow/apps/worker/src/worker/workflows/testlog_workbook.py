"""Workbook helpers for the test log: sheet structure, Lists values, row writing.

The ``_inspect_log`` / ``_apply_entry`` / ``_find_entry`` functions are pure:
they take and return base64 workbook content and perform no I/O and no
environment reads, so the storage backend can change without touching them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import mistralai.workflows as workflows
from pydantic import BaseModel

if TYPE_CHECKING:
    from worker.workflows.update_github_log import NewTestEntry


#: Media type of the log workbook (.xlsx), used as the content type by the
#: Mistral Files API upload (``qr_mistral_files``) and the R2 backup
#: (``r2_common``). Defined here because both backends handle this format.
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

#: Headers that must exist on the log sheet, in any column order. A file whose
#: log sheet is missing any of them is rejected (``unexpected_sheet_structure``).
EXPECTED_HEADERS = [
    "Test ID",
    "Service / Team",
    "Question received",
    "Mistral prompt used",
    "Mistral answer (original)",
    "Quality rating (1–5)",
    "Error category",
    "Correction level",
    "Human-edited answer / final response",
    "Outcome",
    "Validated for reuse?",
    "Average of prompt review",
]

#: Normalised aliases so a log-sheet header finds its ``Lists`` sheet column even
#: when the wording differs slightly (e.g. the "(1–5)" suffix on the rating).
LISTS_HEADER_ALIASES = {
    "quality rating (1–5)": "quality rating",
}



def _norm_header(value: object) -> str:
    """Normalise a header cell so log-sheet and ``Lists`` headers can be matched."""
    if value is None:
        return ""
    text = " ".join(str(value).split()).strip().lower()
    text = text.rstrip("?").strip()
    return LISTS_HEADER_ALIASES.get(text, text)


def _header_column_map(ws: object, header_row: int) -> dict[str, int]:
    """Map every header cell of the row to its 1-based column index."""
    mapping: dict[str, int] = {}
    for row in ws.iter_rows(min_row=header_row, max_row=header_row):
        for cell in row:
            if cell.value is not None:
                mapping[str(cell.value)] = cell.column
    return mapping


def _require_headers(ws: object, header_row: int) -> dict[str, int]:
    """Return the header map after checking every expected header is present."""
    mapping = _header_column_map(ws, header_row)
    missing = [h for h in EXPECTED_HEADERS if h not in mapping]
    if missing:
        raise workflows.WorkflowError(
            f"unexpected_sheet_structure:missing headers {missing}", non_retryable=True
        )
    return mapping


def _lists_values(workbook: object, lists_sheet: str) -> dict[str, list[str]]:
    """Read the ``Lists`` sheet: normalised header -> list of allowed values."""
    if lists_sheet not in workbook.sheetnames:
        return {}
    ws = workbook[lists_sheet]
    columns: dict[str, list[str]] = {}
    for cell in next(ws.iter_rows(min_row=1, max_row=1)):
        norm = _norm_header(cell.value)
        if norm:
            columns[norm] = []
            for row in ws.iter_rows(min_row=2, min_col=cell.column, max_col=cell.column):
                value = row[0].value
                if value is None:
                    continue
                columns[norm].append(str(value).strip())
    return {k: v for k, v in columns.items() if v}


def _normalise_entry(
    entry: NewTestEntry, allowed: dict[str, list[str]]
) -> dict[str, object]:
    """Validate categorical fields against the Lists sheet and canonicalise them.

    Returns the values to write, keyed by log-sheet header. Unknown categories fail
    the run with a clear error instead of landing as silent dashboard mismatches.
    """

    def canonical(field: str, header_norm: str, value: str | None) -> str | None:
        if value is None:
            return None
        options = allowed.get(header_norm, [])
        for option in options:
            if option.casefold() == value.casefold():
                return option
        raise workflows.WorkflowError(
            f"invalid_{field}:{value} (allowed: {options})", non_retryable=True
        )

    reuse = entry.validated_for_reuse
    reuse_value = None if reuse is None else ("Yes" if reuse else "No")
    return {
        "Test ID": None,  # filled by the caller
        "Service / Team": canonical("service_team", "service / team", entry.service_team),
        "Question received": entry.question,
        "Mistral prompt used": entry.prompt_used,
        "Mistral answer (original)": entry.mistral_answer,
        "Quality rating (1–5)": entry.quality,
        "Error category": canonical("error_category", "error category", entry.error_category),
        "Correction level": canonical("correction_level", "correction level", entry.correction_level),
        "Human-edited answer / final response": entry.human_edited_answer,
        "Outcome": canonical("outcome", "outcome", entry.outcome),
        "Validated for reuse?": canonical("validated_for_reuse", "validated for reuse", reuse_value),
        "Average of prompt review": entry.prompt_review_count,
    }


def _rebuild_data_validations(
    workbook: object, lists_sheet: str, last_row: int
) -> None:
    """Recreate the dropdowns openpyxl drops (Excel stores them as extensions).

    For every sheet except the ``Lists`` sheet itself, find the row (within the
    first 10) whose cells match ``Lists`` headers, and attach one standard list
    validation per matching column, filled with the Lists values. Literal lists
    are used so every Excel version keeps the dropdown working.
    """
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    allowed = _lists_values(workbook, lists_sheet)
    if not allowed:
        return
    for ws in workbook.worksheets:
        if ws.title == lists_sheet:
            continue
        header_row = None
        for row in ws.iter_rows(min_row=1, max_row=min(10, ws.max_row)):
            norms = [_norm_header(cell.value) for cell in row]
            if any(norm in allowed for norm in norms):
                header_row = row[0].row
                break
        if header_row is None:
            continue
        ws.data_validations.dataValidation = []
        for cell in next(ws.iter_rows(min_row=header_row, max_row=header_row)):
            options = allowed.get(_norm_header(cell.value))
            if not options:
                continue
            if any("," in option or '"' in option for option in options):
                continue  # cannot be expressed as a literal list; leave as-is
            formula = '"' + ",".join(options) + '"'
            if len(formula) > 255:
                continue
            validation = DataValidation(
                type="list",
                formula1=formula,
                allow_blank=True,
                showErrorMessage=True,
                errorTitle="Invalid selection",
                error="Please select a value from the dropdown list.",
                showInputMessage=True,
                promptTitle="Choose a value",
                prompt="Select an option from the list.",
            )
            letter = get_column_letter(cell.column)
            validation.add(f"{letter}{header_row + 1}:{letter}{max(last_row, header_row + 1)}")
            ws.add_data_validation(validation)


def _last_data_row(ws: object, header_row: int) -> int:
    """Highest row with any value below the header row; the header row itself when empty."""
    last = header_row
    for row in ws.iter_rows(min_row=header_row + 1, max_row=ws.max_row):
        if any(cell.value is not None for cell in row):
            last = row[0].row
    return last


class LogInspection(BaseModel):
    """What ``_inspect_log`` extracts from the workbook content."""

    headers: list[str]
    existing_test_ids: list[int]
    next_test_id: int


class EntryMatch(BaseModel):
    """What ``_find_entry`` reports about a Test ID row."""

    verified: bool
    detail: str


def _load_log_sheet(
    content_b64: str, sheet: str, header_row: int, *, rich_text: bool = True
) -> tuple[object, object, dict[str, int]]:
    """Load the workbook and return ``(workbook, log sheet, header map)``.

    Raises ``github_log_file_not_a_workbook`` when the content is not a
    readable workbook with the configured sheet; ``_require_headers`` errors
    (``unexpected_sheet_structure``) propagate unchanged.
    """
    import base64
    import io

    import openpyxl

    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(base64.b64decode(content_b64)), rich_text=rich_text
        )
        ws = workbook[sheet]
        mapping = _require_headers(ws, header_row)
    except workflows.WorkflowError:
        raise
    except (KeyError, ValueError, TypeError, OSError):
        raise workflows.WorkflowError(
            "github_log_file_not_a_workbook", non_retryable=True
        ) from None
    return workbook, ws, mapping


def _inspect_log(content_b64: str, sheet: str, header_row: int) -> LogInspection:
    """Extract the headers, existing Test IDs and next free Test ID from the content."""
    _, ws, mapping = _load_log_sheet(content_b64, sheet, header_row)
    id_column = mapping["Test ID"]
    existing: list[int] = []
    for row in ws.iter_rows(
        min_row=header_row + 1, max_row=ws.max_row, max_col=id_column
    ):
        value = row[-1].value
        if isinstance(value, (int, float)):
            existing.append(int(value))
    return LogInspection(
        headers=list(mapping.keys()),
        existing_test_ids=existing,
        next_test_id=max(existing, default=0) + 1,
    )


def _locate_row(
    ws: object, id_column: int, header_row: int, test_id: int, update_existing: bool
) -> tuple[int, int | None]:
    """``(row_index, source_row)`` for the commit: the existing row, or the append row.

    Update mode requires the Test ID to exist; append mode requires it to be free.
    ``source_row`` is the row whose style a new row copies (``None`` in update mode).
    """
    if update_existing:
        for row in ws.iter_rows(
            min_row=header_row + 1, max_row=ws.max_row, max_col=id_column
        ):
            value = row[-1].value
            if isinstance(value, (int, float)) and int(value) == test_id:
                return row[0].row, None
        raise workflows.WorkflowError(
            f"test_id_not_found:{test_id}", non_retryable=True
        )
    for row in ws.iter_rows(
        min_row=header_row + 1, max_row=ws.max_row, max_col=id_column
    ):
        value = row[-1].value
        if isinstance(value, (int, float)) and int(value) == test_id:
            raise workflows.WorkflowError(
                f"test_id_already_exists:{test_id}", non_retryable=True
            )
    row_index = _last_data_row(ws, header_row) + 1
    return row_index, row_index - 1


def _apply_entry(
    content_b64: str,
    entry: NewTestEntry,
    test_id: int,
    update_existing: bool,
    sheet: str,
    lists_sheet: str,
    header_row: int,
    last_row: int,
) -> str:
    """Write the entry into the log sheet (append, or update in place).

    Returns the new workbook content, base64-encoded. In update mode fields
    left ``None`` keep the existing cell content and style; in append mode a
    new row copies the style of the row above it.
    """
    import base64
    import copy
    import io

    workbook, ws, mapping = _load_log_sheet(content_b64, sheet, header_row)
    id_column = mapping["Test ID"]
    row_index, source_row = _locate_row(
        ws, id_column, header_row, test_id, update_existing
    )

    values = _normalise_entry(entry, _lists_values(workbook, lists_sheet))
    values["Test ID"] = test_id

    for header, value in values.items():
        if header not in mapping:
            continue
        if update_existing and value is None:
            continue  # not provided: keep the existing cell content
        target = ws.cell(row=row_index, column=mapping[header], value=value)
        if update_existing:
            continue  # in-place update: keep the existing cell style
        if source_row is not None and source_row > header_row:
            src = ws.cell(row=source_row, column=mapping[header])
            target.font = copy.copy(src.font)
            target.border = copy.copy(src.border)
            target.fill = copy.copy(src.fill)
            target.alignment = copy.copy(src.alignment)
            target.number_format = src.number_format

    _rebuild_data_validations(workbook, lists_sheet, last_row)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _find_entry(
    content_b64: str, test_id: int, question: str, sheet: str, header_row: int
) -> EntryMatch:
    """Locate the Test ID row and compare its question against ``question``."""
    _, ws, mapping = _load_log_sheet(
        content_b64, sheet, header_row, rich_text=False
    )
    id_column = mapping["Test ID"]
    question_column = mapping["Question received"]
    for row in ws.iter_rows(min_row=header_row + 1, max_row=ws.max_row):
        row_test_id = row[id_column - 1].value if len(row) >= id_column else None
        if isinstance(row_test_id, (int, float)) and int(row_test_id) == test_id:
            row_question = (
                row[question_column - 1].value
                if len(row) >= question_column
                else None
            )
            if row_question == question:
                return EntryMatch(
                    verified=True, detail="row found with matching question"
                )
            return EntryMatch(
                verified=False, detail="row found but question differs"
            )
    return EntryMatch(verified=False, detail="row not found in file after commit")
