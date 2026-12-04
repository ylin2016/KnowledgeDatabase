"""CLI: load onboarding data into Postgres, using the index as the structure.

    python src/import_onboarding.py --dry-run          # resolve + parse, no writes
    python src/import_onboarding.py                    # every Active property
    python src/import_onboarding.py --property Beachwood
    python src/import_onboarding.py --dir inputs/      # loose workbooks, no index
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import traceback
from pathlib import Path

import discover
import listing_index
from build import build
from db import connect, describe, get_dsn
from load_db import load
from parse_workbook import parse


def _entries_from_dir(directory: str) -> list[dict]:
    """Treat each loose workbook as its own property — used without the index."""
    out = []
    for p in sorted(Path(directory).glob("*.xlsx")):
        if p.name.startswith("~$"):
            continue
        out.append({
            "property": p.stem,
            "folder": None,
            "listings": [{"name": p.stem, "term": None, "file": p.name,
                          "folder": None, "path": p, "reason": None}],
            "_loose": True,
        })
    return out


PRUNE_LIMIT = 10   # more deletions than this in one run needs --yes-prune


def prune(conn, active: set[tuple[str, str]], dry_run: bool) -> list[tuple[str, str | None]]:
    """Delete what the index no longer marks Active. Returns what was (or would be) removed.

    The database holds Active listings ONLY, so every query answers for listings
    under management without a status filter. load() rebuilds one property's
    listings, but nothing removes a listing whose property is not re-imported, nor a
    property that has no Active listing left; this does both. Listing rows are matched
    by (property, listing) nickname; attrs and secrets cascade. Owners left linked to
    no property are deleted too.
    """
    rows = conn.execute(
        "select p.property_id, p.nickname, l.listing_id, l.nickname "
        "from properties p left join listings l using (property_id)"
    ).fetchall()
    active_props = {p for p, _ in active}
    gone_props = sorted({(pid, p) for pid, p, _, _ in rows if p not in active_props})
    gone_listings = sorted({
        (lid, p, l) for pid, p, lid, l in rows
        if lid is not None and p in active_props and (p, l) not in active
    })
    removed = [(p, None) for _, p in gone_props] + [(p, l) for _, p, l in gone_listings]
    if dry_run:
        return removed
    for lid, _, _ in gone_listings:
        conn.execute("delete from listings where listing_id = %s", (lid,))
    for pid, _ in gone_props:
        conn.execute("delete from properties where property_id = %s", (pid,))
    # Unconditional: a re-import that drops an owner from a sheet (or a column
    # that turns out not to be an owner) orphans that owner with nothing removed.
    conn.execute(
        "delete from owners o where not exists "
        "(select 1 from property_owners po where po.owner_id = o.owner_id)"
    )
    conn.commit()
    return removed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--property", action="append", help="import only these properties")
    ap.add_argument("--dir", help="import loose .xlsx files, ignoring the index")
    ap.add_argument("--dry-run", action="store_true", help="parse only; write nothing")
    ap.add_argument("--limit", type=int, help="stop after N properties")
    ap.add_argument(
        "--db", default="DATABASE_URL",
        help="which .env connection string to write to (default DATABASE_URL)",
    )
    ap.add_argument(
        "--yes-prune", action="store_true",
        help=f"allow removing more than {PRUNE_LIMIT} non-Active properties/listings in one run",
    )
    args = ap.parse_args()

    entries = _entries_from_dir(args.dir) if args.dir else discover.plan()
    # Every index-driven run, even --property, prunes against the WHOLE index.
    active = None if args.dir else {
        (e["property"], l["name"]) for e in entries for l in e["listings"]
    }
    if args.property:
        wanted = {p.lower() for p in args.property}
        entries = [e for e in entries if e["property"].lower() in wanted]
    if args.limit:
        entries = entries[: args.limit]
    if not entries:
        print("nothing to import")
        return 1

    n_listings = sum(len(e["listings"]) for e in entries)
    # Which database is being written to is never implied — more than one Neon
    # project carries this schema.
    target = (
        " — DRY RUN, no writes" if args.dry_run
        else f" -> {describe(get_dsn(args.db))}"
    )
    print(f"{len(entries)} properties / {n_listings} listings{target}\n")

    ok, failed, all_notes = [], [], []
    cache: dict[Path, dict] = {}
    conn = None if args.dry_run else connect(args.db)
    try:
        for entry in entries:
            try:
                parsed, notes = build(entry, cache)
                filled = sum(1 for l in parsed["listings"] if l.get("_matched"))
                for l in parsed["listings"]:
                    l.pop("_matched", None)

                if args.dry_run:
                    stats = {
                        "nickname": parsed["property"]["nickname"],
                        "owners": len(parsed["owners"]),
                        "listings": len(parsed["listings"]),
                        "attrs": sum(len(l["attrs"]) for l in parsed["listings"]),
                        "secrets": sum(len(l["secrets"]) for l in parsed["listings"]),
                    }
                else:
                    paths = [l["path"] for l in entry["listings"] if l["path"]]
                    mtime = max(
                        (dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc)
                         for p in paths),
                        default=None,
                    )
                    stats = load(conn, parsed, source_modified_at=mtime)
                    conn.commit()

                gap = "" if filled == stats["listings"] else \
                      f"   <- {stats['listings'] - filled} listing(s) with no workbook data"
                print(
                    f"  ok  {stats['nickname'][:30]:32} "
                    f"owners={stats['owners']} listings={stats['listings']} "
                    f"attrs={stats['attrs']:4} secrets={stats['secrets']:3}{gap}"
                )
                ok.append(stats)
                all_notes += [(stats["nickname"], n) for n in notes]

            except Exception as e:
                if conn is not None:
                    conn.rollback()
                failed.append((entry["property"], e))
                print(f"  FAIL {entry['property']}: {type(e).__name__}: {e}")
                # Full traceback: a truncated one hides the line that raised,
                # which is the only part worth reading.
                traceback.print_exc()
        if active:
            # Dry run still needs a connection to see what would go.
            pconn = conn or connect(args.db)
            try:
                would = prune(pconn, active, dry_run=True)
                if len(would) > PRUNE_LIMIT and not args.yes_prune:
                    print(f"\nPRUNE REFUSED: {len(would)} would be removed (> {PRUNE_LIMIT}); "
                          f"check the index, then re-run with --yes-prune")
                    failed.append(("prune", "refused"))
                else:
                    removed = would if args.dry_run else prune(pconn, active, dry_run=False)
                    verb = "would remove" if args.dry_run else "removed"
                    print(f"\nno longer Active, {verb} {len(removed)}:" if removed
                          else "\nno longer Active: none")
                    for p, l in removed:
                        print(f"  {p}" + (f" / {l}" if l else "   (whole property)"))
                # load() gave re-imported listings new listing_ids; relink.
                rep = listing_index.sync(pconn, dry_run=args.dry_run)
                print()
                listing_index.print_report(rep, args.dry_run)
            finally:
                if conn is None:
                    pconn.close()
    finally:
        if conn is not None:
            conn.close()

    print(f"\n{len(ok)} properties imported, {len(failed)} failed")
    if ok:
        print(
            f"totals: listings={sum(s['listings'] for s in ok)} "
            f"attrs={sum(s['attrs'] for s in ok)} "
            f"secrets={sum(s['secrets'] for s in ok)}"
        )
    if all_notes:
        print(f"\nnotes ({len(all_notes)}):")
        for prop, note in all_notes:
            print(f"  {prop}: {note}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
