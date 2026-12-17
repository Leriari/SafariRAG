# STATUS.md

_Last updated: M9 (final overnight build) · 2026-11-08_

**All milestones M1–M9 are done.** `make test` → **137 passed, 0 failed, 0 xfail**. `make lint` is
clean. No golden expected value was changed. Every judgement call is in `DECISIONS.md`.

## How to run (5 minutes)

```bash
make install            # Windows PowerShell: .\tasks.ps1 install
cp .env.example .env    #                     copy .env.example .env
make seed               # .\tasks.ps1 seed  — migrates, loads seed data, prints counts
make dev                # .\tasks.ps1 dev   — http://127.0.0.1:8000/login (admin@demo.ke / changeme)
```

Then open **Dev chat** (`/dev/chat`) and send
`Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent` → cost **97,500**, sell
**112,125**, client PDF. README §3 has a full walkthrough. I ran exactly this against a real
`uvicorn` server before finishing: login, dev-chat quote, PDF download, every admin page (200)
and the webhook verification all worked.

## What works

| Area | State |
|---|---|
| Pricing engine (`app/engine/`) | Done. Seasons/priorities/exclusions, meal-basis selection + upgrades, every occupancy rule in §6.4, early/late, components, manual lines, FX, markups + rounding, all warning/error codes. Pure (a test enforces no DB/web/network imports). Golden tests G1–G25, C1–C6, K1–K5 all pass. |
| Data model + migrations | All §5 tables (UUID keys, timestamps), one Alembic migration, verified to match the models (`alembic check`). Quotes are immutable (edits create v2, v3…). |
| Seed | `make seed`, idempotent, from YAML generated verbatim from SPEC §9. |
| Quotes | Stored with request/result JSON, FX snapshot, rate-sheet labels, validity. WhatsApp-style breakdown, client message, client PDF (sell only), internal PDF. Number guard test: every number in a reply exists in the stored result/request. |
| Conversation | Same service for WhatsApp and dev chat. New quote, "ask for everything missing in one message", modify (same but…, add a night, make it 3 adults, add cruiser 3 days, park fees + residency), PDF, CLIENT, policy questions, no-rates → DRAFT rate request, unregistered numbers. |
| WhatsApp | Webhook verify, signed POST, background processing, dedupe, status updates ignored, text + PDF sending via Graph API (`LogChannel` when no token). |
| Ingestion | pdfplumber text → LLM/Fake extraction (schema §7.2, validate + retry + salvage) → draft → all 10 anomaly checks → review page (edit seasons/ranges/rates/rules/supplements, resolve with note) → approve (blocked by open errors) → previous sheet superseded. |
| Real LLM | `AnthropicLLMClient` for chat parsing and extraction, only when `ANTHROPIC_API_KEY` is set; falls back to the rule parser on any failure. |
| Admin | Login, dashboard, properties/room types, rate sheets list/detail/upload/review, tariffs, markups, FX, users/agents, quotes list/detail, manual quote form, dev chat. Tenant isolation tested (contracts, quotes, tariffs, markups). |

## What's stubbed / not verified

- **No live external calls were made** (spec rule 0.2). The Anthropic client and the WhatsApp sender are tested against stub/mock transports only. First real runs: README §6 (WhatsApp) and set `ANTHROPIC_API_KEY` for the LLM.
- **Postgres not exercised.** The Docker daemon wasn't running here, so `docker-compose.yml` (Postgres 16 + app) is written but untested; SQLite is fully tested. The code uses only portable types (String UUIDs, Numeric, JSON, Date).
- **FakeLLM is regex-based.** It covers the spec's test messages and the common phrasings in README §3, not every way agents write. The real LLM parser handles free text; its output is re-validated in code.
- **Chat quotes are single-stay.** Multi-stay and mixed-occupancy rooms work in the engine and the manual quote form, not yet through chat.
- **Review page shows extracted text, not page images** (spec allows text when images are hard).
- The original PrideInn PDFs were not available. `seed/pdfs/` is empty, so real-PDF extraction quality is unknown.

