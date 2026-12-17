# Safari Quote Assistant (MVP)

Kenyan travel agents send a trip request on WhatsApp in plain language and get back, within a
minute, an internal cost/markup/sell breakdown plus a client-ready message and PDF.

**AI is used only for language** (reading rate-sheet PDFs, understanding chat messages).
**Every number comes from deterministic code** — the pricing engine in `app/engine/` — and is
printed by code templates. No LLM ever produces a price.

- `STATUS.md` — what works today, what's stubbed, what you need to confirm. **Read this first.**
- `DECISIONS.md` — every judgement call made during the build, one line each.
- `SPEC.md` — the original specification.

---

## 1. Setup

Requirements: **Python 3.12**. On Linux/macOS (or Git Bash) use `make`; in Windows PowerShell
use `.\tasks.ps1`, which runs the same targets without `make`.

| Step | make | Windows PowerShell |
|---|---|---|
| Create venv + install | `make install` (or `make install PYTHON=/path/to/python3.12`) | `.\tasks.ps1 install` (or `.\tasks.ps1 install -Python C:\path\to\python.exe`) |
| Config | `cp .env.example .env` | `copy .env.example .env` |
| Create tables | `make migrate` | `.\tasks.ps1 migrate` |
| Load seed data (migrates first) | `make seed` | `.\tasks.ps1 seed` |
| Run the app | `make dev` | `.\tasks.ps1 dev` (port taken? `.\tasks.ps1 dev -Port 8001`) |
| Tests | `make test` | `.\tasks.ps1 test` |
| Lint | `make lint` | `.\tasks.ps1 lint` |

If PowerShell refuses to run scripts, use
`powershell -ExecutionPolicy Bypass -File .\tasks.ps1 dev`.

Then open <http://127.0.0.1:8000/login> and log in with the seed admin
(`admin@demo.ke` / `changeme`, from `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD`).

`make seed` is idempotent (upserts by slug) and prints row counts. It loads:

- `seed/prideinn_2026_rack.yaml` — 8 PrideInn properties, approved 2026 rack sheets (KES)
- `seed/demo_tenant.yaml` — tenant "Demo Safaris Ltd", admin + agent Wanjiku (+254700000002),
  FX USD/KES 129.00, **fake demo tariffs** and markups
- `seed/prideinn_2025_contract.yaml` — approved 2025 USD contract sheets (test fixture)

### Postgres

SQLite is the default (`DATABASE_URL=sqlite:///./app.db`). For Postgres 16:

```bash
docker compose up --build          # Postgres 16 + app on http://localhost:8000
```

or point a local install at it: `pip install -e ".[postgres]"` and
`DATABASE_URL=postgresql+psycopg://safari:safari@localhost:5432/safari`, then `make seed`.

---

## 2. Environment variables (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./app.db` | SQLAlchemy URL |
| `SECRET_KEY` | `change-me` | Signs the admin session cookie — **change it in production** |
| `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` | `admin@demo.ke` / `changeme` | Admin created by `make seed` |
| `ANTHROPIC_API_KEY` | empty | Empty → `FakeLLMClient` (regex chat parser, seed-matching PDF extraction). Set → real model |
| `LLM_MODEL` | `claude-sonnet-5-5` | Model for chat parsing and PDF extraction |
| `LLM_FALLBACKS` | `true` | Server-side refusal fallbacks (beta); auto-disabled if the API rejects them |
| `WHATSAPP_TOKEN` | empty | Empty → replies are only logged (visible in Dev chat / admin). Set → real sends |
| `WHATSAPP_PHONE_NUMBER_ID` | empty | Meta "Phone number ID" |
| `WHATSAPP_VERIFY_TOKEN` | `dev-verify-token` | Any string; must match what you type in Meta's webhook settings |
| `WHATSAPP_APP_SECRET` | empty | Meta App secret; when set, webhook signatures are verified |
| `WHATSAPP_API_VERSION` | `v21.0` | Graph API version |
| `APP_TIMEZONE` | `Africa/Nairobi` | Used for "today", relative dates and quote validity |
| `DATA_DIR` | `./var` | Generated PDFs and uploaded rate sheets |

---

## 3. Morning walkthrough (no keys needed)

