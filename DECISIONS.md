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
