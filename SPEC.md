# SPEC.md — Safari Quote Assistant (MVP)

You are building an MVP **unattended**. The owner is asleep and cannot answer questions. Read this whole file before writing code. When something is unclear, make the most reasonable decision, write it down in `DECISIONS.md`, and keep going. Never stop to ask.

---

## 0. Rules for working unattended

1. **Never block.** If a decision is ambiguous, choose, log it in `DECISIONS.md` (one line: decision + reason), continue.
2. **Never use real credentials, never call paid external APIs in tests.** All external services (LLM, WhatsApp) sit behind interfaces with **fake implementations** used by default and in tests. Real implementations activate only when the env var is present.
3. **Work in milestone order (Section 12).** Commit after each milestone with message `M<n>: <summary>`. If time runs out, a finished M1–M4 beats a half-finished M1–M7.
4. **Tests are the definition of done.** Every golden test in Section 10 must pass. Do not change an expected value in Section 10 to make a test pass; if you believe one is wrong, keep the test, mark it `xfail` with a reason, and log it in `DECISIONS.md`.
5. **Keep `STATUS.md` updated** at the end of every milestone: what works, what's stubbed, how to run it, known issues, next steps. This is the first thing the owner reads in the morning.
6. **The pricing engine never guesses silently.** Any interpretation, fallback or ambiguity produces a warning code on the quote (Section 6.7).
7. **No LLM ever produces a price.** All numbers in any message come from the pricing engine and are rendered by code templates.
8. If a dependency fails to install, pick an equivalent library, log it, move on.

---

## 1. Product summary

Kenyan travel agents receive hotel rate sheets as PDFs. To quote a trip they combine hotel rates (seasons, meal plans, child rules) with transfers, vehicle hire, park fees, train/air fares and their own markups — by hand. This MVP lets an **agent** (not the end client) send a trip request on **WhatsApp** in plain language and get back, within a minute:

- an **internal breakdown**: cost, markup, sell price and margin per line;
- a **client-ready quote**: sell prices only, as a short message plus a PDF.

Architecture principle: **AI for language (reading PDFs, chatting); plain deterministic code for every calculation.** Retrieval over text is used only to answer policy questions.

Out of scope for the MVP: client-facing chat, hotel logins, availability/booking, live flight prices, payments, multi-currency client invoices, conference pricing.

---

## 2. Tech stack (fixed — do not re-decide)

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Web framework | FastAPI + Uvicorn |
| ORM / migrations | SQLAlchemy 2.x + Alembic |
| Database | SQLite by default (`DATABASE_URL=sqlite:///./app.db`); must also work on Postgres (provide `docker-compose.yml` with Postgres 16) |
| Money | `decimal.Decimal` everywhere, never float. Amounts stored as `Numeric(14,2)` |
| Admin UI | Server-rendered Jinja2 templates + HTMX, minimal CSS (Pico.css from CDN is fine) |
| PDF reading | `pdfplumber` |
| PDF output | `reportlab` (no system dependencies) |
| LLM | Anthropic Python SDK behind an `LLMClient` interface. Model from env `LLM_MODEL` (default `claude-sonnet-5-5`). Key from `ANTHROPIC_API_KEY`. If unset → `FakeLLMClient` |
| WhatsApp | WhatsApp Business Cloud API (Meta Graph API) behind a `Channel` interface. If `WHATSAPP_TOKEN` unset → messages are logged and visible in the dev chat simulator |
| Tests | pytest, pytest-asyncio, httpx TestClient |
| Lint/format | ruff |
| Tasks | `Makefile` with `install`, `dev`, `test`, `lint`, `seed`, `migrate` |

---

## 3. Repository layout

```
.
├── SPEC.md                  # this file
├── STATUS.md                # you maintain
├── DECISIONS.md             # you maintain
├── README.md                # setup + run instructions
├── Makefile
├── pyproject.toml
├── docker-compose.yml
├── .env.example
├── alembic/                 
├── app/
│   ├── main.py              # FastAPI app factory
│   ├── config.py            # pydantic-settings
│   ├── db.py
│   ├── models/              # SQLAlchemy models (Section 5)
│   ├── engine/              # PRICING ENGINE — pure functions, no DB/IO imports
│   │   ├── types.py         # dataclasses for requests/results
│   │   ├── seasons.py
│   │   ├── occupancy.py
│   │   ├── components.py
│   │   ├── markup.py
│   │   └── quote.py         # orchestrates; entry point price_trip()
│   ├── repo/                # loads DB rows into engine dataclasses
│   ├── ingestion/
│   │   ├── extract_text.py  # pdfplumber
│   │   ├── extract_llm.py   # LLM → draft JSON (schema in Section 7)
│   │   └── anomalies.py     # checks in Section 7.3
│   ├── conversation/
│   │   ├── service.py       # channel-agnostic chat logic
│   │   ├── parser.py        # LLM → TripRequest (+ FakeLLM rules)
│   │   ├── templates.py     # renders replies from engine results
│   │   └── state.py         # per-agent conversation state
│   ├── channels/
│   │   ├── base.py
│   │   ├── whatsapp.py      # webhook + send
│   │   └── devchat.py       # web simulator
│   ├── llm/
│   │   ├── base.py
│   │   ├── anthropic_client.py
│   │   └── fake.py
│   ├── pdf/quote_pdf.py
│   ├── admin/               # routes + templates
│   └── security.py          # admin auth, tenant scoping
├── seed/
│   ├── prideinn_2026_rack.yaml     # from Section 9.1
│   ├── prideinn_2025_contract.yaml # from Section 9.2 (test fixture)
│   ├── demo_tenant.yaml            # from Section 9.3
│   └── pdfs/                       # owner may drop the original PDFs here
└── tests/
    ├── engine/              # golden tests (Section 10)
    ├── ingestion/
    ├── conversation/
    └── api/
```

The `app/engine/` package must have **zero** imports of SQLAlchemy, FastAPI, or any network library. It takes dataclasses in and returns dataclasses out. This makes it trivially testable.

---

## 4. Users, tenancy and auth

- **Tenant** = a travel agency. Every private row (contracts, tariffs, markups, FX, agents, quotes, conversations) has `tenant_id`. Every query in `repo/` must filter by tenant. Write a test that proves tenant A cannot see tenant B's contract rates or quotes.
- **Shared rows**: properties, room types, rack rate sheets (they are public prices).
- **Contract rate sheets** are private: `owner_tenant_id` set.
- Roles: `admin` (web login), `agent` (identified by WhatsApp phone number, no password). Admins can also be agents.
- Admin auth: email + password (bcrypt/passlib), session cookie. Seed an admin from env `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` (defaults `admin@demo.ke` / `changeme` in `.env.example`).
- Unknown WhatsApp numbers get one reply: "This number isn't registered. Ask your agency admin to add you." and nothing else.

---

## 5. Data model

Use UUID primary keys. All tables have `created_at`, `updated_at`.

