"""Workbook helpers for the test log: sheet structure, Lists values, row writing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import mistralai.workflows as workflows

if TYPE_CHECKING:
    from worker.workflows.update_github_log import NewTestEntry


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
