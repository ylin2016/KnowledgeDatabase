# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Ingests Valta's per-property **Property Onboarding** workbooks from Google Drive into a
**Neon-hosted Postgres** database, so property facts (access, WiFi, utilities, cleaning,
maintenance) are queryable instead of scattered across dozens of xlsx files.

## Which database

**Two** Neon projects are kept in sync, both loaded from the same import:

| `.env` key | Project | Endpoint |
|---|---|---|
| `DATABASE_URL` | `bold-shadow-32986422` ("Listing Knowledge Database", org Valta Realty) | `ep-twilight-grass-axuzl5tw` |
| `WEATHERED_URL` | `falling-voice-12713841` | `ep-weathered-dream-axp1hcow` |

`--db <key>` selects the target and every write prints the endpoint first, so nothing lands
in a database by default. Loading both is two runs of the same command; they are compared by
row count afterwards, not assumed equal.

`falling-voice-12713841` once showed "project not found" in the console and was written off as
abandoned. It is reachable and connects fine — the schema was there, empty. Do not re-add that
note; check with the query below before believing any claim about which project is live.

`neon_auth.*` tables live alongside in this project and are unrelated to this pipeline.
Leave them alone.

To confirm which database a session is actually attached to:

```sql
select current_setting('neon.project_id'), current_setting('neon.endpoint_id');
```

## Commands

`./kdb <script.py> [args]` runs a `src/` script under the project venv from any directory.
Plain `python src/...` picks up the system interpreter, which has no psycopg — that
`ModuleNotFoundError` means the wrong interpreter, not a broken install.

```bash
./kdb import_onboarding.py --dry-run           # the common case

./kdb db.py                                    # connectivity + table list
./kdb discover.py [substring]                  # Active listings + the workbook each resolved to
./kdb inspect_index.py                         # columns and sample rows of the index sheet
./kdb inspect_missing.py                       # for unresolved listings, what is actually on disk
./kdb parse_workbook.py X.xlsx                 # parse one workbook, write nothing

./kdb import_onboarding.py --dry-run           # parse everything, write nothing
./kdb diff_sheets.py > out/diff_sheets_<date>.txt  # every value, sheet vs both DBs; writes nothing
./kdb import_onboarding.py                     # -> DATABASE_URL
./kdb import_onboarding.py --db WEATHERED_URL  # the second project
./kdb import_onboarding.py --property OSBR     # one property
./kdb import_onboarding.py --dir inputs/       # loose xlsx, ignoring the index

./kdb reset_db.py --db DATABASE_URL --yes      # delete all rows, keep the schema

# (Re)apply schema — every statement is idempotent (create ... if not exists).
./venv/bin/python -c "
import sys; sys.path.insert(0,'src')
from db import connect, ROOT
with connect() as c: c.execute((ROOT/'schema.sql').read_text()); c.commit()"
```

Import output goes to `out/`, which is gitignored — it contains live property data.

`psql` is installed via `brew install libpq` (keg-only, so `/opt/homebrew/opt/libpq/bin/psql`).
`src/db.py` remains the path of least resistance.

Import is idempotent per property: `load_db.load()` deletes and rebuilds that property's
listings (attrs and secrets cascade), so a field deleted from a workbook disappears from the
database instead of lingering. Re-running the whole import is always safe.

**The database holds Active listings only (decided 2026-12-03).** "Active" = under management.
Status comes from `Claude_projects/shared/reference/Property_Cohost.xlsx`, tab `Cohost-Property`,
column `Status` (its `Logs` tab records each change); the index's `Status` column is used only for
a listing Property_Cohost does not name (`discover.listing_status()`; a missing file raises rather
than fall back). The index had drifted on 8 listings. First applied 2026-12-03: removed Bellevue
1420 / 2243 / 242 / 701, Redmond 11641, Sammamish 5124 (5124-1), Seattle 1424C / 4201; added
Mercer 3627 Lower. Redmond 11641 said Active against its 11-01 log line; the user confirmed
Inactive and the cell was fixed. Totals after: 62 / 82 / 104 / 3754 attrs / 1053 secrets, both. There is deliberately no status column: every query and connector
tool answers for managed listings with no filter to forget. Every index-driven import (even
`--property X`) ends by pruning against the WHOLE index: listings no longer Active, properties
with no Active listing left, and owners linked to no property are deleted. `--dry-run` shows what
would go; more than 10 removals in one run is refused without `--yes-prune` (a broken index read
must not empty the database). To take a listing out of the database, set it Inactive in
Property_Cohost and run any import, in both projects.