1. `make install && make seed && make dev`, log in at `/login`.
2. **Dev chat** (`/dev/chat`, agent Wanjiku is preselected). Send:
   - `Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent` →
     breakdown with **cost 97,500 / sell 112,125** and a client PDF to download.
   - `same but riverview cottage` → v2, hotel cost 142,500.
   - `add cruiser 3 days` → adds the vehicle line (sell 49,500).
   - `CLIENT` → client message (sell prices only) + PDF.
   - `Quote Mara Camp 2 adults` then `14 Sep 2026 for 3 nights` → the bot asks for what's missing in one message.
   - `Quote Paradise 29 Nov 2026 3 nights 2 adults HB` → a `needs_review` quote; reply explains why.
   - `What's the child policy at Flamingo?` · `Diani February 2027 2 adults 2 nights` → `DRAFT`.
   - Type any unregistered number in "…or any number" to see the "isn't registered" reply.
3. **Quotes** (`/admin/quotes`) — internal breakdown with per-night detail, warnings, both PDFs.
4. **New quote** (`/admin/quotes/new`) — the same engine through a form (multi-stay, components, flights).
5. **Rate sheets** — open *PrideInn Paradise rack v1* to see seasons on a calendar strip, rates
   grid, rules, supplements and anomalies.

---

## 4. Upload a rate sheet

1. **Upload** (`/admin/rate-sheets/upload`): choose the PDF; optionally pick the property (or type
   a new property name), and the kind (rack = public/shared, contract = private to your agency).
2. Text is extracted with pdfplumber; the LLM turns each hotel page into a **draft** sheet.
   Without an API key the FakeLLM recognises the PrideInn hotels by name (e.g. a file called
   `prideinn-mara-2026.pdf`) and returns the seed data, so you can try the whole flow.
3. The review page shows the source text next to editable seasons/ranges, rates grid, rules and
   supplements. Deterministic checks (overlaps, gaps, suspicious years, Easter dates, missing
   amounts, child-age gaps, price patterns, unchanged-from-last-year, contract-above-rack) run
   after every edit. Extraction never guesses season priorities — overlapping seasons show up as
   `SEASON_OVERLAP`; give the season that should win a higher priority.
4. **Approve** is disabled while any `error` anomaly is unresolved. Fix the data or "resolve with
   note". Approving supersedes the previous approved sheet for the same property/kind/agency.
   Only approved sheets are used for pricing.

You can drop the original PDFs in `seed/pdfs/` for reference.

---

## 5. Add an agent phone number

**Users** (`/admin/users`) → add a row with role `agent` and the WhatsApp number (any format;
`0711 222 333` is stored as `+254711222333`). Unknown numbers get exactly one reply:
"This number isn't registered. Ask your agency admin to add you."

Also replace the **demo tariffs** (`/admin/tariffs`), check **markups** (`/admin/markups`) and
set a current **FX rate** (`/admin/fx`).

---

## 6. Connect WhatsApp (Meta Cloud API)

1. At <https://developers.facebook.com> create an app (type *Business*) and add the
   **WhatsApp** product. Meta gives you a test phone number.
2. In *WhatsApp → API Setup* copy the **Phone number ID** and a **token** (the temporary token
   works for testing; create a System User permanent token for production). Add your own phone
   as a test recipient.
3. In *App settings → Basic* copy the **App secret**.
4. Put them in `.env`: `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, and
   choose a `WHATSAPP_VERIFY_TOKEN`. Restart the app.
5. Expose your local server with a tunnel:
   `ngrok http 8000` or `cloudflared tunnel --url http://localhost:8000`.
6. In *WhatsApp → Configuration → Webhook* set the callback URL to
   `https://<your-tunnel-host>/webhooks/whatsapp` and the verify token to the same
   `WHATSAPP_VERIFY_TOKEN`; click *Verify and save*, then **subscribe to the `messages` field**.
7. Register the sending phone as an agent in `/admin/users`, then message the test number.

The webhook answers 200 immediately, processes messages in the background, ignores status
updates, de-duplicates by message id and (with `WHATSAPP_APP_SECRET` set) rejects bad
signatures. Every inbound/outbound message is stored and visible in the dev chat.

---

## 7. Project layout

```
app/engine/        pricing engine — pure functions, no DB/web/network imports (tested for that)
app/repo/          loads approved, tenant-visible DB rows into engine dataclasses
app/quotes/        quote persistence (immutable, versioned) + read model
app/conversation/  chat state, rule parser (FakeLLM), LLM parser, policy answers, reply templates
app/channels/      WhatsApp webhook + sender, log channel, dev chat simulator
app/ingestion/     pdfplumber text, LLM/fake extraction, anomaly checks, drafts/approve
app/llm/           LLMClient interface, Anthropic client, FakeLLMClient
app/pdf/           client + internal quote PDFs (ReportLab)
app/admin/         admin routes + Jinja/HTMX templates
seed/              seed YAML (generated from SPEC §9)
tests/             engine golden tests, contract/FX, conversation, ingestion, API/security
```
