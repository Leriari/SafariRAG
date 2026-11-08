# DECISIONS.md

One line per decision: **decision** — reason.

## Environment / tooling
- **Built and tested with Python 3.12.16 (conda env) in a local `.venv`** — the machine's default Python is 3.14; spec fixes 3.12.
- **`bcrypt` used directly instead of passlib** — passlib is unmaintained and breaks with bcrypt ≥ 4.1; the spec allows "bcrypt/passlib".
- **Makefile detects `.venv/Scripts` (Windows) vs `.venv/bin` (POSIX)** — so the same targets work on both; override the interpreter with `make install PYTHON=...`.
- **Work committed directly on `main`** — fresh repository with no prior history to protect; milestone commits `M<n>: ...` as the spec requires.

## Data model
- **UUID primary keys stored as `String(36)`** — portable between SQLite and Postgres and JSON-friendly; values are `uuid4()` strings.
- **Extra columns beyond Section 5:** `rate_sheets.source_text` + `rate_sheets.unparsed_notes` (review screen), `seasons.source_text`, `rules.source_text`, `supplements.name`, `anomalies.origin` (check/extraction/seed), `quotes.number` (human quote number Q-1001…, shared across versions) and `quotes.summary`, `messages.phone_e164` (so replies to unregistered numbers are still logged) — each is needed by a feature in the spec and none changes a specified field.
- **Quotes are made immutable with an SQLAlchemy `before_update` guard** — the spec says immutable after creation; edits create a new version row (same number, version+1, `parent_quote_id` set).
- **Single initial Alembic migration (0001) regenerated as models evolved during the build** — no database existed before this MVP, so one clean baseline is simpler for the owner than a chain of overnight migrations.

## Pricing engine
- **Night amounts are rounded to 2 dp (ROUND_HALF_UP) per room-night; line cost is the converted sum rounded again** — deterministic and matches the per-night detail strings shown to agents.
- **Meal upgrades generalised from "BB → requested" to "any candidate basis → requested"** — the 2025 Paradise contract has an HB→FB supplement; the BB rule from SPEC 6.3 is the special case.
- **SEASON_TIE picks the season with the higher double rate for the requested room** — spec says "higher-priced"; the double rate is the most comparable figure.
- **"Age ≥ 12 → adult" uses (highest child_band max + 1), default 12** — equals 12 for every seeded sheet and adapts if a sheet uses a different band.
- **Free infants (below child_free_below) do not count toward room capacity** — spec says they "don't count toward occupancy pricing"; hotels put infants in cots.
- **Capacity: standard rooms allow 3A+0C, 2A+≤2C, 1A+≤2C, 0A+≤3C; family_fixed rooms allow ≤2A+≤2C (seeded max_adults/max_children)** — exactly the cases SPEC 6.4 defines; anything else is OCCUPANCY_EXCEEDED.
- **1 adult + 1 child on a sheet with no `child_with_single_adult_pct` rule (the 2025 contracts) → single + child_sharing_pct × PP with RULE_INTERPRETED** — the higher, safe option; never silent.
- **contract_first: if the covering contract has no rate for the requested room type, fall back to rack with a RULE_INTERPRETED (info) warning** — the contracts only list some room types; refusing the quote would be unhelpful and the fallback is visible.
- **Early check-in / late check-out are stored as extra NightPrice rows (dated check-in / check-out day)** — keeps "sum of nights = line source amount" true and shows the 75% calculation.
- **Stays crossing two sheets in different currencies are converted per currency and summed (source_currency e.g. "USD+KES")** — rare (contract → rack boundary); one hotel line per stay per room is preserved.
- **FX: if no direct base→quote row exists, the inverse row is used (amount ÷ rate)** — lets USD output work with a single USD/KES row.
- **Component tariff validity is checked on the trip's first date (earliest check-in; quote date when there are no stays)** — SPEC 6.5.
- **QuoteResult has three extension fields: `margin_pct` (1 dp), `rate_sheet_labels` ("rack 2026") and per-line `meta`** — so every number a template prints exists in the stored result (number guard, SPEC 8.2).
- **`Warning`/`Error` result types are named `QuoteWarning`/`QuoteError`** — avoids shadowing Python's built-in `Warning`.

## Quotes, templates, PDFs
- **Quote numbers start at Q-1001 per tenant; a new version keeps the number and increments `version`** — matches the "Q-1042 v1" format in SPEC 8.3.
- **Quotes that fail pricing (status `error`) are still stored** — the `quotes.status` enum includes `error`; it keeps an audit trail of what agents asked for.
- **PDFs are rendered on first request and cached under `var/quotes/`** — quotes are immutable, so a cached PDF can never go stale.
- **Two PDFs: client (sell only, never cost/markup/margin/rack/contract wording) and internal (full breakdown)** — SPEC 11 asks for "links to both PDFs" on the quote page.
- **WhatsApp breakdown prints one row per quote line (labelled "Hotel Paradise", "Hotel Azure" when there are several)** — totals per kind would print sums that are not stored in the QuoteResult and would break the number guard.
- **Long warnings are cut at a word boundary (~170 chars) in WhatsApp text; full text is in the admin page and internal PDF** — keeps the reply near the ~1,200 char budget.
- **Standard PDF fonts are cp1252, so characters like "↔" are replaced by ASCII equivalents in PDFs** — avoids system font dependencies (SPEC: reportlab, no system deps).
- **Manual quote form: up to 3 stays, 4 components, 2 manual lines; "Rooms" multiplies identical rooms** — enough for testing; multi-occupancy rooms in one stay are a later improvement.