**`listing_index_all` is the one exception: every listing Property_Cohost names, Active and
Inactive (added 2026-12-03).** Searchers read the VIEW `listing_index` = `listing_index_all where
status = 'Active'`: the user's rule is that a search returns Active listings unless the person asks
for inactive ones, and putting the filter under the obvious name binds every client, including the
claude.ai "Valta Knowledgebase" connector, which reads these tables generically. Row-level security
was tried first and dropped: `neondb_owner` has BYPASSRLS. The MCP server's `list_listings(status=
"Active"|"Inactive"|"all")` and its instructions carry the same rule. Columns: `listing` (PK, the Property_Cohost name), `listing_id`, `property_id`,
`property`, `status` (Active/Inactive), `rental_type` (Property_Cohost `Type`: STR / LTR / Mixed /
STR_cleaningOnly). It carries no data beyond that, so the Active-only rule still holds for the
tables with content. `src/listing_index.py` rebuilds the table, and every index-driven import calls it after
the prune, because `load()` re-creates listings with NEW listing_ids (the FKs are `on delete set
null`, so a stale link reads NULL rather than wrong). Matching is on `discover._norm` nicknames.
Only rows with a value in Property_Cohost's `Listings` column (the channel listing,
`SF-Bainbridge 11143`) are read; the 25 without one are whole-property, entity or staff rows
(Beachwood, OSBR, Seattle 10057, Yacinde HOA, Elektra units, Valta Realty, …) and are skipped
(user rule 2026-12-03). Load: 161 rows (125 Active, 36 Inactive). Kirkland 10925 was added the same day (it had a sheet
but no index rows): 3 PropertyFolder rows written, and the sheet's Property Nickname row renamed
from "10925 Kirkland Main / 10923 Kirkland Lower / 10925 Garage Upper" to the Property_Cohost names
Main / Lower / ADU, because build matches sheet columns to listings by name. After: 107 linked =
every `listings` row; the 18 Active rows with no listing_id (Yacinde/Timesharing units, Burien
14407) have no onboarding sheet. Totals 63 / 81 / 107 / 3776 attrs / 1061 secrets, both (owners 84 → 81 after the non-owner-column fix below). Only listing_index applies the
`Listings` filter; `discover.listing_status()` (the import's status source) reads every row. The run prints `!!` and exits 1 if an Inactive listing is still in
`listings` or a `listings` row is missing from Property_Cohost.

That idempotence is keyed on `properties.nickname`, which is why it cannot clean up after a
change in *shape*. When OSBR's cottages became listings under one property, the 20 old
`Cottage 1` / `Beachwood 4` / `Bellevue 2323 Main` property rows stopped being written to and
survived every re-import. `reset_db.py` exists for exactly that; re-import alone will not fix
a nickname that no longer occurs.

## The index defines the structure, not the workbooks

`Cohost_Property_PPTs_Locations.xlsx`, sheet `PropertyFolder`, is authoritative.
Columns: `Property.folder`, `Listings`, `Property`, `Term`, `Status`, `File` —
**one row per listing**, not per property.

Two arrangements both occur, so neither can be assumed:

| Property | Listings | Workbooks |
|---|---|---|
| `Beachwood` | `Beachwood 1` … `Beachwood 10` | ten, one per listing |
| `Bellevue 14507` | `U1`, `U2`, `U3` | one, shared |

A `/` inside `Property.folder` is **ambiguous** — three different things, distinguishable only
by looking at the disk:

| Cell | Meaning |
|---|---|
| `… (OSBR)/Cottage 1`, `… Beachwood …/Unit 1` | a real subdirectory holding that listing's workbook |
| `… 710 N 97th St. - Isabell/710 ADU` | no such directory; the workbook is in the parent |
| `… Scott & Debra/Unit E1 - live 7/17/26` | part of the directory's own name |

So `discover.descend()` treats every `/` as a *candidate* boundary and tries the longest run
first: a name that exists as written beats any split of it. Prefix guessing is allowed only on
a lone trailing segment — otherwise the parent folder prefix-matches the whole cell and eats
the subdirectory it was supposed to lead to. It returns `(deepest dir, leftover)`; a leftover
like `710 ADU` is the signal to search the parent.

The third case is not cosmetic: POSIX forbids `/` in a filename, so Drive stores that folder as
`Unit E1 - live 7:17:26` and Finder renders the `:` back as `/`. `_norm()` folds `:` to `/` so
the index text and the real name compare equal.

Never split the cell eagerly. Stripping after the first `/` appears to work only because
`resolve_file` then `rglob`s the whole property tree — which is how archived copies win over
the live sheet.

`src/build.py` joins the two: the index supplies each listing's identity and `Term`; the
workbook supplies field values, matched to a listing by nickname. Every Active index listing
gets a `listings` row even when its workbook is missing or has no column for it — an empty
row is countable, a dropped one is invisible.

`listings.role` is inferred, not recorded anywhere: a listing whose bedrooms and sleeps equal
the sum of the other listings' is the whole property (`main`). Column order is NOT evidence —
`Bellevue 2323` puts the combined listing third. Properties with no such listing (Beachwood's
ten independent units) get **no** `main` at all, which the schema permits; do not promote an
arbitrary one to fill the gap.

## Reading the source files

Workbooks live on the local Google Drive Desktop mount. `/Users/ylin/Google Drive` is a
**symlink** into `~/Library/CloudStorage/GoogleDrive-billing@valtarealty.com`, which macOS
protects with TCC — reading it requires **Full Disk Access** for the host app. Without it
every path under there fails with `Operation not permitted`, which looks like a missing file
but is not. The R reporting scripts work because RStudio already holds that grant.

Scope comes from `Cohost_Property_PPTs_Locations.xlsx`, sheet `PropertyFolder`, filtered to
`Status == 'Active'` with a non-empty `File` — the same filter the R scripts use, so both
cover the same properties. `src/discover.py` then looks for `*onboarding*.xlsx` under
`** Properties ** -- Valta/<Property.folder>/`, skipping `ZZZ_`, `~$`, "Do not use", and
template copies, and picks the most recently modified match.

## Source data shape — the thing to get right

One workbook per property, three tabs. **Values run horizontally, one column per object** —
this is the single most important fact about the source format:

| Tab | Layout | Handling |
|---|---|---|
| Summary | `A=Field, B=Value` | **Derived — do not import.** Reproduced by the `listing_summary` view. |
| Owner Client Info | `A=Field, B=Owner, C=Owner 2, …` | → `owners` + `property_owners` |
| Property Info | `A=Field, B=Main listing, C=Child listing 1, …` | → `listings` + `listing_attrs` + `listing_secrets` |

**A property is not a listing.** `Seattle 10057` has three Property Info columns — Whole /
Lower / Upper — sharing an address but with different cleaning fees, door codes, and bed
counts. Anything keyed per-property will silently collapse them.

Field labels are hierarchical: `Maintenance – WiFi – Internet password` →
`category / subcategory / label`. Note the **en-dash**; separator and spacing vary across
template versions, so always match on a normalized label, never a literal string.

Workbook filenames come in four incompatible generations (`{Place} {Number} Onboarding
Sheets.xlsx`, `Property Onboarding {Address}.xlsx`, `Property Onboarding-Yacinde {Unit}.xlsx`,
`{Place} {Number} Valta_Client_Onboarding.xlsx`), each with a slightly different field set —
which is why the long-tail fields live in `listing_attrs` rather than as columns.

## Secrets handling — non-negotiable

The workbooks contain live credentials: door/lockbox codes, WiFi passwords, utility portal
logins, security-camera logins.

Fields listed in `config/sensitive_fields.yml` go to **`listing_secrets`**, encrypted with
`pgp_sym_encrypt()` under `SECRETS_KEY`. Everything else goes to `listing_attrs` as plaintext.

Template generations spell the same field differently, so one field can fragment into several
labels — which splits `search` results and makes `get_secret` miss. `fields._LABEL_ALIASES`
folds the known spellings to one canonical name, applied by `canonical_label()` in
`_parse_listings`. The backup door code was consolidated this way on 2026-09-27:
`Backup Code` (96 workbooks) and `Guest Backup Code` (Yacinde) now store as
**`Maintenance - Access - Guest Access Backup Code`** — 86 rows under one label in both
projects. Only fold labels that are genuinely the same field: verified first that no workbook
of the 98 contains more than one of the three spellings, so nothing could be merged away.
Alias it in `fields.py`, and keep `is_sensitive` checking BOTH the raw and canonical label so
a workbook using an old spelling can never fall through to plaintext.

Deliberately NOT in `label_key`/`normalize_label`: `discover.py` runs `label_key` over the
INDEX's column headers, and folding aliases there would reach index parsing.

The source workbooks were then brought in line on 2026-09-27 (`tools/edit_label.py`): all 96
say `Guest Access Backup Code`, and in the 53 whose archive openpyxl can load, the row moved
from 45 to 42 so it sits with the other Guest Access fields (41 code / 42 backup / 43 location).
The other 43 keep it at row 45 — see below. The alias makes both layouts parse identically, so
this changed nothing downstream: a full `--dry-run` still matched both databases exactly.

**Editing these workbooks: openpyxl is only safe on some of them.**
`tools/edit_label.py` therefore has two paths, and the rule is that anything touching all 96
must not require the full reader.

- `rename()` rewrites the one shared string through raw zip surgery, copying every other entry
  byte-for-byte. It works on all 96 and preserves drawings, data validations and `xl/metadata`.
  It resolves the label **via the A-column cell's `t="s"` index**, not by text search: the
  shared-string table often holds duplicate copies of the same label (one file has it at si#69
  and si#182 with only #182 referenced), so a text match is ambiguous and editing an orphan
  would report success while changing nothing. It refuses if the `si` is shared with any other
  cell, which would rename an unrelated cell too.
- `move_row()` uses openpyxl and so only runs on the 53 loadable files. Its save **drops**
  `xl/drawings/drawing1-3.xml`, both `worksheets/_rels`, and `xl/metadata` (18 zip entries ->
  12). Verified safe here only because those drawings are empty 775-byte stubs with zero
  anchored shapes — check that again before reusing it. Data validations, merged cells and
  dimensions do survive.

- `SECRETS_KEY` lives in `.env` and is **never** written to the database — a Neon dump alone
  does not expose these values. Do not add it to a table, a migration, or a default. The
  corollary: lose the key and all 1057 encrypted values are gone for good, in both projects,
  recoverable only by re-importing from Drive.
- Always go through `src/secrets_io.py`; it passes the key as a bind parameter per call.
- When adding a field to the template, decide plaintext vs. encrypted **before** first import —
  a value written to `listing_attrs` has already leaked into backups and query logs.

`.env` is covered by `Claude_projects/.gitignore`; `.env.example` is the tracked template.

## MCP server

Tools are defined once in `src/kdb_tools.py` and served over two transports:

| | |
|---|---|
| `src/mcp_server.py` | stdio, local. Wired into the Claude desktop app via `mcpServers` in `~/Library/Application Support/Claude/claude_desktop_config.json`, and into Claude Code here via `.mcp.json`. |
| `src/http_server.py` | streamable HTTP, remote. The shared Valta connector — per-person tokens, deployed. See `REMOTE_MCP.md`. |

Restarting the app is what picks up a stdio config change; editing the file
mid-session does nothing.

Neither sandbox can reach Neon — the desktop VM cannot resolve `neon.tech` and
the cloud container has no route to port 5432 — so anything needing a live query
has to run on the Mac or on the deployed server. A tool that fails only with a
DNS or connection error in a sandbox is not broken.

Tools are shaped queries, not table access, because the schema misleads: a caller that treats
a property as a listing collapses `Seattle 10057`'s Whole/Upper/Lower into one answer, and raw
table access would drag `listing_secrets` into questions that never asked for a credential.

| Tool | |
|---|---|
| `list_properties` / `get_property` | the property → listing structure |
| `get_listing` | one listing's plaintext fields + the NAMES of its secret fields |
| `search` | trigram search over labels and values — the usual entry point |
| `list_secret_fields` | which credentials exist, never their values |
| `get_secret` | decrypts ONE credential; requires both listing and label |
| `sql` | a single SELECT/WITH in a read-only transaction |

`get_secret` needs `SECRETS_KEY`, so the server inherits `.env` through `src/db.py` and the
key never reaches the client. `KDB_MCP_DB` picks the target (default `DATABASE_URL`).

**Credentials: encrypted at rest, decrypted only through the connector (decided 2026-11-09).**
The user wants codes encrypted in storage AND readable when they ask through the Claude
connector — never plaintext in `listing_attrs`, which would expose them to `search`, `sql` and
every backup.

- `get_secret` is registered only when `KDB_MCP_SECRETS=1`; unset or anything else leaves it
  out, in both `mcp_server.py` and `http_server.py`. The default is off so a new setup starts
  locked; the user's configs turn it on: `.mcp.json` sets `1`, and `deploy_mcp.sh` uploads
  `SECRETS_KEY` and sets `KDB_MCP_SECRETS=1` on Vercel.
- Remote: once on, each token's `secrets` flag still decides who may decrypt. The first token
  (`yi`, the user's) is created with `secrets: true`; give everyone else `false` unless they
  need door codes.
- Still one credential per call (listing + label), and `diff_sheets.py` compares decrypted
  values but prints only `•••`.

The read-only guard on `sql` is belt and braces — a regex for SELECT/WITH, a rejection of a
second statement, and `set transaction read only` so a write fails at the server rather than
on trust.

## Schema notes

- `listings.role` is `main` or `child`; a partial unique index enforces exactly one `main`
  per property. `ordinal` 0 = main, 1..n = child, matching column order in the tab.
- `listing_attrs` carries a `gin_trgm_ops` index on `value`, so free-text questions
  ("which houses trip the circuit breaker?") are indexed rather than full scans.
- `pgcrypto`, `pg_trgm` installed. `vector` 0.8.6 is available but unused — semantic search
  over `listing_attrs` would not require moving off Neon.
- Deleting a property cascades to listings, attrs, and secrets.

## Checking for changes — `diff_sheets.py`

Builds every Active property exactly as the import would, then compares it value by value
with BOTH databases (property fields, owners, listing columns, attrs, secrets). Secrets are
compared decrypted and reported only as `•••`. It writes nothing to the database; each run
also writes `out/diff_sheets_<datetime>.csv`, timestamped so a rescan after an import does
not overwrite the record of what that import changed. It ends with a NEEDS UPDATE list and
the exact `import_onboarding.py` command.

Change classes, and why they are kept apart:

- **real**: someone edited the sheet. Import.
- **format**: only a number's spelling moved (`1234.0` -> `1234`). The database copy is the
  wrong one, and a door code that reads `1234.0` is wrong to whoever looks it up, so import.
  Since 2026-11-08 `fields.clean_value` turns a whole-number float cell into an int before
  stringifying, so a code reads `1234` whether the cell was saved as text or as a number.
  Before that, the stored spelling flipped with whoever last saved the sheet (seen on
  2026-11-08: edits after the 11-06 import turned text cells back into number cells).
- **owner repair**: the stored phone is the broken one (`7.3…E9`, `2489349770.0`) and the
  sheet now reads correctly. Import.
- **owner shared**: owners are ONE row per name+email, shared by every property they own.
  When two workbooks spell the same phone differently, the last import wins and the rest
  differ for ever. Not a reason to import; never "fix" it by re-importing in a loop.
- **blocked**: `WOULD BLANK` (a populated listing would be rebuilt empty) and
  `OWNER PHONE BAD` (the phone cell is numeric and reads `7.32237617E9`; importing writes
  that into the shared owner row, breaking that owner's phone on every property).

2026-11-06 scan: 21 properties re-imported into both projects (18 real, 3 format-only:
Elektra access codes/lock type, Seattle 7434 locks + cameras, Seattle 1623, Shoreline,
Hoodsport, Lynnwood cleaning cost, etc.). Rescan clean apart from blocked `Beachwood`
(Jing Zhou's phone) and `Redmond 18641` (two owner phones, already stored as `2.13…E9`)
— fix those cells to text in the workbook, then import. Before/after reports are in
`out/diff_sheets_2026-11-06_*`. Totals after: 69 / 89 / 111 / 3908 attrs / 1106 secrets,
identical in both.

2026-11-08: `Redmond 18641` phones fixed in the sheet and imported. After the
`clean_value` fix, imported `Bellevue 15746`, `Lynnwood 17506` (cleaning cost and utility
accounts back in the sheet), `Seattle 10057`, `Seattle 7434`, `Shoreline 15510` (utility
accounts) and `Yacinde` (E3 codes) into both. No owner phone is stored in E-notation.
Still blocked: `Beachwood` — Jing Zhou's phone is numeric in units 1, 2 and 3 (units 4–10
do not list Jing Zhou). Totals: 69 / 89 / 111 / 3908 attrs / 1111 secrets, both projects.

2026-11-09: `Seattle 906` showed `WOULD BLANK` — its Drive folder was renamed `… 101st St …` ->
`… 101 St …`. Fixed in the index (PropertyFolder A113/A114, plus Cohost_Property_PPTs B97/B98
and the folder part of the D97/D98 pptx paths) by rewriting only the two sheet XMLs; the index
has no sharedStrings.xml — its text is inline, so `edit_label.rename()` does not apply to it.
Rescan then matched both databases with no import needed. Same failure class as Yacinde B1-B4:
a folder rename on Drive is invisible until a scan says WOULD BLANK.

2026-11-09: `Beachwood` unblocked. Jing Zhou's phone in units 1, 2, 3 was a TEXT cell
(Owner!C6) holding the literal string `7.32237617E9`, not a number — `clean_value` cannot
repair that. Rewrote its one shared string (referenced by that cell only) to
`(732) 237-6170`, via zip surgery on `sharedStrings.xml`. The database already held that
spelling, so the rescan matched with no import. Every property is now current against its
sheet in both projects; the only remaining differences are owner-spelling drift.

2026-11-21: imported 11 into both — Elektra 703/809/1004/1108/1115/1203/1212/1305/1413 (backup
lockbox location, all nine), Redmond 7579 (HOA login), Seattle 9021 (circuit breaker added).
`Lynnwood 17506` imported too, by the user's decision (accepted 2026-11-21 — do not re-flag
it). Every scan
afterwards showed only owner-spelling drift (Bainbridge 11143, Microsoft 14615-D303, and
Shoreline 15510, which now differs because the Lynnwood import respelled a shared owner's
phone). Totals: 69 / 88 / 111 / 3909 attrs / 1112 secrets, both projects (3910 attrs after the
hyperlink re-import below).

## The Valta.ai feed files — `tools/sync_output_ai.py`

`Data and Reporting/10-Valta AI/OnboardingTemplate/Output_AI/` holds one feed workbook per listing
(Owner + Property tabs, same labels as the onboarding sheets), generated by the R script
`OnboardingTemplate/Step5_RewriteFile_fromUpdatedCombined.R`. They are a COPY and go stale as the
live sheets are edited. `tools/sync_output_ai.py` brings them up to the database (dry run by
default, `--apply` writes; the plan goes to `out/output_ai_update_<date>.csv`, secrets masked).
Its docstring lists the rules; every one of them stopped a wrong write on the first run.

2026-11-21: 177 cells in 55 files (Elektra lockbox/access codes, Yacinde access type `Lynx` and
rental type, circuit breakers, WiFi, utility accounts, owner contact fields, three nickname typos
such as `Lynwood 17506`). Not written, by design: Redmond 18641 and Seattle 10057's owner SETS
differ from the database (the feed names different owners) — an owner change
is decided by a person; Mercer 3627 (3 files), Sammamish 5124-2 and Bellevue 14507 have no
database listing.

**Hyperlinks: the import reads the link, not just its text (fixed 2026-11-21).** A cell like
`Account Link` shows `Valta Link` and links to the booking page. `clean_value` alone stores the
display text, and did — 378 labels where URLs belonged, so the connector answered a link question
with `Valta Link`. read_only mode never exposes `cell.hyperlink`, so `xlsx.sheet_hyperlinks()`
reads the sheet XML and its rels directly (96 of 98 live workbooks carry links that way; none use
`HYPERLINK()` formulas), and `parse_workbook.with_link()` decides the value:

| cell text | stored |
|---|---|
| blank, or a placeholder (`link` / `manual` / `url`, <= 40 chars) | the URL |
| already contains the URL, or is itself a URL | the text |
| real text (`Front door`, `Building Key Management`) | `text (URL)` |
| `Property Address` | the text — its link is only a map |

Re-imported both projects 2026-11-21 (405 link values; the 13 secret changes were each the stored
code with a link appended — checked before writing). Six cells still hold a bare label because
the live sheet has no link behind them: `Cottage 7` account / inventory / Buildbook (its workbook
is the damaged one; the Valta.ai feed still has all three URLs), and the Buildbook / inventory
cells of `Edmonds 7819`, `Cottages All OSBR` and `Beachwood 7` (`VA`), which have no URL anywhere.
Fix those in the sheet, not the database — `load()` rebuilds a property's rows on every import.

Owner decisions applied to the feeds the same day with `--replace-owners`: Redmond 18641 and
Seattle 10057 take the owners recorded in the database. Mercer 3627,
Sammamish 5124-2 and Bellevue 14507's feeds are ignored by decision (`IGNORE` in the tool).

## Adding a field to every sheet — `tools/add_rows.py`

`python tools/add_rows.py PLAN.json [--apply]` writes new label rows into workbooks' Property tab
by zip surgery (only that sheet's XML changes; inline strings, so `sharedStrings.xml` is
untouched). It never inserts: it fills the first empty row after the last row with data — Google
Sheets exports pad the tab to ~1000 empty styled rows — so validations, merges and hyperlinks
below do not shift. A label already present is updated in place, so re-runs are idempotent.
Styles are copied from the PLAN's `after` row. Works on all 98 workbooks, including those
openpyxl cannot load (missing `drawing1.xml`).

A field that exists only in the database is wiped by the next import of that property, so a
new field goes to BOTH: database now, sheets via this tool, then a `diff_sheets.py` rescan must
show no change.

2026-12-03: `inputs/garbage_recycling.xlsx` (one row per listing). Its Pickup days / Details /
Account columns already matched both databases. Added two plaintext fields, to both projects and
86 workbooks (104 values): `Maintenance - Utilities - Garbage/Recycling Handler` (Guest / Valta /
Owner; 95) and `... Garbage/Recycling Bin Capacity` (`96 gallons`; 9). `NA` is not stored.
Its `Active Listing` column was skipped by the user's decision. Totals: 4014 attrs, both projects.

Same day, OSBR's dumpster lock code moved out of plaintext (user's decision). It sat in
`Garbage/Recycling Details/Location` on all 13 cottage sheets and inside the `Vendor Access
Location` sentence on Cottages 6-9. Now a new SECRET field `Maintenance - Utilities -
Garbage/Recycling Lock Code` (in `sensitive_fields.yml` before the first import) holds it, and both
texts point to that field. Cottages 6-9 already had their own, different `Vendor Access Code`.
Imported OSBR plus five sheets edited since 11-21 (Bellevue 15746, Elektra 1203, Elektra 1305,
Lynnwood 17506, Microsoft 14620-E205) into both: 69 / 111 / 4014 attrs / 1126 secrets, and no
plaintext attr holds the code.

Valta.ai feeds synced the same day: `sync_output_ai.py --apply` (22 cells, 18 files), then
`add_rows.py` added the three new rows to 95 feeds (117 values; the sync tool skips a field with
no row in the feed, so new fields always need this step). Feeds hold codes in plaintext by design,
the lock code included. A rerun of the sync plans 0 cells. `add_rows.py` reads openpyxl-saved
files too: their labels are inline strings with `&#8211;` character references.