| Table | Fields |
|---|---|
| `tenants` | id, name, base_currency (`KES`), quote_validity_days (default 7), logo_path?, contact_text |
| `users` | id, tenant_id, name, email?, password_hash?, phone_e164?, role (`admin`/`agent`), active |
| `properties` | id, slug, name, group_name, location, region (`coast`/`nairobi`/`mara`/`other`) |
| `room_types` | id, property_id, slug, name, units, occupancy_kind (`standard` / `family_fixed`), max_adults (default 3), max_children (default 2) |
| `rate_sheets` | id, property_id, kind (`rack`/`contract`), owner_tenant_id (null for rack), currency, rate_unit (`per_room` / `per_person_sharing`), valid_from, valid_to, status (`draft`/`approved`/`superseded`), source_filename?, version, notes |
| `seasons` | id, rate_sheet_id, slug, name, meal_basis (`BB`/`HB`/`FB`/`AI`), priority (int, higher wins), needs_confirmation (bool), confirmation_note? |
| `season_ranges` | id, season_id, start_date, end_date (inclusive), is_exclusion (bool) |
| `rates` | id, season_id, room_type_id, single (nullable), double (nullable) |
| `rules` | id, rate_sheet_id, rule_type, params (JSON) — types in Section 6.4 |
| `supplements` | id, rate_sheet_id, slug, kind (`meal_upgrade`/`date_based`), from_basis?, to_basis?, amount, unit (`per_person_per_night`/`per_room_per_night`), child_pct (default 50), date ranges JSON? |
| `anomalies` | id, rate_sheet_id, code, severity (`error`/`warning`), message, resolved (bool), resolution_note |
| `component_tariffs` | id, tenant_id, kind (`transfer`/`vehicle`/`park_fee`/`train`/`other`), slug, name, unit (`per_vehicle`/`per_vehicle_per_day`/`per_person`/`per_person_per_day`), price, currency, resident_category? (`citizen`/`resident`/`non_resident`), age_band? (`adult`/`child`), valid_from, valid_to |
| `markup_rules` | id, tenant_id, component_kind (`hotel`/`transfer`/`vehicle`/`park_fee`/`train`/`flight`/`other`), scope_ref? (property slug or tariff slug; null = all), mode (`percent`/`fixed`), value, rounding (`none`/`ceil_10`/`ceil_100`/`ceil_1000`) |
| `fx_rates` | id, tenant_id, base (`USD`), quote (`KES`), rate, effective_date |
| `quotes` | id, tenant_id, agent_id, version, parent_quote_id?, request_json, result_json, status (`ok`/`needs_review`/`error`), currency, total_cost, total_sell, fx_snapshot JSON, rate_sheet_versions JSON, valid_until, created_at. **Immutable after creation**; edits create a new version |
| `conversations` | id, tenant_id, agent_id, state_json, last_message_at |
| `messages` | id, conversation_id, direction (`in`/`out`), body, media_path?, wa_message_id?, created_at |

Only `approved` rate sheets are visible to the engine.

---

## 6. Pricing engine (the core — highest priority)

### 6.1 Input types

```python
@dataclass
class Child: age: int

@dataclass
class RoomRequest:
    room_type_slug: str
    adults: int
    children: list[Child]          # ages

@dataclass
class HotelStay:
    property_slug: str
    check_in: date
    nights: int
    meal_basis: str                # BB/HB/FB/AI requested
    rooms: list[RoomRequest]
    early_check_in: bool = False
    late_check_out: bool = False

@dataclass
class ComponentLine:               # transfers, vehicles, park fees, train
    tariff_slug: str
    quantity: Decimal              # vehicles, days, persons… per unit
    days: int = 1                  # used by *_per_day units
    persons: int = 1               # used by per_person units

@dataclass
class ManualLine:                  # flights or anything the agent types
    kind: str                      # 'flight' | 'other'
    description: str
    unit_cost: Decimal
    quantity: int
    currency: str = "KES"

@dataclass
class TripRequest:
    tenant_id: str
    stays: list[HotelStay]
    components: list[ComponentLine]
    manual: list[ManualLine]
    output_currency: str = "KES"
    rate_preference: str = "contract_first"   # or 'rack_only'
```

### 6.2 Output types

```python
@dataclass
class NightPrice:
    date: date
    season_slug: str
    meal_basis: str
    amount: Decimal                # in sheet currency
    detail: str                    # e.g. "double 26,000 + child(8) 50% of pp 13,000 = 6,500"

@dataclass
class QuoteLine:
    kind: str                      # hotel/transfer/vehicle/park_fee/train/flight/other
    description: str
    cost: Decimal                  # output currency
    markup: Decimal
    sell: Decimal
    source_currency: str
    source_amount: Decimal
    nights: list[NightPrice] | None
    rate_sheet_id: str | None

@dataclass
class QuoteResult:
    status: str                    # 'ok' | 'needs_review' | 'error'
    lines: list[QuoteLine]
    total_cost: Decimal
    total_markup: Decimal
    total_sell: Decimal
    currency: str
    warnings: list[Warning]        # code + message
    errors: list[Error]            # code + message
    fx_used: dict
    rate_sheets_used: list[str]
```

`status` = `error` if any error; else `needs_review` if any warning with severity `review`; else `ok`. A `needs_review` quote can be shown to the agent but the client message must carry the line "Draft — subject to confirmation" and the WhatsApp reply must say why.

### 6.3 Algorithm for one HotelStay

For each room in the stay, for each night `d` from `check_in` to `check_in + nights - 1`:

1. **Pick the rate sheet**: if `rate_preference == contract_first` and an approved contract sheet for this tenant + property covers `d` → use it; else the approved rack sheet covering `d`. None → error `NO_VALID_RATE` (message names property and date). **Never extrapolate from another year.**
2. **Find candidate seasons**: seasons of that sheet whose non-exclusion ranges contain `d` and whose exclusion ranges do not.
   - None → error `NO_SEASON_FOR_DATE`.
3. **Pick the season**:
   - Prefer candidates whose `meal_basis` equals the requested basis; among them highest `priority`.
   - Else, if a candidate is `BB` and the sheet has a `meal_upgrade` supplement from BB to the requested basis → use that candidate + supplement.
   - Else take the highest-priority candidate, use its basis, add warning `MEAL_BASIS_CHANGED` (severity `review`), e.g. "Paradise festive is only sold on FB; quoted FB instead of HB".
   - If more than one candidate shares the top priority → warning `SEASON_TIE` (severity `review`), pick the higher-priced one.
   - If the chosen season has `needs_confirmation` → warning `SEASON_NEEDS_CONFIRMATION` (severity `review`) with its `confirmation_note`.
4. **Find the rate** for room type in that season. Missing → error `NO_RATE_FOR_ROOM`.
5. **Price the occupancy** (6.4). Then add per-night supplements (meal upgrades, date-based).
6. Early check-in → add 75% of the first night's room amount (before supplements). Late check-out → add 75% of the last night's room amount. (Rule `early_late_pct`, default 75.)

Hotel line cost = sum over nights and rooms, converted to output currency (6.6). One `QuoteLine` per stay per room.

### 6.4 Occupancy rules

Definitions, per night, for a room with rate `single` S and `double` D:

