"""Rebuild `listing_index_all` (and so the Active-only view `listing_index`) from Property_Cohost: every listing, Active and Inactive.

    python src/listing_index.py                    # DATABASE_URL
    python src/listing_index.py --db WEATHERED_URL
    python src/listing_index.py --dry-run          # read and match, write nothing

import_onboarding.py calls sync() at the end of every index-driven run, because
load() re-creates listings with fresh listing_ids and the link must follow.

Rows are matched to `listings` / `properties` on the folded nickname
(discover._norm), the same fold discover uses for status. Only rows with a value
in the `Listings` column (the channel listing, e.g. "SF-Bainbridge 11143") are
listings; rows without one are whole-property, entity or staff rows (Beachwood,
Yacinde HOA, Valta Realty) and are skipped.
"""

from __future__ import annotations

import argparse
import sys

import discover
from db import connect, describe, get_dsn
from fields import clean_value, label_key
from xlsx import open_workbook, sheet_rows


def read_cohost(path=discover.STATUS_XLSX) -> tuple[list[dict], list[str]]:
    """Listing rows of the Cohost-Property tab, and the names skipped (no Listings or no Status)."""
    wb = open_workbook(path)
    try:
        rows = sheet_rows(wb[discover.STATUS_SHEET])
    finally:
        wb.close()
    keys = [label_key(c) for c in rows[0]]
    col = {k: keys.index(k) for k in ("listing", "listings", "property", "type", "status")}

    out, skipped, seen = [], [], set()
    for row in rows[1:]:
        def cell(k):
            i = col[k]
            return clean_value(row[i]) if i < len(row) else None

        name = cell("listing")
        if not name:
            continue
        status = (cell("status") or "").strip().capitalize()
        if not cell("listings") or status not in ("Active", "Inactive"):
            skipped.append(name)
            continue
        key = discover._norm(name)
        if key in seen:
            raise ValueError(f"Property_Cohost lists {name!r} twice")
        seen.add(key)
        out.append({"listing": str(name).strip(), "property": cell("property"),
                    "status": status, "rental_type": cell("type")})
    return out, skipped


def sync(conn, dry_run: bool = False) -> dict:
    """Replace listing_index with Property_Cohost's current list. Caller need not commit."""
    rows, skipped = read_cohost()
    by_listing = {discover._norm(n): (lid, pid) for lid, pid, n in conn.execute(
        "select listing_id, property_id, nickname from listings where nickname is not null")}
    by_property = {discover._norm(n): pid for pid, n in conn.execute(
        "select property_id, nickname from properties")}

    for r in rows:
        lid, pid = by_listing.get(discover._norm(r["listing"]), (None, None))
        r["listing_id"] = lid
        r["property_id"] = pid or (by_property.get(discover._norm(r["property"]))
                                   if r["property"] else None)

    linked = {r["listing_id"] for r in rows if r["listing_id"]}
    report = {
        "rows": len(rows),
        "active": sum(r["status"] == "Active" for r in rows),
        "inactive": sum(r["status"] == "Inactive" for r in rows),
        "linked": len(linked),
        "skipped": skipped,
        "active_no_kdb": sorted(r["listing"] for r in rows
                                if r["status"] == "Active" and not r["listing_id"]),
        # Either of these means prune and Property_Cohost disagree.
        "inactive_in_kdb": sorted(r["listing"] for r in rows
                                  if r["status"] == "Inactive" and r["listing_id"]),
        "kdb_not_in_cohost": sorted(n for n, (lid, _) in by_listing.items()
                                    if lid not in linked),
    }
    if dry_run:
        return report

    conn.execute("delete from listing_index_all")
    conn.cursor().executemany(
        """insert into listing_index_all (listing, listing_id, property_id, property,
                                      status, rental_type)
           values (%(listing)s, %(listing_id)s, %(property_id)s, %(property)s,
                   %(status)s, %(rental_type)s)""",
        rows,
    )
    conn.commit()
    return report


def print_report(rep: dict, dry_run: bool) -> None:
    verb = "would write" if dry_run else "wrote"
    print(f"listing_index: {verb} {rep['rows']} listings "
          f"({rep['active']} Active, {rep['inactive']} Inactive), "
          f"{rep['linked']} linked to listings")
    if rep["active_no_kdb"]:
        print(f"  Active with no onboarding data ({len(rep['active_no_kdb'])}): "
              + ", ".join(rep["active_no_kdb"]))
    if rep["skipped"]:
        print(f"  skipped, no Listings or Status ({len(rep['skipped'])}): "
              + ", ".join(rep["skipped"]))
    for k, msg in (("inactive_in_kdb", "!! Inactive but still in listings"),
                   ("kdb_not_in_cohost", "!! in listings but not in Property_Cohost")):
        if rep[k]:
            print(f"  {msg}: " + ", ".join(rep[k]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="DATABASE_URL")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(f"-> {describe(get_dsn(args.db))}")
    with connect(args.db) as conn:
        rep = sync(conn, dry_run=args.dry_run)
    print_report(rep, args.dry_run)
    return 1 if rep["inactive_in_kdb"] or rep["kdb_not_in_cohost"] else 0


if __name__ == "__main__":
    sys.exit(main())