## Loaded (2026-09-27)

Full import, both projects, verified identical by row count:

| | |
|---|---|
| properties / owners | 69 / 89 |
| listings | 111 |
| listing_attrs / listing_secrets | 3907 / 1106 |
| listings with no attrs | 4 |

2026-09-27 added `Bellevue 15746`, `Renton 18823`, re-imported `Sammamish 5124`, refreshed all
10 `Yacinde` units (access codes filled in since August: secrets 92 -> 114), consolidated the
backup-code label, and refreshed `Keaau 15-1542` + `Lynnwood 17506`. A full `--dry-run` now
reproduces these totals exactly, so every property is current against its workbook.

Encryption re-verified against live rows: `listing_secrets.value_enc` reads as pgp bytea
(`c30d0407…`), decrypts to the door code under `SECRETS_KEY`, and raises
`Wrong key or corrupt data` under any other key.

Those 5 empty listings are **source gaps, not failures**, and the empty row is the point —
it is countable, and a later import fills it in without a rebuild:

- `Bellevue 14507` U1–U4 — the shared `Bellevue 14507 Onboarding Sheets.xlsx` does not exist
  anywhere under the 4plex folder. Not a name mismatch; there is no onboarding sheet at all.
- `Sammamish 5124` — **fixed in the index, 2026-09-27.** The row was split into
  `Sammamish 5124-1` (Active) and `Sammamish 5124-2` (Inactive), so `_match_column` now
  resolves `-1` to its own column and the Active filter leaves `-2` out. Re-importing the
  property cleared the old empty `Sammamish 5124` row, as `load()` rebuilds its listings.
  The one remaining empty-listing case is Bellevue 14507.

