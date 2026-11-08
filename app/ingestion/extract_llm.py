"""Page text -> draft rate-sheet JSON via the LLM (or FakeLLMClient), validated with pydantic.

The model copies what is printed. It never computes, converts or fills in numbers; anything it
can't map goes to `unparsed_notes`, and deterministic anomaly checks run on the result.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from pydantic import ValidationError

from app.ingestion.extract_text import PageText
from app.ingestion.schema import ExtractedSheet, lenient_parse, tool_schema
from app.llm.base import LLMClient

log = logging.getLogger(__name__)

TOOL_NAME = "extract_rate_sheet"
TOOL_DESCRIPTION = "Record the hotel rate sheet printed on this page as structured data."

SYSTEM_PROMPT = """You turn one page of a Kenyan hotel rate sheet into structured JSON.

Rules — follow exactly:
- Copy every number exactly as printed. Never compute, convert, round, infer or fill in a number.
  If a value is missing or unclear, leave it null and describe it in unparsed_notes.
- One rate sheet per hotel page. If the page is not a rate sheet (cover, terms, contacts), set
  is_rate_page to false and omit sheet.
- Dates as YYYY-MM-DD. Keep each season's printed date text verbatim in source_text, and each
  rule's printed wording verbatim in its source_text. Do not "fix" years that look wrong.
- rates: one entry per room type per season; `single` and `double` as printed. If the sheet
  prints per-person-sharing prices, set rate_unit to per_person_sharing and put that value in
  `double`.
- Map child / occupancy policies to these rule_type values only:
  child_free_below {age}, child_band {min,max}, child_sharing_pct {pct},
  child_with_single_adult_pct {pct}, children_own_room {one_or_two, three} or {pct_of_double},
  third_adult_pct {pct}, single_pct_of_double {pct}, early_late_pct {pct}.
  Anything else goes to unparsed_notes.
- Meal upgrades (e.g. "HB supplement KES 3,500 per person per night") are supplements of kind
  meal_upgrade with from_basis/to_basis.
- Put anything you are unsure about in unparsed_notes. Accuracy beats completeness."""


@dataclass
class ExtractionResult:
    sheet: ExtractedSheet
    problems: list[str] = field(default_factory=list)
    pages: list[int] = field(default_factory=list)
    page_text: str = ""

    @property
    def incomplete(self) -> bool:
        return bool(self.problems or self.sheet.missing_required())


def _user_prompt(filename: str, page: PageText, error: str | None = None) -> str:
    msg = f"Filename: {filename}\nPage {page.number} text:\n{page.as_prompt()}"
    if error:
        msg += (
            "\n\nYour previous answer failed validation with this error. Return corrected JSON:\n"
            + error
        )
    return msg


def extract_page(llm: LLMClient, filename: str, page: PageText) -> ExtractionResult | None:
    """One LLM call (plus one retry on validation failure). None when not a rate page."""
    schema = tool_schema()
    error: str | None = None
    raw: dict | None = None
    for attempt in range(2):
        raw = llm.structured(
            system=SYSTEM_PROMPT,
            user=_user_prompt(filename, page, error),
            tool_name=TOOL_NAME,
            tool_description=TOOL_DESCRIPTION,
            schema=schema,
            max_tokens=12000,
            effort="medium",
        )
        if not raw.get("is_rate_page", True) and not raw.get("sheet"):
            return None
        try:
            sheet = ExtractedSheet.model_validate(raw.get("sheet") or {})
            return ExtractionResult(sheet=sheet, pages=[page.number], page_text=page.as_prompt())
        except ValidationError as exc:
            error = json.dumps(exc.errors(include_url=False), default=str)[:4000]
            log.warning("extraction validation failed (attempt %s): %s", attempt + 1, error[:300])
    sheet, problems = lenient_parse((raw or {}).get("sheet"), fallback_name="")
    return ExtractionResult(
        sheet=sheet,
        problems=["validation failed twice: " + (error or "")[:500], *problems],
        pages=[page.number],
        page_text=page.as_prompt(),
    )


def extract_document(
    llm: LLMClient, filename: str, pages: list[PageText]
) -> list[ExtractionResult]:
    """Run every page; merge pages that resolve to the same hotel (continuation pages)."""
    results: list[ExtractionResult] = []
    by_name: dict[str, ExtractionResult] = {}
    for page in pages:
        try:
            res = extract_page(llm, filename, page)
        except Exception as exc:  # noqa: BLE001 - one bad page must not lose the others
            log.exception("extraction failed on page %s", page.number)
            res = ExtractionResult(
                sheet=ExtractedSheet.model_validate({"property": {"name": ""}}),
                problems=[f"page {page.number}: LLM call failed ({type(exc).__name__})"],
                pages=[page.number],
                page_text=page.as_prompt(),
            )
        if res is None:
            continue
        key = res.sheet.property.name.strip().lower()
        if key and key in by_name:
            prev = by_name[key]
            prev.pages += res.pages
            prev.page_text += "\n\n" + res.page_text
            continue
        if key:
            by_name[key] = res
        results.append(res)
    if not results:
        text = "\n\n".join(p.as_prompt() for p in pages)
        results.append(
            ExtractionResult(
                sheet=ExtractedSheet.model_validate({"property": {"name": ""}}),
                problems=["no rate sheet recognised in the document"],
                pages=[p.number for p in pages],
                page_text=text,
            )
        )
    return results
