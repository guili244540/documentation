"""Demo: exercise the pure workbook functions against the local QA records workbook.

Run from the workflow/ directory — the workbook path below is relative to it:

    cd workflow && bash tools/uv.sh run --all-packages python tools/workbook_demo.py

Nothing touches disk or the network: ``_apply_entry`` returns the modified
workbook as base64 in memory. To persist a change, decode and write to a copy:
``Path("copy.xlsx").write_bytes(base64.b64decode(new_b64))``.
"""

import base64
from pathlib import Path

from worker.workflows.qa_records_workbook import (
    _apply_entry,
    _find_entry,
    _inspect_log,
    _last_data_row,
    _load_log_sheet,
)
from worker.workflows.update_qa_records import NewTestEntry

XLSX = Path("../Response Repository Matrix.xlsx")  # relative to workflow/, the run cwd
SHEET, LISTS, HEADER_ROW, LAST_ROW = "Test Log", "Lists", 4, 204  # _github_config defaults

content_b64 = base64.b64encode(XLSX.read_bytes()).decode("ascii")

# 1. Inspect: headers, existing Test IDs, next free ID
info = _inspect_log(content_b64, SHEET, HEADER_ROW)
print("headers:", info.headers)
print("existing Test IDs:", info.existing_test_ids)
print("next Test ID:", info.next_test_id)

# 2. Display last question and answer
_, ws, mapping = _load_log_sheet(content_b64, SHEET, HEADER_ROW)
last_row = _last_data_row(ws, HEADER_ROW)
if last_row > HEADER_ROW:
    test_id = ws.cell(row=last_row, column=mapping["Test ID"]).value
    question = ws.cell(row=last_row, column=mapping["Question received"]).value
    answer = ws.cell(
        row=last_row,
        column=mapping.get("Human-edited answer / final response")
        or mapping["Mistral answer (original)"],
    ).value
    print(f"\nLast entry (row {last_row}, Test ID {test_id}):")
    print(f"  Q: {question}")
    print(f"  A: {answer}")
else:
    print("\nNo entries in the log yet.")

# 3. Apply an entry in memory (append mode; nothing written to disk)
entry = NewTestEntry(question="Demo question?", quality=4)
new_b64 = _apply_entry(
    content_b64, entry, info.next_test_id, False, SHEET, LISTS, HEADER_ROW, LAST_ROW
)
print("apply_entry returned new workbook content:", len(new_b64), "base64 chars")

# 4. Verify the round trip on the new content
match = _find_entry(new_b64, info.next_test_id, "Demo question?", SHEET, HEADER_ROW)
print("find_entry verified:", match.verified, "-", match.detail)