Tab names on the real files are exactly `Summary`, `Owner`, `Property`. Owner rows are often
sparse (name only, no email/phone) — that is the source data, not a parse failure. So is
`Microsoft 14645-C19`'s owner phone, which holds `wechat ID: a31601022`.

## Traps these workbooks set

Both were found the hard way; neither announces itself as an error.

**Bogus `<dimension>` records.** Some workbooks declare a single cell. openpyxl's read_only
mode trusts that and stops iterating after row 1 — no exception, just a file that looks
empty and fails with "no 'Field' header row". Always read sheets through
`xlsx.sheet_rows()`, which calls `reset_dimensions()` first. Dropping `read_only` is not the
fix: some of the same files reference `xl/drawings/drawing1.xml` that is missing from the
archive, and the full reader raises KeyError on load.

**Shared-string overruns.** A cell can point past the end of `xl/sharedStrings.xml`
(`Cottage 7 Onboarding Sheets.xlsx` does). `WorkSheetParser.parse_cell` indexes that table
directly, so the read dies with a bare `IndexError: list index out of range` naming neither
file nor sheet. Switching to `read_only=False` is **not** a workaround — both readers run the
same `parse_cell`. `xlsx.sheet_rows()` instead swaps in a list subclass that reads out-of-range
references as `""` and counts them; `parse()` reports the count as a note. Those cells are
genuinely absent from the archive, so nothing can recover them — the note is the only signal
that a field went missing rather than being left blank by the author.