- `rate_unit == per_room`: per-person sharing rate **PP = D / 2**.
- `rate_unit == per_person_sharing`: the sheet value in the `double` column is **PP** per adult; then D = 2 × PP. Single occupancy uses rule `single_pct_of_double` if present (S = pct × D), else the `single` value.

Rules (stored in `rules`, params shown; seed values in Section 9):

| rule_type | params | Meaning |
|---|---|---|
| `child_free_below` | `{"age": 3}` | Children with age **< 3** are free and don't count toward occupancy pricing |
| `child_band` | `{"min": 4, "max": 11}` | Children in this band are "paying children". Age ≥ 12 → treated as adult |
| `child_sharing_pct` | `{"pct": 50}` | Paying child sharing with **2 adults**: pct × PP each |
| `child_with_single_adult_pct` | `{"pct": 75}` | **1 adult + 1 paying child**: adult pays PP, child pays pct × PP |
| `children_own_room` | `{"one_or_two": "single", "three": "double"}` | Room with **0 adults**: 1–2 paying children → S; 3 → D. Contract variant `{"pct_of_double": 75}` → the room costs 75% × D (not per child) |
| `third_adult_pct` | `{"pct": 35}` | 3rd adult adds pct × D |
| `single_pct_of_double` | `{"pct": 80}` | Contract only: single = pct × D |
| `early_late_pct` | `{"pct": 75}` | See 6.3 step 6 |

Occupancy pricing per night:

- `family_fixed` room: price = D (fixed), valid for up to 2 adults + 2 children (any ages under 12). Exceeding → error `OCCUPANCY_EXCEEDED`.
- `standard` room, by adults A and paying children C:
  - A=1, C=0 → S
  - A=2, C=0 → D
  - A=3, C=0 → D + third_adult_pct × D
  - A=2, C=1 or 2 → D + C × child_sharing_pct × PP
  - A=1, C=1 → PP + child_with_single_adult_pct × PP
  - A=1, C=2 → PP + 75% × PP (first child) + 50% × PP (second child); add warning `RULE_INTERPRETED` (severity `info`) — sheet doesn't define this case
  - A=0, C=1..3 → `children_own_room`
  - A=0 with any child < 4 only, or anything else over capacity → error `OCCUPANCY_EXCEEDED` or `UNSUPPORTED_OCCUPANCY`
- **Age gap**: a child whose age is not < `child_free_below` and not inside any `child_band` (e.g. age 3 with "below 3 free" and band 4–11) → price as a paying child and add warning `CHILD_AGE_UNCOVERED` (severity `review`). Pricing at the higher option is the safe default.

Meal-upgrade supplements: `amount` per adult per night; paying children pay `child_pct`% (default 50); free children pay 0.

### 6.5 Components and manual lines

- `per_vehicle` → price × quantity
- `per_vehicle_per_day` → price × quantity × days
- `per_person` → price × persons
- `per_person_per_day` → price × persons × days
- Tariff not valid for the trip's first date → error `NO_VALID_TARIFF`.
- Park fees: one tariff row per resident category × age band. The parser must ask for residency if a park-fee component is needed and residency is unknown.
- Manual lines: cost = unit_cost × quantity, kind as given. Flights are always manual in the MVP.

### 6.6 Currency

- Convert each line's source amount to output currency using the tenant's latest `fx_rates` row with `effective_date ≤ quote date`. Missing → error `NO_FX_RATE`.
- Convert **before** markup. Round converted cost to 2 dp (ROUND_HALF_UP). Store the FX snapshot on the quote.

### 6.7 Markup

- For each line find the most specific `markup_rules` row: (component_kind + scope_ref match) > (component_kind, scope null). None → zero markup.
- `percent`: markup = cost × value / 100. `fixed`: markup = value (per line).
- sell = cost + markup, then apply rounding to **sell** (`ceil_100` → round up to next 100). Markup is recomputed as sell − cost after rounding.
- Totals are sums of lines. Margin % = total_markup / total_sell.

### 6.8 Warning and error codes (complete list)

Errors: `NO_VALID_RATE`, `NO_SEASON_FOR_DATE`, `NO_RATE_FOR_ROOM`, `OCCUPANCY_EXCEEDED`, `UNSUPPORTED_OCCUPANCY`, `NO_VALID_TARIFF`, `NO_FX_RATE`, `UNKNOWN_PROPERTY`, `UNKNOWN_ROOM_TYPE`, `INVALID_REQUEST`.

Warnings (severity): `MEAL_BASIS_CHANGED` (review), `SEASON_TIE` (review), `SEASON_NEEDS_CONFIRMATION` (review), `CHILD_AGE_UNCOVERED` (review), `RULE_INTERPRETED` (info), `RATE_SHEET_HAS_OPEN_ANOMALIES` (review or info — see 9.1).

---

## 7. Rate sheet ingestion

### 7.1 Flow

1. Admin uploads PDF in the admin UI (property chosen or "new property").
2. `extract_text.py` gets text + tables per page with pdfplumber.
3. `extract_llm.py` sends page text to the LLM with a strict JSON schema (7.2) and asks for **one rate sheet per hotel page**. Validate the JSON with pydantic; on validation failure retry once with the error message, then save whatever parsed with an anomaly `EXTRACTION_INCOMPLETE`.
4. Save as `draft` rate sheet(s) + run anomaly checks (7.3).
5. Review page: PDF page image/text on the left (render text if image rendering is hard), editable tables on the right (seasons + ranges, rates grid, rules, supplements), anomaly list with "resolve with note" buttons.
6. **Approve** is disabled while any `error`-severity anomaly is unresolved. On approve: status `approved`, previous approved sheet of same property+kind+owner whose validity overlaps → `superseded`.

`FakeLLMClient` for extraction: returns the matching rate sheet from `seed/prideinn_2026_rack.yaml` when the filename or text contains the property name; otherwise an empty draft with `EXTRACTION_INCOMPLETE`. This lets the whole flow be tested without an API key.

### 7.2 Extraction JSON schema (pydantic)

```json
{
  "property": {"name": "", "location": "", "group_name": ""},
  "kind": "rack|contract",
  "currency": "KES|USD",
  "rate_unit": "per_room|per_person_sharing",
  "valid_from": "YYYY-MM-DD", "valid_to": "YYYY-MM-DD",
  "room_types": [{"name": "", "units": 0, "occupancy_kind": "standard|family_fixed"}],
  "seasons": [{"name": "", "meal_basis": "BB|HB|FB|AI",
               "ranges": [{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "is_exclusion": false}],
               "source_text": "verbatim date text from the PDF"}],
  "rates": [{"room_type": "", "season": "", "single": 0, "double": 0}],
  "rules": [{"rule_type": "", "params": {}, "source_text": ""}],
  "supplements": [{"name": "", "kind": "", "amount": 0, "unit": "", "from_basis": null, "to_basis": null}],
  "unparsed_notes": ["anything the model could not map"]
}
```

Prompt must instruct: copy numbers exactly, never compute, keep `source_text` verbatim, put anything uncertain in `unparsed_notes`.

