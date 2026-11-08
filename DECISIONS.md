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

## Conversation
- **After a quote the bot sends the agent breakdown text plus the *client* PDF; `PDF` re-sends the client PDF; `CLIENT` sends the client message + client PDF** — the PDF never carries cost, so it is always safe to forward; the internal PDF is on the admin quote page.
- **Chat quotes are single-stay** (multi-stay trips via the manual quote form) — keeps the rule parser reliable; the engine supports many stays.
- **No children mentioned ⇒ zero children; "2 kids" without ages ⇒ ask for the ages** — SPEC requires every child's age before pricing.
- **Default room = cheapest standard room by double rate in the season that applies on check-in; default meal basis = the basis of the highest-priority season on check-in** — avoids a spurious MEAL_BASIS_CHANGED review on FB-only/AI-only properties; both defaults are stated in the reply.
- **4+ adults without a room count are split into ceil(adults/2) rooms (adults spread evenly, children round-robin), stated in the reply** — one standard room holds at most 3 adults.
- **Park fees: adults → adult tariff, children aged ≥ 3 → child tariff, days = nights; tariffs are matched to the property by slug/region in the tariff slug (e.g. `mara-fee-…`)** — the demo only has Mara fees; if none match, the reply says it was quoted without park fees.
- **Vehicle/transfer/train without days/persons default to nights / all travellers** — the most common case; visible in the line description.
- **Infant/baby without an age is counted as age 1 (free), stated as an assumption** — under every seeded sheet's free-below-3 rule.
- **A month without a day (e.g. "February 2027") first checks whether any approved sheet covers that month; if none, the bot says no rates are loaded and offers `DRAFT` (a rate-request message for the hotel)** — SPEC 10.3 test 7.
- **Dates without a year resolve to the next occurrence on or after today (Africa/Nairobi); numeric dates need a year (14/09/2026)** — "5/9" is too easily a list of child ages.
- **Policy answers use the rack sheet in force today (else the latest), rendered from `rules`/`supplements` rows by code** — rack terms are the public policy; contracts are private pricing.
- **Dev chat uses a log-only channel even when WhatsApp is configured** — the simulator must never message a real phone.

## WhatsApp
- **Webhook returns 200 immediately and processes each text message in a FastAPI BackgroundTask with its own DB session** — SPEC 8.1 "respond 200 fast"; Meta retries slow webhooks.
- **Dedupe on `wa_message_id` three ways: DB lookup before handling, a unique constraint (race → IntegrityError ignored) and an in-process in-flight set** — Meta can deliver the same message more than once, sometimes concurrently.
- **Button / interactive replies are treated as text (their title); other message types (images, voice) are ignored** — the MVP is text-only.
- **Signature check uses `X-Hub-Signature-256` HMAC-SHA256 of the raw body; missing or wrong signature → 403, only when `WHATSAPP_APP_SECRET` is set** — SPEC 8.1.
- **Graph API version is configurable (`WHATSAPP_API_VERSION`, default v21.0); documents are uploaded to `/{phone_number_id}/media` then sent by media id** — SPEC 8.1.
- **Channel send failures are logged and the outbound message is still stored** — the agent's reply is visible in admin/dev chat even if Meta is down.