Keep tracebacks unabridged in `import_onboarding.py`: `print_exc(limit=N)` prints the
*outermost* N frames and drops the one that raised.

**Index folder names drift from real directory names** — double spaces (`14507 NE 7Th  PL
Unit 1` against the index's single space), dash style, casing. An exact `root / name` join
silently yields "no onboarding workbook" for a property whose sheet is sitting right there.
`discover.resolve_folder()` falls back to a normalized match, then to an unambiguous prefix
match. When reporting gaps, keep "folder not found" and "folder has no workbook" separate;
they have different fixes — `inspect_missing.py` prints what is actually on disk for each,
including every `*onboarding*.xlsx` at the property level, which distinguishes "the sheet was
never made" from "the `File` cell does not match what it is called".

**Owner-tab columns that are not owners.** The Owner tab's header row names each column, and
some sheets use a column for another contact: Kirkland 10925 `Tenant`, Poulsbo 3956 `Neighbor`, Poulsbo 3866 `Backkup`, Bainbridge 11143 `Backup Contact
for Emergency`. Until 2026-12-03 every column was imported as an owner. `_parse_owners` now skips a
column whose header is filled and does not start with "owner"; a BLANK header still counts as an
owner (third owners usually have none; Seattle 10057 has one, a family contact, kept as owner). Owners
left linked to no property are deleted on every import, not only when the prune removes something.

## Reading the source files from a sandbox

`~/Library/CloudStorage` is TCC-protected, so **whether Drive is readable depends on which app
runs the command**. Claude Code's own Bash tool is not granted Full Disk Access and gets
`PermissionError: Operation not permitted`; the user's terminal is. Anything touching Drive —
`discover.py`, `inspect_missing.py`, any real import — has to be run by the user.

Do not ask them to paste output. Have them redirect it into `out/` (gitignored) and read the
file; the terminal-reading tool sees Claude's own integrated terminal, which is the one
without access.

## Open items

- Only one template generation (`... Onboarding Sheets.xlsx`, ~45KB) has been parsed against
  in detail. The ~112KB `Property Onboarding ...` generation now imports (Yacinde's 10 units,
  348 attrs) but its label set has not been audited — extend `config/sensitive_fields.yml` and
  `_LISTING_COLUMNS` rather than special-casing.
  Auditing `Property Onboarding Belleve 15746.xlsx` and `Renton 18823 Property Onboarding.xlsx`
  label-by-label (2026-09-27) found their label set otherwise identical to the common template,
  with one addition: `Maintenance - Access - Guest Access Backup Code`, a door code that would
  have been the first credential in `listing_attrs` as plaintext. Now in `sensitive_fields.yml`.
  The Yacinde generation then produced a THIRD spelling of the same field,
  `Maintenance - Access - Guest Backup Code` (no "Access"), found on the 2026-09-27 refresh —
  also a live door code, also headed for plaintext. Both are now listed. Each new template
  generation should be swept label-by-label before its first write; grep the parsed labels for
  code/password/login/pin and check every hit is classified SECRET.
  A low attr/secret count is not by itself a parse failure — `Sammamish 5124-1` legitimately
  has 27/4 because the owner self-manages and most access/utility cells are blank. Compare
  labels, not counts.
- Yacinde's index rows have an empty `File` cell; they resolve only through the
  "exactly one `*onboarding*.xlsx` in the folder" fallback. A second sheet appearing in any of
  those folders makes it ambiguous and drops all 10 to empty rows.
  The same fragility bit from the other direction on 2026-09-27: the B1-B4 folders had been
  renamed on Drive (`Unit B1 - target live 8.20` -> `Unit B1 - live 8.20`), and with no `File`
  cell to fall back on, all four resolved to `path=None`. **A re-import would have rebuilt them
  as empty rows, dropping 137 attrs and 34 secrets, while printing `ok ... 0 failed`.** The
  `<- N listing(s) with no workbook data` marker is the only warning, so for Yacinde always
  diff per-listing attr/secret counts against the database before writing. `resolve_folder`
  cannot bridge this: "target " sits mid-name, so it is neither an exact nor a prefix match.
  Fixed in the index (four `Property.folder` cells), not in the matcher. Note `Unit B4` really
  does have a double space before its dash.
- `Unit F4` has an onboarding sheet on Drive but no index row, so it is deliberately not in the
  database (asked and confirmed 2026-09-27). Same shape as `Sammamish 5124-2`.
- Daily sync is explicitly not wanted — imports are run on demand.