### 7.3 Anomaly checks (deterministic code, run on every draft)

| Code | Severity | Check |
|---|---|---|
| `SEASON_OVERLAP` | error | Two seasons with the same meal basis and same priority overlap on any date |
| `SEASON_GAP` | warning | A date between valid_from and valid_to covered by no season |
| `DATE_YEAR_SUSPECT` | error | A range spans > 400 days, ends before it starts, or uses a year more than 1 away from the sheet's year |
| `EASTER_MISMATCH` | warning | A season named/sourced with "Easter" whose ranges don't include Good Friday–Easter Monday of that year (compute Easter with the anonymous Gregorian algorithm) |
| `MISSING_VALUE` | error | `unparsed_notes` or source text mentions a supplement/rate with no amount (e.g. "Easter supplement rate to apply") |
| `CHILD_AGE_GAP` | warning | Integer ages 0–11 not covered by `child_free_below` or any `child_band` |
| `PRICE_PATTERN` | warning | For a room type, single > double; or a season ranked cheaper by most room types is dearer for this one |
| `UNCHANGED_FROM_PREVIOUS` | warning | All rates identical to the previous approved sheet for this property (and the year changed) |
| `CONTRACT_ABOVE_RACK` | warning | Contract cost for a room/date exceeds the rack price (after FX) |
| `EXTRACTION_INCOMPLETE` | error | Validation failed or required fields missing |

---

## 8. Conversation (WhatsApp + dev simulator)

### 8.1 Channel

- `GET /webhooks/whatsapp` — Meta verification (`hub.mode`, `hub.verify_token` == env `WHATSAPP_VERIFY_TOKEN`, return `hub.challenge`).
- `POST /webhooks/whatsapp` — verify `X-Hub-Signature-256` with `WHATSAPP_APP_SECRET` when set; parse text messages; ignore statuses; dedupe by `wa_message_id`; respond 200 fast and process in a background task.
- Sending: Graph API `POST /{WHATSAPP_PHONE_NUMBER_ID}/messages` for text; documents via media upload then document message. Wrap in `WhatsAppChannel`; `LogChannel` when token unset.
- **Dev simulator** at `/dev/chat` (admin login required): pick an agent, type messages, see replies and download PDFs. Uses the exact same `conversation.service`. This is how the owner tests in the morning.

### 8.2 Conversation logic

State per agent (`conversations.state_json`): current draft `TripRequest`, missing fields, last quote id.

1. Inbound text → `parser.parse(text, state)` → returns either an updated partial request + list of missing fields, or an intent: `new_quote`, `modify_quote`, `policy_question`, `help`, `send_pdf`.
2. Required before pricing: property (resolved to a slug, fuzzy match on name), check-in date, nights or check-out, adults, every child's age, room type (default: the cheapest standard room type, stated in the reply), meal basis (default: the property's primary basis, stated), residency if park fees are requested.
3. Missing → ask **one** short message covering all missing items.
4. Complete → `price_trip()` → store `quotes` row → reply rendered by `templates.py` (8.3) + PDF.
5. `modify_quote` ("same but Riverview Cottage", "add a night", "make it 3 adults") → copy last request, apply change, re-price as a new version.
6. `policy_question` → answer from approved `rules`/`supplements` rows of that property, rendered by template, quoting the rule in plain words. If not found: "I don't have that policy on file for <property>."
7. `help` → short list of example messages.
8. Dates: interpret relative dates in `Africa/Nairobi`. A date without a year means the next occurrence in the future.

**LLM parser**: tool/JSON-schema output producing `ParsedMessage {intent, request_patch, missing_fields, clarification_question?}`. The LLM never sees contract rates and never writes the quote reply.

**FakeLLM parser** (default without key): regex/keyword rules good enough for the test conversations in 10.3 — property names, "<n> adults", "kids 5 and 9"/"child 8", dates like "14 Sep", "14/09/2026", "3 nights", "HB/FB/BB", "same but <room>", "add a night", "residents/non-residents".

**Number guard**: test that every number in an outbound quote message appears in the stored `QuoteResult` (or is a date/count from the request).

### 8.3 Reply templates

Agent breakdown (WhatsApp text, keep under ~1,200 chars):

```
Quote Q-1042 v1 · PrideInn Mara Camp · 14–17 Sep 2026 (3n) · FB
2 adults + 1 child (8) · Savanna Tent
Hotel        cost 97,500   sell 112,125
Vehicle      cost …        sell …
Park fees    cost …        sell …
TOTAL        cost …   sell …   margin … (…%)
Rates: rack 2026 · FX n/a · valid until 15 Nov 2026
⚠ <warnings, one line each>
Reply: PDF · CLIENT · or describe a change
```

`CLIENT` → client message (sell prices only, no cost/markup/margin, no rate sheet kind), plus the client PDF. `needs_review` quotes add "Draft — subject to confirmation".

### 8.4 Client PDF

A4, ReportLab: agency name/logo/contact (tenant), quote number + version + date + valid until, traveller summary, itinerary table (date range, property, room, meal basis, nights), price lines (sell only), total, inclusions/exclusions placeholders, "Subject to availability at time of booking", warning banner if `needs_review`. **Never** include cost, markup, contract or rack wording.

---

## 9. Seed data

Seed with `make seed` (idempotent: upsert by slug). Load 9.1 and 9.3 as **approved**; 9.2 as approved contract sheets owned by the demo tenant (2025 dates — used by tests only).

### 9.1 PrideInn rack rates 2026 (KES)

All sheets: `kind: rack`, `currency: KES`, `rate_unit: per_room`. Standard PrideInn 2026 rules on every sheet:

```yaml
rules_prideinn_2026: &rules2026
  - {rule_type: child_free_below, params: {age: 3}}
  - {rule_type: child_band, params: {min: 4, max: 11}}
  - {rule_type: child_sharing_pct, params: {pct: 50}}
  - {rule_type: child_with_single_adult_pct, params: {pct: 75}}
  - {rule_type: children_own_room, params: {one_or_two: single, three: double}}
  - {rule_type: early_late_pct, params: {pct: 75}}
  - {rule_type: third_adult_pct, params: {pct: 35}}
```

Rates below are `[single, double]`. Family rooms are `family_fixed` (single = double).

