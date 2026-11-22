"""Bring the Valta.ai feed files (Output_AI) up to the database. Dry run unless --apply.

    ./venv/bin/python tools/sync_output_ai.py           # plan -> out/output_ai_update_<date>.csv
    ./venv/bin/python tools/sync_output_ai.py --apply   # write the Drive files
    ... --replace-owners "Redmond 18641"                  # rewrite that feed's owner tab from the DB

Needs Drive and the database, so it runs on the user's machine. Rules, each learned on
the first run (2026-11-21):
  - A database value that is a bare link label ("Valta Link") never replaces a URL in the
    feed. Since 2026-11-21 the import stores the URL, so this only guards cells whose live
    sheet has no link behind them. A written URL also becomes the cell's hyperlink.
  - Numeric columns compare after parsing both sides: the database keeps 45 where the
    feed says "$45 Per stay", so a raw compare would strip the detail.
  - Nothing is blanked: a value the database lacks is kept and reported.
  - Formula cells are kept.
  - Owner phones differing only in punctuation are left: a shared owner row carries the
    last import's spelling, so "fixing" them flips the feeds back and forth.
  - Owners: only contact fields of owners matched BY NAME, never added, removed or
    replaced (the import drops unnamed owner columns, so the DB list is incomplete), and
    not at all for multi-workbook properties (Beachwood, Yacinde, OSBR cottages), whose
    database owners are the union of every unit's sheet.
"""
import sys, os, re, csv, decimal, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import openpyxl
from db import connect
import diff_sheets as ds
from fields import canonical_label, label_key, clean_value
from parse_workbook import _LISTING_COLUMNS
from fields import parse_money, parse_number, parse_int
KIND = {k: v[1] for k, v in _LISTING_COLUMNS.items()}
def parsed(f, v):
    kd = KIND.get(f)
    if v is None or kd in (None, "text"): return v
    return parse_money(v) if kd == "money" else parse_number(v) if kd == "number" else parse_int(v)