## Assumptions you must confirm (they affect prices)

Seasons flagged `needs_confirmation` (quotes touching them are `needs_review` and the client copy says "Draft — subject to confirmation"):

1. **Paradise Holiday**: the sheet says "April, August & up to 19th December" while Shoulder is 1 May–30 Nov. Holiday is seeded as Apr, Aug and 1–19 Dec, overriding Shoulder.
2. **Flamingo Festive**: printed "20th Dec 2025 – 02nd Jan 2027", corrected to 20 Dec 2026–2 Jan 2027.
3. **Diani Festive**: printed "23rd Dec 2025 – 02nd Jan 2027", corrected to 23 Dec 2026–2 Jan 2027.
4. **Nyali HB Aug & Dec**: is HB compulsory in Aug and 1–21 Dec? Requesting HB is priced at the HB rate; requesting BB is still priced at BB.

Other data points:

5. **Nyali "Easter supplement rate to apply"** has no amount. It is seeded as *resolved*, so Easter dates quote **without** a supplement. Ask the hotel.
6. **Mara Camp 2026** High season lists 18–21 Apr (Easter 2025; Easter 2026 is 3–6 Apr), and all its rates are identical to 2025. Both are open warnings.
7. **Paradise rack 2026** has an open SEASON_GAP note: 1–2 Jan 2026 is on the 2025 festive sheet, which isn't loaded.
8. **Age 3 is uncovered** on every PrideInn sheet ("below 3 free", children 4–11). It is priced as a paying child and flagged `CHILD_AGE_UNCOVERED`.
9. **1 adult + 2 children** isn't defined on the sheets. It is priced at PP + 75% PP + 50% PP and flagged `RULE_INTERPRETED`.
10. **Demo tariffs are fake** (cruiser KES 15,000/day, JKIA transfer 4,000, Mara fees USD 100/50 non-resident only, SGR 1,500). Replace them in `/admin/tariffs`.
11. **FX USD/KES 129.00, dated 2025-01-01.** Add a current rate in `/admin/fx`.
12. **Markups** are the demo values (hotel 15%, vehicle/transfer 10%, park fees 0%, train +500 fixed, flights 5%).
13. **2025 contracts** are test fixtures: Paradise Shoulder ends 19 Dec (the sheet overlapped Festive on 20 Dec), and the "USD 20 per child meal" at city hotels is simplified to 50%.
14. Park fees in chat: adults use the adult tariff, children aged 3+ the child tariff, days = nights.

## Known issues / risks

- Admin forms have no CSRF tokens (the session cookie is SameSite=Lax). Add tokens before exposing the admin publicly. Set `SECRET_KEY`.
- Rack sheets are shared across agencies, so any agency admin can upload or approve a rack draft. A platform-admin role is the proper fix.
- Webhook processing runs in-process (FastAPI BackgroundTasks). Fine at MVP volume; use a queue if traffic grows.
- WhatsApp text replies are capped at 4,096 characters. Breakdowns are about 400–700 characters.

## Next 5 recommended tasks

1. **Confirm the 14 assumptions above** with PrideInn and your team. Replace demo tariffs, markups and FX with real values.
2. **Connect a WhatsApp test number end to end** (README §6), register your agents, and try real agent phrasings. Add failing ones to `tests/conversation/`.
3. **Put the real PrideInn PDFs in `seed/pdfs/`**, set `ANTHROPIC_API_KEY`, and upload them. Compare the drafts with the seed data and tune the extraction prompt (`app/ingestion/extract_llm.py`).
4. **Run on Postgres** with `docker compose up --build`, then deploy behind HTTPS with a real `SECRET_KEY` and CSRF protection.
5. **Multi-stay / multi-room chat quotes** (e.g. "2 nights Azure then 3 nights Mara"), plus a platform-admin role for shared rack sheets.
