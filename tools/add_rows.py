"""Append new field rows to onboarding workbooks' Property tab by zip surgery.

    python tools/add_rows.py PLAN.json            # dry run: what would be written
    python tools/add_rows.py PLAN.json --apply    # write the workbooks in place

PLAN.json maps a workbook path to {"after": <label to copy styles from>,
"rows": [{"label": ..., "values": {<column number>: <text>}}]}; column 1 = B,
the main listing, matching parse_workbook's ordinal + 1.

Why not openpyxl: its save drops drawings, sheet rels and xl/metadata on most
of these files and cannot even load the rest (see CLAUDE.md, "Editing these
workbooks"). Here only the Property sheet's XML changes; every other zip entry
is copied byte-for-byte, as edit_label.rename() does.

Rows are never inserted (that would shift the data validations, merged cells and
hyperlinks below). A new row goes into the first EMPTY row after the last row
holding any value — Google Sheets exports pad the tab with ~1000 empty styled
rows, so that row exists and nothing moves. Text is written as inline strings,
so sharedStrings.xml is untouched. A label already present in column A is
updated in place instead of added twice, so a re-run is idempotent.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from html import unescape
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fields import label_key  # noqa: E402

NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def col_letter(n: int) -> str:
    s = ""
    n += 1  # 0 = A
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_number(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def property_part(z: zipfile.ZipFile) -> str:
    wb = z.read("xl/workbook.xml").decode("utf-8")
    m = re.search(r'<sheet\b[^>]*\bname="Property"[^>]*/>', wb)
    if not m:
        raise ValueError("no 'Property' sheet")
    rid = re.search(r'r:id="([^"]+)"', m.group(0)).group(1)
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    for rel in re.findall(r"<Relationship\b[^>]*/>", rels):
        if f'Id="{rid}"' in rel:
            target = re.search(r'Target="([^"]+)"', rel).group(1)
            return target.lstrip("/") if target.startswith("/") else "xl/" + target
    raise ValueError(f"no rel {rid}")


def shared_strings(z: zipfile.ZipFile) -> list[str]:
    try:
        x = z.read("xl/sharedStrings.xml").decode("utf-8")
    except KeyError:
        return []
    out = []
    for si in re.findall(r"<si>(.*?)</si>", x, re.S):
        out.append("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S)))
    return out


_ROW = re.compile(r'<row\b[^>]*\br="(\d+)"[^>]*?(?:/>|>(.*?)</row>)', re.S)
_CELL = re.compile(r'<c\b([^>]*?)(?:/>|>(.*?)</c>)', re.S)


def cell_text(attrs: str, body: str | None, sst: list[str]) -> str | None:
    # openpyxl writes non-ASCII as character references (&#8211; for the en-dash)
    t = _raw_text(attrs, body, sst)
    return None if t is None else unescape(t)


def _raw_text(attrs: str, body: str | None, sst: list[str]) -> str | None:
    if not body:
        return None
    if 't="s"' in attrs:
        v = re.search(r"<v>(.*?)</v>", body)
        i = int(v.group(1)) if v else -1
        return sst[i] if 0 <= i < len(sst) else None
    t = re.findall(r"<t[^>]*>(.*?)</t>", body, re.S)
    if t:
        return "".join(t)
    v = re.search(r"<v>(.*?)</v>", body)
    return v.group(1) if v else None


def parse_rows(xml: str, sst: list[str]):
    """{row number: (span, {col: (attrs, body)})} for every <row> in sheetData."""
    rows = {}
    for m in _ROW.finditer(xml):
        cells = {}
        for c in _CELL.finditer(m.group(2) or ""):
            ref = re.search(r'\br="([A-Z]+)\d+"', c.group(1)).group(1)
            cells[col_number(ref)] = (c.group(1), c.group(2))
        rows[int(m.group(1))] = (m.span(), cells)
    return rows


def style_of(attrs: str) -> str:
    m = re.search(r'\bs="(\d+)"', attrs)
    return f' s="{m.group(1)}"' if m else ""


def new_cell(ref: str, style: str, text: str) -> str:
    t = escape(text)
    space = ' xml:space="preserve"' if t != t.strip() or "\n" in t else ""
    return f'<c r="{ref}"{style} t="inlineStr"><is><t{space}>{t}</t></is></c>'


def edit_sheet(xml: str, sst: list[str], after: str, new_rows: list[dict]) -> tuple[str, list[str]]:
    rows = parse_rows(xml, sst)
    labels = {}
    last = 0
    for r, (_, cells) in rows.items():
        texts = {c: cell_text(a, b, sst) for c, (a, b) in cells.items()}
        if any(v not in (None, "") for v in texts.values()):
            last = max(last, r)
        if texts.get(0):
            labels[label_key(texts[0])] = r
    tmpl_row = labels.get(label_key(after))
    if tmpl_row is None:
        raise ValueError(f"style row {after!r} not found")
    tmpl = rows[tmpl_row][1]

    def style(col: int) -> str:
        if col in tmpl:
            return style_of(tmpl[col][0])
        return style_of(tmpl[max(tmpl)][0]) if tmpl else ""

    log, edits, nxt = [], {}, last
    for spec in new_rows:
        r = labels.get(label_key(spec["label"]))
        if r is None:
            nxt += 1
            r = nxt
            log.append(f"row {r}: add {spec['label']!r}")
        else:
            log.append(f"row {r}: update {spec['label']!r}")
        want = {0: spec["label"], **{int(k): v for k, v in spec["values"].items()}}
        edits[r] = want

    # Rebuild each touched row, keeping every existing cell it does not change.
    for r in sorted(edits, reverse=True):
        want = edits[r]
        span, cells = rows.get(r, (None, {}))
        if span:
            row_open = re.match(r"<row\b[^>]*?(/?)>", xml[span[0]:span[1]]).group(0)
            row_open = row_open[:-2] + ">" if row_open.endswith("/>") else row_open
        else:
            row_open = f'<row r="{r}">'
        out_cells = {}
        for c, (a, b) in cells.items():
            out_cells[c] = f"<c{a}/>" if b is None else f"<c{a}>{b}</c>"
        for c, text in want.items():
            ref = f"{col_letter(c)}{r}"
            st = style_of(cells[c][0]) if c in cells and style_of(cells[c][0]) else style(c)
            out_cells[c] = new_cell(ref, st, text)
        # spans="1:2" on an existing row would hide wider cells from some readers
        row_open = re.sub(r'\s+spans="[^"]*"', "", row_open)
        body = row_open + "".join(out_cells[c] for c in sorted(out_cells)) + "</row>"
        if span:
            xml = xml[:span[0]] + body + xml[span[1]:]
        else:
            # place before the first row with a higher number, else at the end
            later = [rs for rn, (rs, _) in rows.items() if rn > r]
            pos = min(s[0] for s in later) if later else xml.index("</sheetData>")
            if "<sheetData/>" in xml:
                xml = xml.replace("<sheetData/>", f"<sheetData>{body}</sheetData>")
            else:
                xml = xml[:pos] + body + xml[pos:]
    return xml, log


def rewrite(path: Path, after: str, new_rows: list[dict], apply: bool) -> list[str]:
    with zipfile.ZipFile(path) as z:
        part = property_part(z)
        sst = shared_strings(z)
        xml = z.read(part).decode("utf-8")
        new_xml, log = edit_sheet(xml, sst, after, new_rows)
        if not apply:
            return log
        fd, tmp = tempfile.mkstemp(suffix=".xlsx")
        with zipfile.ZipFile(tmp, "w") as out:
            for info in z.infolist():
                data = new_xml.encode("utf-8") if info.filename == part else z.read(info.filename)
                out.writestr(info, data)
    shutil.move(tmp, path)
    return log


def main() -> int:
    plan = json.loads(Path(sys.argv[1]).read_text())
    apply = "--apply" in sys.argv
    failed = 0
    for path, spec in plan.items():
        try:
            log = rewrite(Path(path), spec["after"], spec["rows"], apply)
            print(("WROTE " if apply else "would ") + Path(path).name, "|", "; ".join(log))
        except Exception as e:
            failed += 1
            print("FAILED", Path(path).name, type(e).__name__, e)
    print(f"{len(plan) - failed} ok, {failed} failed" + ("" if apply else " (dry run)"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