```yaml
properties:

- slug: paradise
  name: PrideInn Paradise
  group_name: PrideInn
  location: Shanzu Beach, Mombasa
  region: coast
  rate_sheet:
    valid_from: 2026-01-03
    valid_to: 2027-01-02
    rules: *rules2026
    seasons:
      - {slug: low, name: Low, meal_basis: HB, priority: 10, ranges: [[2026-01-03, 2026-03-31]]}
      - {slug: shoulder, name: Shoulder, meal_basis: HB, priority: 10, ranges: [[2026-05-01, 2026-11-30]]}
      - slug: holiday
        name: Holiday
        meal_basis: HB
        priority: 20
        ranges: [[2026-04-01, 2026-04-30], [2026-08-01, 2026-08-31], [2026-12-01, 2026-12-19]]
        needs_confirmation: true
        confirmation_note: "Sheet says 'April, August & up to 19th December' while Shoulder is 1 May–30 Nov. Interpreted Holiday as Apr, Aug and 1–19 Dec, overriding Shoulder. Confirm with hotel."
      - {slug: festive, name: Festive, meal_basis: FB, priority: 30, ranges: [[2026-12-20, 2027-01-02]]}
    rooms:
      pool-view:          {name: Pool View, units: 159, kind: standard,     low: [20250, 27000], shoulder: [24000, 32000], holiday: [27000, 36000], festive: [59250, 79000]}
      sea-facing:         {name: Sea Facing / Premium, units: 72, kind: standard, low: [22500, 30000], shoulder: [26250, 35000], holiday: [29250, 39000], festive: [61500, 82000]}
      club:               {name: Club, units: 2, kind: standard,            low: [24750, 33000], shoulder: [28500, 38000], holiday: [31500, 42000], festive: [63750, 85000]}
      family-room:        {name: Family Room (2A+2C), units: 41, kind: family_fixed, low: [40500, 40500], shoulder: [48000, 48000], holiday: [54000, 54000], festive: [118500, 118500]}
      family-suite:       {name: Family Suite (2A+2C), units: 4, kind: family_fixed, low: [40500, 40500], shoulder: [48000, 48000], holiday: [54000, 54000], festive: [118500, 118500]}
      paradise-suite:     {name: Paradise Suite (2 guests), units: 4, kind: family_fixed, low: [47250, 47250], shoulder: [56000, 56000], holiday: [63000, 63000], festive: [138250, 138250]}
      presidential-suite: {name: Presidential Suite, units: 1, kind: family_fixed, low: [94500, 94500], shoulder: [112000, 112000], holiday: [126000, 126000], festive: [276500, 276500]}
    known_anomalies:
      - {code: SEASON_OVERLAP, severity: warning, resolved: true, note: "Resolved by priority; Holiday flagged needs_confirmation"}
      - {code: SEASON_GAP, severity: warning, resolved: false, note: "1–2 Jan 2026 covered by the 2025 festive sheet, not loaded"}

- slug: flamingo
  name: PrideInn Flamingo
  group_name: PrideInn
  location: Shanzu Beach, Mombasa
  region: coast
  rate_sheet:
    valid_from: 2026-01-03
    valid_to: 2027-01-02
    rules: *rules2026
    seasons:
      - {slug: low, name: Low, meal_basis: AI, priority: 10, ranges: [[2026-01-03, 2026-07-31]]}
      - {slug: high, name: Easter & High, meal_basis: AI, priority: 20, ranges: [[2026-04-03, 2026-04-05], [2026-08-01, 2026-08-31], [2026-12-01, 2026-12-19]]}
      - {slug: shoulder, name: Shoulder, meal_basis: AI, priority: 10, ranges: [[2026-09-01, 2026-11-30]]}
      - slug: festive
        name: Festive
        meal_basis: AI
        priority: 30
        ranges: [[2026-12-20, 2027-01-02]]
        needs_confirmation: true
        confirmation_note: "Sheet prints '20th Dec 2025 - 02nd Jan 2027'; corrected to 20 Dec 2026."
    rooms:
      superior-pool-view: {name: Superior Pool View, units: 28, kind: standard, low: [22838, 30450], high: [28350, 37800], shoulder: [25200, 33600], festive: [50400, 67200]}
      superior-sea-view:  {name: Superior Sea View, units: 46, kind: standard,  low: [25200, 33600], high: [30713, 40950], shoulder: [27563, 36750], festive: [55125, 73500]}
      superior-sea-facing: {name: Superior Sea Facing, units: 31, kind: standard, low: [27563, 36750], high: [33075, 44100], shoulder: [29925, 39900], festive: [59850, 79800]}
      family-room:        {name: Family Room (2A+2C), units: 22, kind: family_fixed, low: [45675, 45675], high: [56700, 56700], shoulder: [50400, 50400], festive: [100800, 100800]}
      suite:              {name: Suite, units: 12, kind: family_fixed, low: [53288, 53288], high: [66150, 66150], shoulder: [58800, 58800], festive: [117600, 117600]}

- slug: azure
  name: PrideInn Azure
  group_name: PrideInn
  location: Westlands, Nairobi
  region: nairobi
  rate_sheet:
    valid_from: 2026-01-01
    valid_to: 2026-12-31
    rules: *rules2026
    seasons:
      - {slug: all-year, name: All year, meal_basis: BB, priority: 10, ranges: [[2026-01-01, 2026-12-31]]}
    supplements:
      - {slug: hb, kind: meal_upgrade, from_basis: BB, to_basis: HB, amount: 3500, unit: per_person_per_night, child_pct: 50}
      - {slug: fb, kind: meal_upgrade, from_basis: BB, to_basis: FB, amount: 7000, unit: per_person_per_night, child_pct: 50}
    rooms:
      superior:      {name: Superior, units: 141, kind: standard, all-year: [15525, 20700]}
      deluxe:        {name: Deluxe, units: 2, kind: standard,     all-year: [16875, 22500]}
      family-room:   {name: Family Room, units: 8, kind: family_fixed, all-year: [31050, 31050]}
      azure-suite:   {name: Azure Suite, units: 10, kind: family_fixed, all-year: [36000, 36000]}
      premier-suite: {name: Premier Suite, units: 1, kind: family_fixed, all-year: [45900, 45900]}

- slug: plaza
  name: PrideInn Plaza
  group_name: PrideInn
  location: Athi River, Machakos
  region: nairobi
  rate_sheet:
    valid_from: 2026-01-01
    valid_to: 2026-12-31
    rules: *rules2026
    seasons:
      - {slug: all-year, name: All year, meal_basis: BB, priority: 10, ranges: [[2026-01-01, 2026-12-31]]}
    supplements:
      - {slug: hb, kind: meal_upgrade, from_basis: BB, to_basis: HB, amount: 3000, unit: per_person_per_night, child_pct: 50}
      - {slug: fb, kind: meal_upgrade, from_basis: BB, to_basis: FB, amount: 6000, unit: per_person_per_night, child_pct: 50}
    rooms:
      superior:    {name: Superior, units: 23, kind: standard, all-year: [11200, 14900]}
      deluxe:      {name: Deluxe, units: 32, kind: standard,   all-year: [12600, 16900]}
      family-room: {name: Family Room, units: 2, kind: family_fixed, all-year: [22300, 22300]}
      suite:       {name: Suite, units: 7, kind: family_fixed, all-year: [32300, 32300]}

- slug: westlands
  name: PrideInn Westlands
  group_name: PrideInn
  location: Westlands, Nairobi
  region: nairobi
  rate_sheet:
    valid_from: 2026-01-01
    valid_to: 2026-12-31
    rules: *rules2026
    seasons:
      - {slug: all-year, name: All year, meal_basis: BB, priority: 10, ranges: [[2026-01-01, 2026-12-31]]}
    supplements:
      - {slug: hb, kind: meal_upgrade, from_basis: BB, to_basis: HB, amount: 3500, unit: per_person_per_night, child_pct: 50}
      - {slug: fb, kind: meal_upgrade, from_basis: BB, to_basis: FB, amount: 7000, unit: per_person_per_night, child_pct: 50}
    rooms:
      superior: {name: Superior, units: 28, kind: standard, all-year: [16875, 22500]}

- slug: diani
  name: PrideInn Diani
  group_name: PrideInn
  location: Ukunda, Diani
  region: coast
  rate_sheet:
    valid_from: 2026-01-03
    valid_to: 2027-01-02
    rules: *rules2026
    seasons:
      - slug: normal
        name: Normal
        meal_basis: BB
        priority: 20
        ranges: [[2026-01-03, 2026-03-31], [2026-04-03, 2026-04-05], [2026-07-01, 2026-08-31], [2026-11-01, 2026-12-22]]
      - {slug: low, name: Low, meal_basis: BB, priority: 10, ranges: [[2026-04-01, 2026-06-30], [2026-09-01, 2026-10-31]]}
      - slug: festive
        name: Festive
        meal_basis: HB
        priority: 30
        ranges: [[2026-12-23, 2027-01-02]]
        needs_confirmation: true
        confirmation_note: "Sheet prints '23rd Dec 2025 - 02nd Jan 2027'; corrected to 23 Dec 2026."
    rooms:
      deluxe: {name: Deluxe, units: 39, kind: standard, normal: [9900, 13200], low: [9075, 12100], festive: [24200, 24200]}

- slug: nyali
  name: PrideInn Nyali
  group_name: PrideInn
  location: Nyali, Mombasa
  region: coast
  rate_sheet:
    valid_from: 2026-01-02
    valid_to: 2027-01-03
    rules: *rules2026
    seasons:
      - {slug: bb, name: BB all year, meal_basis: BB, priority: 10, ranges: [[2026-01-02, 2026-12-21]]}
      - slug: hb-peak
        name: HB Aug & Dec
        meal_basis: HB
        priority: 20
        ranges: [[2026-08-01, 2026-08-31], [2026-12-01, 2026-12-21]]
        needs_confirmation: true
        confirmation_note: "Sheet lists BB rates for 2 Jan–21 Dec and HB rates for Aug and 1–21 Dec. Unclear whether HB is compulsory in those periods. Confirm with hotel."
      - {slug: festive, name: Festive, meal_basis: HB, priority: 30, ranges: [[2026-12-22, 2027-01-03]]}
    rooms:
      standard: {name: Standard, units: 13, kind: standard, bb: [9075, 12100],  hb-peak: [12000, 16000], festive: [16500, 22000]}
      superior: {name: Superior, units: 12, kind: standard, bb: [10725, 14300], hb-peak: [14000, 18000], festive: [18150, 24200]}
      deluxe:   {name: Deluxe, units: 3, kind: standard,    bb: [12375, 16500], hb-peak: [16000, 20000], festive: [19800, 26400]}
    known_anomalies:
      - {code: MISSING_VALUE, severity: error, resolved: true, note: "'Easter supplement rate to apply' has no amount. Seeded as resolved so the sheet is usable; Easter dates quote without supplement. Ask hotel."}

- slug: mara
  name: PrideInn Mara Camp
  group_name: PrideInn
  location: Masai Mara
  region: mara
  rate_sheet:
    valid_from: 2026-01-03
    valid_to: 2027-01-02
    rules: *rules2026
    seasons:
      - {slug: low, name: Low, meal_basis: FB, priority: 10, ranges: [[2026-01-03, 2026-05-31], [2026-09-01, 2026-12-10]]}
      - slug: high
        name: High
        meal_basis: FB
        priority: 20
        ranges: [[2026-06-01, 2026-08-31], [2026-04-18, 2026-04-21], [2026-12-11, 2027-01-02]]
    rooms:
      savanna-tent:         {name: Savanna Tent, units: 11, kind: standard,          low: [19500, 26000], high: [30000, 40000]}
      club-savanna-tent:    {name: Club Savanna Tent, units: 15, kind: standard,     low: [24000, 32000], high: [34500, 46000]}
      riverview-cottage:    {name: Riverview Cottage / Tent, units: 9, kind: standard, low: [28500, 38000], high: [39000, 52000]}
      deluxe-riverview:     {name: Deluxe Riverview Cottage, units: 9, kind: standard, low: [33000, 44000], high: [43500, 58000]}
      family-savanna-tent:  {name: Family Savanna Tent, units: 1, kind: standard,    low: [37500, 50000], high: [48000, 64000]}
      junior-savanna-suite: {name: Junior Savanna Suite, units: 2, kind: standard,   low: [42000, 56000], high: [52500, 70000]}
    known_anomalies:
      - {code: EASTER_MISMATCH, severity: warning, resolved: false, note: "High season lists 18–21 Apr (2025 Easter). Easter 2026 was 3–6 Apr."}
      - {code: UNCHANGED_FROM_PREVIOUS, severity: warning, resolved: false, note: "Identical to 2025 rack."}
```

