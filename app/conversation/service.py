"""Channel-agnostic conversation logic (WhatsApp webhook and dev chat both call this)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.channels.base import Channel
from app.config import Settings
from app.conversation import templates as T
from app.conversation.parser import ParsedMessage, context_from_pricing, month_label, parse
from app.conversation.policy import answer_policy, policy_sheet
from app.conversation.state import ConversationState, TripDraft
from app.db import utcnow
from app.engine.quote import sheets_for
from app.engine.seasons import winning_season
from app.engine.types import (
    Child,
    ComponentLine,
    HotelStay,
    ManualLine,
    PricingContext,
    RateSheetData,
    RoomRequest,
    TripRequest,
)
from app.models import Conversation, Message, Quote, Tenant, User
from app.quotes.service import build_view, ensure_pdf, get_quote, price_and_store
from app.repo.pricing import load_pricing_context

log = logging.getLogger(__name__)

RESIDENCY_LABEL = {"citizen": "citizens", "resident": "residents", "non_resident": "non-residents"}
BASIS_LONG = {
    "BB": "bed & breakfast",
    "HB": "half board",
    "FB": "full board",
    "AI": "all inclusive",
}
SIMPLE_KEYS = (
    "property_slug",
    "check_in",
    "check_out",
    "nights",
    "month",
    "adults",
    "room_type_slug",
    "meal_basis",
    "rooms",
    "residency",
    "park_fees",
    "early_check_in",
    "late_check_out",
    "rate_preference",
)


def normalize_phone(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if raw.strip().startswith("+"):
        return "+" + digits
    if digits.startswith("0") and len(digits) == 10:  # Kenyan local format 07xx...
        return "+254" + digits[1:]
    return "+" + digits


@dataclass
class Reply:
    body: str
    media_path: Path | None = None
    filename: str | None = None


# --------------------------------------------------------------------------- draft helpers


def apply_patch(draft: TripDraft, patch: dict) -> TripDraft:
    before_prop = draft.property_slug
    before_check_in = draft.check_in
    for key in SIMPLE_KEYS:
        if key in patch and patch[key] is not None:
            setattr(draft, key, patch[key])

    if "property_slug" in patch and patch["property_slug"] != before_prop:
        if "room_type_slug" not in patch:
            draft.room_type_slug, draft.room_defaulted = None, False
        if draft.basis_defaulted and "meal_basis" not in patch:
            draft.meal_basis, draft.basis_defaulted = None, False
    if "room_type_slug" in patch:
        draft.room_defaulted = False
    if "meal_basis" in patch:
        draft.basis_defaulted = False
    if "check_in" in patch:
        draft.month = None
        if (
            patch["check_in"] != before_check_in
            and draft.basis_defaulted
            and "meal_basis" not in patch
        ):
            draft.meal_basis, draft.basis_defaulted = None, False
        if "check_out" not in patch and draft.nights:
            draft.check_out = None
    if "check_out" in patch and "nights" not in patch:
        draft.nights = None
    if "nights" in patch:
        draft.check_out = None
    if patch.get("add_nights"):
        base = draft.effective_nights or 0
        draft.nights = max(1, base + int(patch["add_nights"]))
        draft.check_out = None

    if patch.get("no_children"):
        draft.child_ages, draft.child_count = [], 0
    if "child_ages" in patch:
        draft.child_ages = list(patch["child_ages"])
        draft.child_count = max(patch.get("child_count") or 0, len(draft.child_ages))
    elif "child_count" in patch:
        draft.child_count = patch["child_count"]
        if len(draft.child_ages) != draft.child_count:
            draft.child_ages = []

    for comp in patch.get("add_components") or []:
        draft.components = [c for c in draft.components if c["tariff_slug"] != comp["tariff_slug"]]
        draft.components.append(dict(comp))
    for man in patch.get("add_manual") or []:
        draft.manual.append(dict(man))
    for note in patch.get("assumptions") or []:
        if note not in draft.assumptions:
            draft.assumptions.append(note)
    return draft


def missing_fields(draft: TripDraft) -> list[str]:
    missing = []
    if not draft.property_slug:
        missing.append("property")
    if not draft.check_in:
        missing.append("check_in")
    if not draft.effective_nights:
        missing.append("nights")
    if draft.adults is None:
        missing.append("adults")
    if draft.child_count and len(draft.child_ages) < draft.child_count:
        missing.append("child_ages")
    if draft.park_fees and not draft.residency:
        missing.append("residency")
    return missing


def _covering_sheet(
    ctx: PricingContext, tenant_id: str, slug: str, d: date, pref: str
) -> RateSheetData | None:
    visible = [s for s in sheets_for(ctx, tenant_id, slug) if s.covers(d)]
    if pref == "rack_only":
        visible = [s for s in visible if s.kind == "rack"]
    contracts = [s for s in visible if s.kind == "contract"]
    pool = contracts or visible
    return max(pool, key=lambda s: s.valid_from) if pool else None


def apply_defaults(draft: TripDraft, ctx: PricingContext, tenant_id: str) -> list[str]:
    """Fill room type (cheapest standard) and meal basis (the basis sold on check-in)."""
    notes: list[str] = []
    prop = ctx.properties[draft.property_slug]
    sheet = _covering_sheet(ctx, tenant_id, prop.slug, draft.check_in, draft.rate_preference)
    season = winning_season(sheet, draft.check_in) if sheet else None
    if not draft.room_type_slug:
        standard = [rt for rt in prop.room_types.values() if rt.occupancy_kind == "standard"]
        pool = standard or list(prop.room_types.values())
        chosen = None
        if sheet and season:
            priced = [
                (sheet.rates[(season.slug, rt.slug)].double, rt)
                for rt in pool
                if (season.slug, rt.slug) in sheet.rates
                and sheet.rates[(season.slug, rt.slug)].double is not None
            ]
            if priced:
                chosen = min(priced, key=lambda x: x[0])[1]
        if chosen is None and pool:
            chosen = sorted(pool, key=lambda r: r.name)[0]
        if chosen:
            draft.room_type_slug, draft.room_defaulted = chosen.slug, True
    if draft.room_defaulted and draft.room_type_slug in prop.room_types:
        notes.append(
            f"Room: {prop.room_types[draft.room_type_slug].name} (cheapest standard room — "
            "name another room to change)."
        )
    if not draft.meal_basis:
        draft.meal_basis = season.meal_basis if season else "BB"
        draft.basis_defaulted = True
    if draft.basis_defaulted:
        notes.append(
            f"Meal basis: {draft.meal_basis} ({BASIS_LONG.get(draft.meal_basis, '')} is what "
            f"{prop.name} sells on those dates — say BB/HB/FB/AI to change)."
        )
    return notes


def split_rooms(adults: int, ages: list[int], n: int) -> list[tuple[int, list[int]]]:
    rooms: list[list] = [[0, []] for _ in range(n)]
    for i in range(adults):
        rooms[i % n][0] += 1
    for j, age in enumerate(ages):
        rooms[j % n][1].append(age)
    return [(a, c) for a, c in rooms]


def build_trip_request(
    draft: TripDraft, ctx: PricingContext, tenant_id: str
) -> tuple[TripRequest, list[str]]:
    notes: list[str] = []
    nights = draft.effective_nights or 1
    adults = draft.adults or 0
    ages = list(draft.child_ages)
    n_rooms = draft.rooms or (math.ceil(adults / 2) if adults >= 4 else 1)
    if not draft.rooms and n_rooms > 1:
        notes.append(
            "Guests split across rooms, adults spread evenly — say e.g. 'one room' to change."
        )
    rooms = [
        RoomRequest(draft.room_type_slug, a, [Child(x) for x in c])
        for a, c in split_rooms(adults, ages, n_rooms)
    ]
    stay = HotelStay(
        property_slug=draft.property_slug,
        check_in=draft.check_in,
        nights=nights,
        meal_basis=draft.meal_basis,
        rooms=rooms,
        early_check_in=draft.early_check_in,
        late_check_out=draft.late_check_out,
    )
    pax = adults + len(ages)
    components = [
        ComponentLine(
            tariff_slug=c["tariff_slug"],
            quantity=Decimal(str(c.get("quantity") or 1)),
            days=int(c.get("days") or nights),
            persons=int(c.get("persons") or max(pax, 1)),
        )
        for c in draft.components
    ]
    if draft.park_fees and draft.residency:
        prop = ctx.properties[draft.property_slug]
        fees = [
            t
            for t in ctx.tariffs
            if t.kind == "park_fee" and t.resident_category == draft.residency
        ]
        local = [t for t in fees if prop.slug in t.slug or prop.region in t.slug]
        if local:
            n_child = len([a for a in ages if a >= 3])
            for t in local:
                persons = adults if t.age_band != "child" else n_child
                if persons > 0:
                    components.append(
                        ComponentLine(t.slug, Decimal("1"), days=nights, persons=persons)
                    )
        else:
            notes.append(
                f"No park-fee tariff for {RESIDENCY_LABEL.get(draft.residency, draft.residency)} at "
                f"{prop.name} on file — quoted without park fees."
            )
    manual = [
        ManualLine(
            kind=m.get("kind", "other"),
            description=m.get("description", "Manual item"),
            unit_cost=Decimal(str(m["unit_cost"])),
            quantity=int(m.get("quantity") or max(pax, 1)),
            currency=m.get("currency", "KES"),
        )
        for m in draft.manual
    ]
    return (
        TripRequest(
            tenant_id=tenant_id,
            stays=[stay],
            components=components,
            manual=manual,
            rate_preference=draft.rate_preference,
        ),
        notes,
    )


def month_coverage(
    ctx: PricingContext, tenant_id: str, slug: str, month: str
) -> tuple[bool, date | None]:
    y, m = (int(x) for x in month.split("-"))
    start = date(y, m, 1)
    end = (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)
    sheets = sheets_for(ctx, tenant_id, slug)
    covered = any(s.valid_from <= end and s.valid_to >= start for s in sheets)
    latest = max((s.valid_to for s in sheets), default=None)
    return covered, latest


# --------------------------------------------------------------------------- service


class ConversationService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        llm,
        channel: Channel,
        today: date | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.llm = llm
        self.channel = channel
        self.today = today or settings.today()

    # ---- entry point
    def handle_inbound(
        self, phone: str, text: str, wa_message_id: str | None = None
    ) -> list[Message]:
        db = self.db
        phone = normalize_phone(phone)
        if wa_message_id and db.scalar(
            select(Message.id).where(Message.wa_message_id == wa_message_id)
        ):
            log.info("duplicate WhatsApp message %s ignored", wa_message_id)
            return []
        user = db.scalar(select(User).where(User.phone_e164 == phone, User.active.is_(True)))
        if user is None:
            db.add(
                Message(direction="in", body=text, phone_e164=phone, wa_message_id=wa_message_id)
            )
            out = self._send(None, phone, Reply(T.NOT_REGISTERED))
            db.commit()
            return [out]

        tenant = db.get(Tenant, user.tenant_id)
        conv = db.scalar(select(Conversation).where(Conversation.agent_id == user.id))
        if conv is None:
            conv = Conversation(tenant_id=tenant.id, agent_id=user.id, state_json={})
            db.add(conv)
            db.flush()
        db.add(
            Message(
                conversation_id=conv.id,
                direction="in",
                body=text,
                phone_e164=phone,
                wa_message_id=wa_message_id,
            )
        )
        db.commit()  # the inbound message is kept even if handling fails below
        conv_id = conv.id
        state = ConversationState.from_json(conv.state_json)
        ctx = load_pricing_context(db, tenant.id, self.today)
        pctx = context_from_pricing(ctx, self.today)
        parsed = parse(text, state, pctx, self.llm)
        log.info("parsed %s: %s %s", phone, parsed.intent, parsed.request_patch)
        try:
            replies = self._dispatch(parsed, state, ctx, tenant, user)
        except Exception:  # noqa: BLE001 - never leave the agent without an answer
            log.exception("conversation failure")
            db.rollback()
            replies = [Reply("Sorry — something went wrong on my side. Please try again.")]
            conv = db.get(Conversation, conv_id)
            state = ConversationState.from_json(conv.state_json)
        conv.state_json = state.to_json()
        conv.last_message_at = utcnow()
        outs = [self._send(conv, phone, r) for r in replies]
        db.commit()
        return outs

    def _send(self, conv: Conversation | None, phone: str, reply: Reply) -> Message:
        wa_id = None
        try:
            if reply.media_path:
                wa_id = self.channel.send_document(
                    phone, reply.media_path, reply.filename or reply.media_path.name, reply.body
                )
            else:
                wa_id = self.channel.send_text(phone, reply.body)
        except Exception:  # noqa: BLE001 - message is still logged for the dev chat / admin
            log.exception("channel send failed")
        msg = Message(
            conversation_id=conv.id if conv else None,
            direction="out",
            body=reply.body,
            media_path=str(reply.media_path) if reply.media_path else None,
            wa_message_id=wa_id,
            phone_e164=phone,
        )
        self.db.add(msg)
        self.db.flush()
        return msg

    # ---- intents
    def _dispatch(
        self,
        parsed: ParsedMessage,
        state: ConversationState,
        ctx: PricingContext,
        tenant: Tenant,
        user: User,
    ) -> list[Reply]:
        intent = parsed.intent
        if intent == "help":
            return [Reply(T.HELP_TEXT)]
        if intent in ("send_pdf", "client"):
            return self._client_outputs(state, tenant, with_text=intent == "client")
        if intent == "draft_rate_request":
            pending = state.pending_rate_request
            if not pending:
                return [Reply("Tell me which property and dates you need rates for.")]
            prop = ctx.properties.get(pending["property_slug"])
            name = prop.name if prop else pending["property_slug"]
            return [Reply(T.render_rate_request(name, pending["period"], tenant.name))]
        if intent == "policy_question":
            slug = parsed.property_slug
            prop = ctx.properties.get(slug) if slug else None
            if prop is None:
                return [Reply("Which property? e.g. 'What's the child policy at Flamingo?'")]
            sheet = policy_sheet(ctx, prop.slug, self.today)
            return [Reply(answer_policy(prop, sheet, parsed.policy_topic or "general"))]
        if intent == "new_quote":
            state.draft = apply_patch(TripDraft(), parsed.request_patch)
            state.draft_parent_id = None
            state.pending_rate_request = None
            return self._progress(state, ctx, tenant, user)
        if intent == "continue":
            state.draft = apply_patch(state.draft or TripDraft(), parsed.request_patch)
            return self._progress(state, ctx, tenant, user)
        if intent == "modify_quote":
            if state.last_draft is None:
                state.draft = apply_patch(TripDraft(), parsed.request_patch)
                return self._progress(state, ctx, tenant, user)
            if not parsed.request_patch:
                return [Reply(T.render_not_understood())]
            state.draft = apply_patch(state.last_draft.copy(), parsed.request_patch)
            state.draft_parent_id = state.last_quote_id
            return self._progress(state, ctx, tenant, user)
        return [Reply(T.render_not_understood())]

    def _client_outputs(
        self, state: ConversationState, tenant: Tenant, with_text: bool
    ) -> list[Reply]:
        quote = get_quote(self.db, tenant.id, state.last_quote_id) if state.last_quote_id else None
        if quote is None:
            return [Reply(T.render_no_quote_yet())]
        view = build_view(self.db, quote)
        if quote.status == "error":
            return [Reply(T.render_cannot_send_client(view))]
        pdf = ensure_pdf(self.db, self.settings.data_path, quote, "client")
        replies = []
        if with_text:
            replies.append(Reply(T.render_client_message(view)))
        replies.append(
            Reply(f"Quote {view.ref} (PDF)", media_path=pdf, filename=f"{view.filename_stem}.pdf")
        )
        return replies

    def _progress(
        self, state: ConversationState, ctx: PricingContext, tenant: Tenant, user: User
    ) -> list[Reply]:
        draft = state.draft
        prop = ctx.properties.get(draft.property_slug) if draft.property_slug else None
        if draft.property_slug and prop is None:
            draft.property_slug = None
        missing = missing_fields(draft)

        if "check_in" in missing and draft.month and prop:
            covered, latest = month_coverage(ctx, tenant.id, prop.slug, draft.month)
            if not covered:
                state.pending_rate_request = {
                    "property_slug": prop.slug,
                    "period": month_label(draft.month),
                }
                state.missing = missing
                return [
                    Reply(T.render_no_rates_for_month(prop.name, month_label(draft.month), latest))
                ]

        if missing:
            state.missing = missing
            choices = (
                sorted(p.name for p in ctx.properties.values()) if "property" in missing else []
            )
            text = T.render_missing(missing, prop.name if prop else None, choices)
            if draft.month and "check_in" in missing:
                text += f" (Which day in {month_label(draft.month)}?)"
            return [Reply(text)]

        notes = apply_defaults(draft, ctx, tenant.id)
        trip, build_notes = build_trip_request(draft, ctx, tenant.id)
        notes += build_notes + list(draft.assumptions)
        parent = (
            get_quote(self.db, tenant.id, state.draft_parent_id) if state.draft_parent_id else None
        )
        quote = price_and_store(
            self.db, tenant=tenant, agent_id=user.id, request=trip, today=self.today, parent=parent
        )
        state.last_quote_id = quote.id
        state.last_draft = draft
        state.draft = None
        state.missing = []
        state.draft_parent_id = None
        view = build_view(self.db, quote)
        if quote.status == "error":
            if any(e.code == "NO_VALID_RATE" for e in view.result.errors):
                state.pending_rate_request = {
                    "property_slug": draft.property_slug,
                    "period": f"stays from {draft.check_in.strftime('%d %b %Y')}",
                }
            return [Reply(T.render_agent_breakdown(view, notes))]
        state.pending_rate_request = None
        pdf = ensure_pdf(self.db, self.settings.data_path, quote, "client")
        return [
            Reply(T.render_agent_breakdown(view, notes)),
            Reply(
                f"Quote {view.ref} (client PDF)",
                media_path=pdf,
                filename=f"{view.filename_stem}.pdf",
            ),
        ]


def latest_quote(db: Session, tenant_id: str) -> Quote | None:
    return db.scalar(
        select(Quote).where(Quote.tenant_id == tenant_id).order_by(Quote.created_at.desc())
    )
