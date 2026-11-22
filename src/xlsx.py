"""Defensive xlsx reading for the onboarding workbooks.

Several of these files are damaged in ways that break openpyxl's defaults:

* Their `<dimension>` record claims a single cell. In read_only mode openpyxl
  trusts it, so iteration silently stops after one row — no error, just missing
  data. reset_dimensions() forces a real scan.
* Some reference drawing parts (`xl/drawings/drawing1.xml`) that are absent from
  the archive, so read_only=False raises KeyError during load. That rules out
  read_only=False as the default; read_only skips drawings entirely.
* Some hold cells pointing past the end of `xl/sharedStrings.xml`
  (`Cottage 7 Onboarding Sheets.xlsx`). openpyxl indexes that table directly in
  `WorkSheetParser.parse_cell`, so the read dies with a bare `IndexError: list
  index out of range`. Both readers share that code path, so switching readers
  is not a workaround — the table itself has to tolerate the overrun.
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook


class _LenientStrings(list):
    """A sharedStrings table where an out-of-range reference reads as blank.

    The referenced string is genuinely absent from the archive, so no reader can
    recover it. Returning "" loses that one cell instead of the whole workbook;
    `misses` counts the losses so they can be reported rather than assumed zero.
    """

    def __init__(self, source):
        super().__init__(source)
        self.misses = 0

    def __getitem__(self, index):
        try:
            return super().__getitem__(index)
        except IndexError:
            self.misses += 1
            return ""


def open_workbook(path: str | Path):
    return load_workbook(path, data_only=True, read_only=True)


def sheet_rows(ws) -> list[list]:
    """Every row of a worksheet, immune to a bogus dimension record."""
    ws.reset_dimensions()

    # Patched per sheet, not at load: read_only builds a fresh parser around
    # ws._shared_strings on every iteration, so replacing the list is enough.
    strings = getattr(ws, "_shared_strings", None)
    if strings is not None and not isinstance(strings, _LenientStrings):
        strings = _LenientStrings(strings)
        ws._shared_strings = strings

    rows = [list(r) for r in ws.iter_rows(values_only=True)]

    if strings is not None and strings.misses:
        wb = ws.parent
        wb._kdb_missing_strings = getattr(wb, "_kdb_missing_strings", 0) + strings.misses
        strings.misses = 0
    return rows


def missing_strings(wb) -> int:
    """Cells dropped so far because sharedStrings.xml was short."""
    return getattr(wb, "_kdb_missing_strings", 0)


def sheet_hyperlinks(path: str | Path, title: str) -> dict[tuple[int, int], str]:
    """External hyperlink targets on one sheet, keyed (row, col) 0-based like sheet_rows().

    read_only mode never exposes `cell.hyperlink`, and a link cell's VALUE is only
    its display text ("Valta Link", "3D Link"). Importing the value alone stored
    378 labels where URLs belonged (2026-11-21). So the sheet XML and its rels
    are read directly: <hyperlink ref="B8" r:id="rId1"/> -> Target="https://...".
    Internal links (a `location` into the workbook, no r:id) are skipped.
    """
    import posixpath
    import re
    import zipfile
    from openpyxl.utils.cell import range_boundaries

    out: dict[tuple[int, int], str] = {}
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())

        def rels_of(part: str) -> dict[str, tuple[str, str]]:
            d, f = posixpath.split(part)
            rp = posixpath.join(d, "_rels", f + ".rels")
            if rp not in names:
                return {}
            got = {}
            for m in re.finditer(r"<Relationship\b[^>]*>", z.read(rp).decode("utf8", "ignore")):
                t = m.group(0)
                i = re.search(r'\bId="([^"]+)"', t)
                g = re.search(r'\bTarget="([^"]*)"', t)
                mode = re.search(r'\bTargetMode="([^"]+)"', t)
                if i and g:
                    got[i.group(1)] = (g.group(1), mode.group(1) if mode else "")
            return got

        wb_xml = z.read("xl/workbook.xml").decode("utf8", "ignore")
        sheet_rid = None
        for m in re.finditer(r"<sheet\b[^>]*>", wb_xml):
            t = m.group(0)
            n = re.search(r'\bname="([^"]+)"', t)
            r = re.search(r'\br:id="([^"]+)"', t)
            if n and r and _unescape(n.group(1)) == title:
                sheet_rid = r.group(1)
        if sheet_rid is None:
            return out
        target = rels_of("xl/workbook.xml").get(sheet_rid, ("", ""))[0]
        part = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        if part not in names:
            return out
        rels = rels_of(part)
        for m in re.finditer(r"<hyperlink\b[^>]*>", z.read(part).decode("utf8", "ignore")):
            t = m.group(0)
            ref = re.search(r'\bref="([^"]+)"', t)
            rid = re.search(r'\br:id="([^"]+)"', t)
            if not (ref and rid) or rid.group(1) not in rels:
                continue
            url = _unescape(rels[rid.group(1)][0]).strip()
            if not url:
                continue
            c1, r1, c2, r2 = range_boundaries(ref.group(1))
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    out.setdefault((r - 1, c - 1), url)
    return out


def _unescape(s: str) -> str:
    from xml.sax.saxutils import unescape
    return unescape(s, {"&quot;": '"', "&apos;": "'"})