Seed `known_anomalies` as `anomalies` rows. When a quote uses a sheet with unresolved anomalies, add warning `RATE_SHEET_HAS_OPEN_ANOMALIES`: severity `review` if any unresolved anomaly is `error`, otherwise severity `info` (so G1 at Mara stays `ok`).

### 9.2 Contract rates 2025 (USD) — test fixture, owner = demo tenant

```yaml
contracts_2025:
- property: paradise
  currency: USD
  rate_unit: per_person_sharing     # pool-view / sea-facing values are per adult sharing
  valid_from: 2025-01-03
  valid_to: 2026-01-02
  rules:
    - {rule_type: child_free_below, params: {age: 3}}
    - {rule_type: child_band, params: {min: 4, max: 11}}
    - {rule_type: child_sharing_pct, params: {pct: 50}}
    - {rule_type: children_own_room, params: {pct_of_double: 75}}
    - {rule_type: single_pct_of_double, params: {pct: 80}}
    - {rule_type: third_adult_pct, params: {pct: 35}}
  seasons:
    - {slug: low, meal_basis: HB, priority: 10, ranges: [[2025-01-03, 2025-03-31]]}
    - {slug: shoulder-a, meal_basis: HB, priority: 10, ranges: [[2025-04-01, 2025-08-31]]}
    - {slug: shoulder-b, meal_basis: HB, priority: 10, ranges: [[2025-09-01, 2025-12-19]]}
    - {slug: festive, meal_basis: HB, priority: 20, ranges: [[2025-12-20, 2026-01-02]]}
  rooms:     # values are [single, double] where double = per-person-sharing value; single null → use single_pct_of_double
    pool-view:  {low: [null, 95], shoulder-a: [null, 113], shoulder-b: [null, 123], festive: [null, 226]}
    sea-facing: {low: [null, 106], shoulder-a: [null, 124], shoulder-b: [null, 124], festive: [null, 247]}
  supplements:
    - {slug: fb, kind: meal_upgrade, from_basis: HB, to_basis: FB, amount: 35, unit: per_person_per_night, child_pct: 50}

- property: azure
  currency: USD
  rate_unit: per_room
  valid_from: 2025-01-01
  valid_to: 2025-12-31
  rules:
    - {rule_type: child_free_below, params: {age: 3}}
    - {rule_type: child_band, params: {min: 4, max: 11}}
    - {rule_type: child_sharing_pct, params: {pct: 50}}
    - {rule_type: children_own_room, params: {pct_of_double: 75}}
    - {rule_type: third_adult_pct, params: {pct: 35}}
  seasons:
    - {slug: all-year, meal_basis: BB, priority: 10, ranges: [[2025-01-01, 2025-12-31]]}
  rooms:
    superior:      {all-year: [122, 162]}
    deluxe:        {all-year: [132, 176]}
    family-room:   {all-year: [244, 244]}
    azure-suite:   {all-year: [282, 282]}
    premier-suite: {all-year: [360, 360]}
  supplements:
    - {slug: hb, kind: meal_upgrade, from_basis: BB, to_basis: HB, amount: 35, unit: per_person_per_night, child_pct: 50}
```