## Ingestion
- **Extraction schema follows SPEC 7.2 exactly (no season priorities), wrapped as `{is_rate_page, sheet}`** — priorities are an interpretation, so every extracted season starts at priority 10 and overlapping same-basis seasons raise SEASON_OVERLAP (error) for the admin to fix in review (set the winning season's priority) or resolve with a note.
- **One LLM call per PDF page; pages that resolve to the same hotel name are merged into one draft** — "one rate sheet per hotel page" while tolerating continuation pages.
- **Validation failure → one retry with the pydantic error; second failure → lenient salvage (keep every valid item) + EXTRACTION_INCOMPLETE (error, origin `extraction`)** — SPEC 7.1 step 3.
- **FakeLLM extraction matches a page by full property name in the text, else by property slug in the filename (`prideinn-mara-2026.pdf` → Mara)** — SPEC 7.1; returns the seed sheet converted to 7.2 JSON (no priorities, no confirmation notes, like a real extraction).
- **Re-running checks keeps the resolution state of findings whose (code, message) is unchanged and drops findings that no longer apply; `seed` and `extraction` anomalies are never auto-removed** — edits re-run checks automatically.
- **Only `draft` sheets are editable; approved/superseded sheets are read-only, but their anomalies can still be resolved with a note** — quotes reference approved sheets, so they must not change underneath them.
- **Approve supersedes approved sheets of the same property + kind + owner whose validity overlaps** — SPEC 7.1 step 6.
- **Rack sheets are shared, so any agency admin can upload/approve a rack draft; contract sheets are owned by the uploader's tenant** — SPEC 4 says rack sheets are public prices; restricting rack edits to a platform role is a follow-up.
- **MISSING_VALUE fires on supplements with no amount, and on notes/source text that mention a charge with words like "to apply"/"TBA"/"on request" and contain no digits** — catches "Easter supplement rate to apply" without flagging ordinary rule wording.
- **EASTER_MISMATCH also flags short (2–6 day) March/April ranges that start on another year's Good Friday, even if the season isn't named Easter** — catches the Mara "18–21 Apr" copy-over from 2025.
- **DATE_YEAR_SUSPECT also fires when a single range spans more than one calendar-year boundary (e.g. 2025→2027)** — the 378-day "20 Dec 2025 – 2 Jan 2027" typo is under the 400-day limit but is clearly wrong.
- **CONTRACT_ABOVE_RACK compares contract double (converted with the tenant's latest FX) with the rack double of the winning season, night by night, reporting the first offending date per room** — SPEC 7.3.
- **Uploaded PDFs are kept under `var/uploads/`; extracted page text is stored on the draft for the review screen (text, not page images)** — SPEC allows text when image rendering is hard (no system deps).

## LLM (real client)
- **Default model stays `claude-sonnet-5-5` (SPEC 2/14 fix it via `LLM_MODEL`)** — the spec names the model explicitly.
- **Structured output via a tool with `tool_choice: auto` + a "call this tool exactly once" instruction, never forced tool choice** — forced `tool_choice` (`tool`/`any`) returns a 400 on Claude Sonnet 5.5; pydantic validation + one retry catches anything malformed.
- **No `temperature`/`top_p`; `output_config.effort` = `low` for chat parsing, `medium` for extraction** — Sonnet 5.5 rejects non-default sampling values; parsing is simple and latency-sensitive.
- **Server-side refusal fallbacks (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`) are on by default (`LLM_FALLBACKS=true`); if the API rejects them the client logs once and continues without** — a safety-classifier decline is re-run on a fallback model instead of failing the agent's request. Set `LLM_FALLBACKS=false` to turn it off.
- **A refusal / missing tool call raises `LLMError`; the chat parser then falls back to the deterministic rule parser, and extraction records EXTRACTION_INCOMPLETE** — the bot never goes silent because of the model.
- **LLM parser output is fully re-validated in code: unknown property/room/tariff slugs dropped, dates must parse, ages 0–17, and a typed flight cost is accepted only if those digits literally appear in the agent's message** — SPEC 0.7 "No LLM ever produces a price".
- **The parser prompt contains names and slugs only (properties, room types, tariffs) and the draft state — never rates** — SPEC 8.2.

## Admin CRUD
- **One generic, tenant-scoped CRUD screen drives tariffs, markups, FX and users** — SPEC 11 asks for "plain and functional"; every query filters by the admin's tenant and a foreign row id returns 404.
- **Phone numbers are normalised to E.164 on save (07xx… → +2547xx…) and are globally unique** — the WhatsApp sender number must map to exactly one agent.
- **Deleting a user who has quotes/conversations deactivates them instead; admins can't delete themselves** — keeps the quote audit trail intact.