APPLY = "--apply" in sys.argv
# --replace-owners "<feed file stem>": rewrite that feed's owner tab from the database
# (owner decision, per file). Repeatable.
REPLACE_OWNERS = {sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--replace-owners"}
# Feeds with no database listing, left alone by the user's decision (2026-11-21).
IGNORE = {"Mercer 3627.xlsx", "Mercer 3627 ADU.xlsx", "Mercer 3627 Main.xlsx",
          "Sammamish 5124 -2.xlsx", "Bellevue 14507.xlsx"}
BASE = "/Users/ylin/Google Drive/My Drive/Data and Reporting/10-Valta AI/OnboardingTemplate/Output_AI"
ALIAS = {"Lynwood 17506": "Lynnwood 17506", "Seattle 7434 Whole": "Seattle 7434", "Bellevue 2323": "Bellevue 2323 Whole"}
MULTI = re.compile(r"Beachwood|Yacinde|Cottage|OSBR")
URL = re.compile(r'^(https?://|www\.|[a-z0-9.-]+\.(com|co|net|org)/)', re.I)
COL_LABEL = {v[0]: k for k, v in _LISTING_COLUMNS.items()}   # db col -> label_key

with connect("DATABASE_URL") as c:
    db = ds._load_db(c)
by_name = {ln: (p, ln) for (p, ln) in db["listings"]}
log, skipped, held = [], [], []

STUB = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex" xmlns:cx1="http://schemas.microsoft.com/office/drawing/2015/9/8/chartex" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" xmlns:x3Unk="http://schemas.microsoft.com/office/drawing/2010/slicer" xmlns:sle15="http://schemas.microsoft.com/office/drawing/2012/slicer"/>'  # an empty drawing part, for sheets whose rel points at a missing one
def load(path):
    """openpyxl load; a sheet rel pointing at a drawing missing from the archive gets an empty stub."""
    import io, zipfile, posixpath
    z = zipfile.ZipFile(path); names = set(z.namelist())
    need = []
    for n in names:
        if n.startswith("xl/worksheets/_rels/") and n.endswith(".rels"):
            for t in re.findall(rb'Target="([^"]+)"', z.read(n)):
                full = posixpath.normpath(posixpath.join("xl/worksheets", t.decode()))
                if "drawings/" in full and full not in names: need.append(full)
    if not need: return openpyxl.load_workbook(path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as w:
        for i in z.infolist(): w.writestr(i, z.read(i.filename))
        for n in need: w.writestr(n, STUB)
    buf.seek(0)
    return openpyxl.load_workbook(buf)

def link_loss(cur, new):
    return bool(cur and URL.match(str(cur).strip())) and new and not re.search(r'https?://|\.com', str(new))

def as_cell(v):
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v

for fn in sorted(os.listdir(BASE)):
    if not fn.endswith(".xlsx") or fn.startswith("~$") or fn in IGNORE: continue
    path = os.path.join(BASE, fn)
    wb = load(path)
    ws = wb["Property"]
    rows = list(ws.iter_rows(min_col=1, max_col=2))
    head = next(i for i, r in enumerate(rows) if label_key(r[0].value) == "field")
    bylabel = {}
    for r in rows[head + 1:]:
        if r[0].value is None: continue
        bylabel.setdefault(canonical_label(r[0].value), r[1]); bylabel.setdefault(label_key(r[0].value), r[1])
    nick_cell = bylabel.get("property nickname")
    nick = clean_value(nick_cell.value) if nick_cell else None
    k = by_name.get(ALIAS.get(nick, nick))
    if not k:
        skipped.append((fn, f"listing {nick!r} not in database")); continue
    changes = []
    if nick != k[1]:
        changes.append(("nickname", nick_cell, k[1]))
    want = {}
    for col in ds._LISTING_COLS:
        if col == "role": continue
        want[COL_LABEL[col]] = db["listings"][k][col]
    want.update(db["attrs"].get(k, {})); want.update(db["secrets"].get(k, {}))
    secret_fields = set(db["secrets"].get(k, {}))
    for f, new in want.items():
        cell = bylabel.get(f)
        cur = clean_value(cell.value) if cell is not None else None
        if ds._v(parsed(f, cur)) == ds._v(new): continue
        if new is None or new == "":
            if cur is not None: skipped.append((fn, f"{f}: kept file value, database is empty"))
            continue
        if link_loss(cur, new): continue
        if cell is not None and isinstance(cell.value, str) and cell.value.startswith("="):
            skipped.append((fn, f"{f}: formula kept")); continue
        if cell is None:
            skipped.append((fn, f"{f}: no row in feed file for it")); continue
        changes.append((f, cell, as_cell(new)))
    # owners: single-workbook properties only
    if not MULTI.search(k[0] + " " + k[1]):
        ow = wb["Owner"]
        orows = list(ow.iter_rows())
        oh = next(i for i, r in enumerate(orows) if label_key(r[0].value) == "field")
        targets, seen = {}, False
        for r in orows[oh + 1:]:
            key = label_key(r[0].value)
            if key == "preferred communication method":
                targets["comm_handle" if seen else "comm_method"] = r; seen = True
            elif key in ("full name", "email address", "phone number"):
                targets.setdefault({"full name": "full_name", "email address": "email", "phone number": "phone"}[key], r)
        if fn[:-5] in REPLACE_OWNERS:
            dbo = [o for o in db["owners"].get(k[0], []) if o["full_name"]]
            used = max([c.column for r in targets.values() for c in r[1:] if c.value not in (None, "")] + [1])
            for col in range(2, max(used, 1 + len(dbo)) + 1):
                o = dbo[col - 2] if col - 2 < len(dbo) else {}
                hdr = ow.cell(oh + 1, col)
                want_hdr = ("Owner" if col == 2 else f"Owner {col - 1}") if o else None
                if o and hdr.value in (None, "") or not o and hdr.value not in (None, ""):
                    changes.append(("owner header", hdr, want_hdr))
                for fld, r in targets.items():
                    cell = ow.cell(r[0].row, col)
                    if ds._v(clean_value(cell.value)) != ds._v(o.get(fld)):
                        changes.append((f"owner {col - 1} {fld} (replaced)", cell, o.get(fld)))
            targets = {}   # replaced wholesale; skip the by-name pass
        owners = {ds._v(o["full_name"]).lower(): o for o in db["owners"].get(k[0], []) if o["full_name"]}
        name_row = targets.get("full_name")
        filenames = set()
        for c in (name_row[1:] if name_row else []):
            nm = clean_value(c.value)
            if not nm: continue
            filenames.add(nm.lower())
            o = owners.get(nm.lower())
            if not o: continue
            for fld, r in targets.items():
                if fld == "full_name": continue
                cell = ow.cell(r[0].row, c.column); new = o.get(fld)
                if new and ds._v(clean_value(cell.value)) != ds._v(new):
                    # A shared owner row takes the LAST import's spelling, so a phone
                    # that differs only in punctuation would flip back and forth.
                    if fld == "phone" and re.sub(r"\D", "", str(cell.value or "")) == re.sub(r"\D", "", new):
                        continue
                    changes.append((f"owner {nm} {fld}", cell, new))
        if fn[:-5] not in REPLACE_OWNERS and (set(owners) - filenames or filenames - set(owners)):
            held.append((fn, sorted(filenames), sorted(owners)))
    for f, cell, new in changes:
        sec = f in secret_fields
        log.append((fn, k[1], f, "•••" if sec and cell.value else cell.value, "•••" if sec else new))
        cell.value = new
        if isinstance(new, str) and re.match(r"(?i)^https?://\S+$", new):
            cell.hyperlink = new     # keep the click target in step with the text
    if changes and APPLY:
        wb.save(path)

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", f"output_ai_update_{datetime.date.today()}.csv")
with open(out, "w", newline="") as f:
    w = csv.writer(f); w.writerow(["file", "listing", "field", "old", "new"]); w.writerows(log)
print(("APPLIED" if APPLY else "DRY RUN"), "cells:", len(log), "files:", len({x[0] for x in log}))
print("owner sets differ (not written):"); [print("  ", h[0], "file:", h[1], "db:", h[2]) for h in held if not MULTI.search(h[0])]
print("skipped:"); [print("  ", *s) for s in skipped]