Note: the 2025 Paradise contract printed Festive from 20/12/25 while Shoulder ran to 20/12/25 — seeded with Shoulder ending 19 Dec. Log in `DECISIONS.md`. The source charges children USD 20 per meal at city hotels; the fixture simplifies this to 50%.

### 9.3 Demo tenant (fixture values — NOT real prices)

```yaml
tenant:
  name: Demo Safaris Ltd
  base_currency: KES
  quote_validity_days: 7
  contact_text: "Demo Safaris · +254 700 000 000 · hello@demosafaris.ke"
users:
  - {name: Admin, email: admin@demo.ke, role: admin, phone_e164: "+254700000001"}
  - {name: Wanjiku (Agent), role: agent, phone_e164: "+254700000002"}
fx_rates:
  - {base: USD, quote: KES, rate: 129.00, effective_date: 2025-01-01}
component_tariffs:        # ALL FAKE, for tests and demo only
  - {slug: cruiser-day, kind: vehicle, name: Land Cruiser with driver-guide, unit: per_vehicle_per_day, price: 15000, currency: KES, valid_from: 2025-01-01, valid_to: 2027-12-31}
  - {slug: nbo-airport-transfer, kind: transfer, name: JKIA ↔ Nairobi hotel, unit: per_vehicle, price: 4000, currency: KES, valid_from: 2025-01-01, valid_to: 2027-12-31}
  - {slug: mara-fee-nonres-adult, kind: park_fee, name: Mara fee non-resident adult, unit: per_person_per_day, price: 100, currency: USD, resident_category: non_resident, age_band: adult, valid_from: 2025-01-01, valid_to: 2027-12-31}
  - {slug: mara-fee-nonres-child, kind: park_fee, name: Mara fee non-resident child, unit: per_person_per_day, price: 50, currency: USD, resident_category: non_resident, age_band: child, valid_from: 2025-01-01, valid_to: 2027-12-31}
  - {slug: sgr-nbo-msa-economy, kind: train, name: SGR Nairobi–Mombasa economy, unit: per_person, price: 1500, currency: KES, valid_from: 2025-01-01, valid_to: 2027-12-31}
markup_rules:
  - {component_kind: hotel, mode: percent, value: 15, rounding: none}
  - {component_kind: vehicle, mode: percent, value: 10, rounding: none}
  - {component_kind: transfer, mode: percent, value: 10, rounding: none}
  - {component_kind: park_fee, mode: percent, value: 0, rounding: none}
  - {component_kind: train, mode: fixed, value: 500, rounding: none}
  - {component_kind: flight, mode: percent, value: 5, rounding: none}
```

Add a visible banner in the admin tariffs page: "Demo tariffs — replace with your real prices."

---

## 10. Tests (definition of done)

### 10.1 Golden engine tests (`tests/engine/test_golden.py`)

Use seed 9.1 rack data with `rate_preference='rack_only'` and **zero markup** unless stated. All amounts KES. Each test asserts `total_cost` exactly (Decimal) and the listed status/codes.

| # | Request | Expected |
|---|---|---|
| G1 | Mara savanna-tent, 2A + child 8, check-in 2026-09-14, 3n, FB | cost **97500**, status ok |
| G2 | G1 with hotel markup 15% | cost 97500, sell **112125**, markup 14625 |
| G3 | G2 with rounding ceil_100 | sell **112200** |
| G4 | Mara savanna-tent, 2A, check-in 2026-05-30, 3n (2 low + 1 high) | **92000** (26000+26000+40000) |
| G5 | Azure superior, 2A, 2026-03-10, 2n, BB | **41400** |
| G6 | G5 but HB | **55400** (41400 + 3500×2 pax×2 n) |
| G7 | Azure superior, 2A + child 6, 2026-03-10, 1n, HB | **34625** (20700 + child 50%×10350 = 5175 + adult HB 3500×2 = 7000 + child HB 50%×3500 = 1750) |
| G8 | Paradise pool-view, 1A, 2026-02-10, 2n, HB | **40500** |
| G9 | Paradise pool-view, 1A + child 6, 2026-02-10, 1n, HB | **23625** (13500 + 75%×13500) |
| G10 | Paradise pool-view, 3A, 2026-02-10, 1n, HB | **36450** (27000 + 35%×27000) |
| G11 | Mara savanna-tent, 2A + child 2, 2026-09-14, 1n | **26000** (infant free) |
| G12 | Paradise family-room, 2A + children 5, 9, 2026-02-10, 1n | **40500** |
| G13 | Paradise family-room, 3A + 2 children | error `OCCUPANCY_EXCEEDED` |
| G14 | Diani deluxe, 2A, check-in 2027-02-10, 2n | error `NO_VALID_RATE` |
| G15 | Paradise pool-view, 2A, check-in 2026-11-29, 3n, HB | **100000** (32000+32000+36000), status `needs_review`, warning `SEASON_NEEDS_CONFIRMATION` |
| G16 | Paradise pool-view, 2A, 2026-12-24, 2n, requested HB | **158000**, warning `MEAL_BASIS_CHANGED`, status needs_review |
| G17 | Mara savanna-tent, 0A + children 7, 9 (own room), 2026-09-14, 1n | **19500** |
| G18 | Mara savanna-tent, 0A + children 6, 7, 9, 2026-09-14, 1n | **26000** |
| G19 | Mara savanna-tent, 2A + child 3, 2026-09-14, 1n | **32500**, warning `CHILD_AGE_UNCOVERED`, status needs_review |
| G20 | Nyali standard, 2A, 2026-03-01, 2n, BB | **24200** |
| G21 | Nyali standard, 2A, 2026-08-10, 1n, HB | **16000**, warning `SEASON_NEEDS_CONFIRMATION` |
| G22 | Flamingo superior-pool-view, 2A, 2026-04-02, 3n, AI (low, high, high) | **106050** (30450+37800+37800) |
| G23 | Two stays in one trip: Azure superior 2A 1n BB 2026-09-13 + G1 Mara stay | **118200** (20700 + 97500), 2 hotel lines |
| G24 | Mara savanna-tent, 2A, 2026-09-14, 1n, early check-in | **45500** (26000 + 75%×26000) |
| G25 | Mara savanna-tent, 1A + children 6, 9, 2026-09-14, 1n | **29250** (13000 + 9750 + 6500), warning `RULE_INTERPRETED` |

### 10.2 Contract, FX, component tests (`tests/engine/test_contract_fx.py`)

Use seed 9.2 + 9.3 (FX 129.00).

| # | Request | Expected |
|---|---|---|
| C1 | contract_first, Azure superior, 2A, 2025-05-10, 2n, BB | source 324 USD → cost **41796.00** KES |
| C2 | contract_first, Paradise pool-view, 2A, 2025-02-10, 1n, HB | 190 USD → **24510.00** KES |
| C3 | contract_first, Paradise pool-view, 1A, 2025-02-10, 1n | single = 80% × 190 = 152 USD → **19608.00** |
| C4 | contract_first, Paradise pool-view, 2A + child 6, 2025-02-10, 1n | 190 + 50%×95 = 237.5 USD → **30637.50** |
| C5 | rack_only for a 2026 date where a contract exists only for 2025 → uses rack; contract_first on 2026 date also falls back to rack | as rack |
| C6 | Tenant B (no contracts) asking Azure 2025-05-10 → `NO_VALID_RATE` (rack 2026 doesn't cover 2025) and never sees tenant A's contract | error |
| K1 | Components: cruiser-day ×1 vehicle × 3 days | cost 45000, sell **49500** |
| K2 | mara-fee-nonres-adult, 2 persons × 3 days (USD 100) | cost **77400.00** KES, markup 0 |
| K3 | sgr-nbo-msa-economy, 3 persons | cost 4500, sell **5000** (fixed 500 per line) |
| K4 | Manual flight 18500 × 2, kind flight | cost 37000, sell **38850** |
| K5 | Missing FX row (delete it) on a USD line | error `NO_FX_RATE` |

### 10.3 Conversation tests (`tests/conversation/`) — run with FakeLLM

1. Unknown number → "isn't registered" reply, no quote created.
2. "Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent" → reply contains `97,500` (cost) and `112,125` (sell) and a PDF is generated.
3. "Quote Mara Camp 2 adults" → bot asks for dates/nights in **one** message; next message "14 Sep 2026 for 3 nights" completes the quote.
4. After test 2: "same but riverview cottage" → v2 quote, hotel cost **142,500** ((38000 + 50% × 19000) × 3).
5. "add cruiser 3 days" after test 2 → quote includes vehicle line sell 49500.
6. "What's the child policy at Flamingo?" → reply mentions under 3 free and 50% for 4–11.
7. "Diani February 2027 2 adults 2 nights" → reply says no rates loaded; offers to draft a rate request.
8. Number guard test: every amount in the outbound text exists in the stored QuoteResult.
9. CLIENT reply contains no "cost", "markup", "margin", "rack", "contract".

### 10.4 Ingestion tests

- Anomaly checks fire on synthetic drafts: overlap, gap, `2025→2027` year span, Easter mismatch for a 2026 sheet using 18–21 Apr, missing value, child age gap (age 3), single > double, unchanged-from-previous.
- Easter algorithm: 2025 → 20 Apr, 2026 → 5 Apr, 2027 → 28 Mar.
- Upload flow with FakeLLM and a PDF named `prideinn-mara-2026.pdf` (generate a tiny PDF in the test with reportlab) → draft created → approve blocked while error anomaly open → resolve → approve → previous sheet superseded.

### 10.5 API / security tests

- Admin pages require login.
- Tenant isolation (contracts, quotes, tariffs, markups).
- WhatsApp webhook: verification GET; POST with a sample text payload (fixture from Meta docs shape) creates an inbound message and an outbound reply via LogChannel; duplicate `wa_message_id` ignored; bad signature rejected when secret set.

---

## 11. Admin UI pages (minimal but usable)

1. Login
2. Dashboard: counts, recent quotes, open anomalies
3. Properties → room types → rate sheets (list with status/version/validity)
4. Rate sheet upload → review page (7.1) → approve
5. Rate sheet detail: seasons with ranges (show a simple month calendar strip coloured by season), rates grid, rules, supplements, anomalies
6. Component tariffs CRUD
7. Markup rules CRUD
8. FX rates CRUD
9. Users / agents CRUD (phone numbers)
10. Quotes list + detail (internal breakdown, nights detail, warnings, links to both PDFs and client text)
11. Dev chat simulator (`/dev/chat`)
12. Manual quote form (same request fields as TripRequest) — useful when testing without chat

Plain and functional beats pretty. Use tables and forms.

---

## 12. Milestones (do in order; commit each)

| M | Deliverable | Done when |
|---|---|---|
| M1 | Repo skeleton, config, DB models, Alembic migration, Makefile, README, STATUS/DECISIONS files | `make install && make migrate && make test` runs |
| M2 | Seed loader for 9.1–9.3 | `make seed` idempotent; counts printed |
| M3 | **Pricing engine** + repo loader | All of 10.1 and 10.2 pass |
| M4 | Quote persistence, templates, client PDF, manual quote form + quotes pages | Quote from form shows breakdown; PDFs download |
| M5 | Conversation service + FakeLLM parser + dev chat simulator | 10.3 passes |
| M6 | WhatsApp channel (webhook, send, LogChannel) | 10.5 webhook tests pass |
| M7 | Ingestion: text extraction, LLM extraction (real + fake), anomaly checks, review/approve UI | 10.4 passes |
| M8 | Real LLM client (Anthropic) for parser + extraction, used only when key present; remaining admin CRUD | App runs with and without key |
| M9 | Polish: README walkthrough, `.env.example`, Docker compose, STATUS.md final | Owner can follow README from zero |

---

## 13. Final checks before you stop

- [ ] `make lint` clean, `make test` green (xfails explained in DECISIONS.md)
- [ ] `make dev` starts; `/admin` login works with seed admin; `/dev/chat` produces the G1/G2 quote from a natural message
- [ ] README has: setup, env vars, how to seed, how to run tests, how to connect WhatsApp (Meta app, phone number ID, token, verify token, webhook URL via a tunnel like ngrok/cloudflared), how to add an agent phone number, how to upload a rate sheet
- [ ] STATUS.md lists: what works, what's stubbed, every assumption the owner must confirm (all `needs_confirmation` seasons, demo tariffs, FX), and the next 5 recommended tasks
- [ ] No secrets committed; `.env` in `.gitignore`

## 14. Env vars (`.env.example`)

```
DATABASE_URL=sqlite:///./app.db
SECRET_KEY=change-me
SEED_ADMIN_EMAIL=admin@demo.ke
SEED_ADMIN_PASSWORD=changeme
ANTHROPIC_API_KEY=
LLM_MODEL=claude-sonnet-5-5
WHATSAPP_TOKEN=
WHATSAPP_PHONE_NUMBER_ID=
WHATSAPP_VERIFY_TOKEN=dev-verify-token
WHATSAPP_APP_SECRET=
APP_TIMEZONE=Africa/Nairobi
```
