"""Checks an assistant answer against the database before anyone sees it.

Round 2, 2.4. Every case or report reference must exist and be in the asking
user's scope; every date written next to a case must be one of that case's
real dates; a claim that a case has no action plan, or a stated plan
progress, must match the plan. The runner retries once with the problems
listed, then falls back to `safe_answer`, which is built only from records.
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from django.utils import timezone

from apps.core.arabic import _MONTHS as AR_MONTHS
from apps.core.arabic import date_ar
from apps.core.permissions import scope_reports
from apps.core.refs import record_code

REF = re.compile(r"(?<![A-Za-z])(REC|RPT)[-\s]?0*(\d+)\b", re.IGNORECASE)
EN_MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_EN = re.compile(r"\b(\d{1,2})\s+(" + "|".join(EN_MONTHS) + r")\s+(\d{4})\b", re.IGNORECASE)
_EN_US = re.compile(r"\b(" + "|".join(EN_MONTHS) + r")\s+(\d{1,2}),?\s+(\d{4})\b", re.IGNORECASE)
_AR = re.compile(r"(\d{1,2})\s+(" + "|".join(AR_MONTHS) + r")\s+(\d{4})")
_PERCENT = re.compile(r"(\d{1,3})\s*[%٪]")
_NO_PLAN = re.compile(
    r"(no (approved )?action plan|without an? (action )?plan|plan (is )?(missing|not (yet )?submitted)|"
    r"has(n't| not) (submitted|got) an? (action )?plan|لا توجد (لها )?خطة|بدون خطة|لم تُ?قدَّ?م (بعد )?خطة|خطة العمل (غير موجودة|مفقودة))",
    re.IGNORECASE,
)


PLAN_STATUS = {
    "submitted": {"en": "awaiting review", "ar": "بانتظار المراجعة"},
    "approved": {"en": "approved", "ar": "معتمدة"},
    "revision_required": {"en": "returned for revision", "ar": "مطلوب تعديلها"},
}


@dataclass
class Problem:
    # unknown_reference | wrong_date | plan_missing_claim | wrong_progress |
    # wrong_days_overdue | invented_quote | wrong_count | location_claim
    kind: str
    ref: str
    detail: str


_QUOTE = re.compile(r"«([^»]{3,300})»|“([^”]{3,300})”|\"([^\"]{3,300})\"")
_DAYS = re.compile(r"(\d{1,4})\s*(?:days?|يوماً|يوما|يوم|أيام|ايام)", re.IGNORECASE)
_OVERDUE_WORD = re.compile(r"overdue|late|متأخر|تأخر", re.IGNORECASE)

# Count words -> the aggregates (facts.aggregates) a number next to them may equal.
_COUNT_WORDS = (
    (r"overdue|متأخر", ("overdue",)),
    (r"high[- ]risk|عالية الخطورة", ("high_risk_open",)),
    (r"reopen|أُ?عيد فتح|إعادة فتح", ("reopened_by_council", "reopened_now")),
    (r"approved (?:action )?plans?|خطط? (?:العمل )?(?:ال)?معتمدة", ("approved_plans",)),
    (r"ratified|مصادق عليها|المصادق", ("reports_ratified",)),
    (r"awaiting ratification|بانتظار (?:ال)?مصادقة", ("reports_awaiting_ratification",)),
    (r"closure decision|قرار (?:ال)?إغلاق", ("awaiting_closure_decision",)),
    (r"insufficient|غير كاف", ("returned_insufficient",)),
    (r"drafts?|مسود", ("draft_recommendations", "draft_reports")),
    (r"\bclosed\b|مغلقة|أُغلقت", ("closed", "closed_by_council")),
    (r"\bopen\b|مفتوحة", ("open",)),
)


def _norm_text(value):
    return re.sub(r"\s+", " ", (value or "")).strip().strip(".،,:;").lower()


def _dates_in(text: str) -> list[datetime.date]:
    found = []
    for y, m, d in _ISO.findall(text):
        found.append((int(y), int(m), int(d)))
    for d, month, y in _EN.findall(text):
        found.append((int(y), EN_MONTHS.index(month.lower()) + 1, int(d)))
    for month, d, y in _EN_US.findall(text):
        found.append((int(y), EN_MONTHS.index(month.lower()) + 1, int(d)))
    for d, month, y in _AR.findall(text):
        found.append((int(y), AR_MONTHS.index(month) + 1, int(d)))
    out = []
    for y, m, d in found:
        try:
            out.append(datetime.date(y, m, d))
        except ValueError:
            out.append(None)
    return out


def _local(value):
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return timezone.localtime(value).date()
    return value


def plan_progress(plan) -> int:
    """Average step progress (a done step counts 100), as the case page shows it."""
    steps = list(plan.steps.all()) if plan else []
    if not steps:
        return 0
    total = sum(100 if step.is_done else max(0, min(100, step.progress_percent or 0)) for step in steps)
    return round(total / len(steps))


def _case_texts(rec) -> list[str]:
    """Everything stored on a case that an answer may quote: its text and title,
    the response, every decision note, reason and required action."""
    from apps.audits.finding import case_title

    texts = [rec.text or "", case_title(rec.text, 120), case_title(rec.text), rec.root_cause or ""]
    try:
        response = rec.response
    except Exception:  # no response yet
        response = None
    if response is not None:
        texts += [getattr(response, "justification", "") or "", getattr(response, "review_notes", "") or ""]
    for record in rec.approvals.all():
        texts.append(record.notes or "")
    for decision in rec.verifications.all():
        texts += [decision.notes, decision.rejected_items, decision.rejection_reason, decision.required_action]
    for entry in rec.trail_entries.all():
        texts.append(str((entry.metadata or {}).get("notes") or ""))
    plan = getattr(rec, "action_plan", None)
    if plan is not None:
        texts.append(plan.notes or "")
        texts += [step.title for step in plan.steps.all()]
    return [_norm_text(text) for text in texts if text]


def case_facts(rec, user) -> dict:
    """The dates and plan facts an answer may state about one case."""
    from apps.workflow.presentation import facts as workflow_facts
    from apps.workflow.presentation import workflow_block

    plan = getattr(rec, "action_plan", None)
    workflow = workflow_block(rec, user)
    deadline = workflow.get("deadline") or {}
    dates = {
        _local(rec.created_at),
        _local(getattr(rec, "closed_at", None)),
        plan.target_date if plan else None,
        rec.report.response_deadline,
        datetime.date.fromisoformat(deadline["date"]) if deadline.get("date") else None,
    }
    if workflow.get("original_target_date"):
        dates.add(datetime.date.fromisoformat(workflow["original_target_date"]))
    for decision in rec.verifications.all():
        dates.add(_local(decision.created_at))
        dates.add(decision.action_deadline)
    for entry in rec.trail_entries.all():
        dates.add(_local(entry.created_at))
    return {
        "ref": record_code(rec.id),
        "status": rec.status,
        "has_plan": plan is not None,
        "plan_status": plan.status if plan else None,
        "plan_progress": plan_progress(plan) if plan else None,
        "deadline": deadline.get("date"),
        "dates": {d for d in dates if d},
        "days_overdue": workflow_facts(rec)["days_overdue"],
        "texts": _case_texts(rec),
    }


def _segments(answer: str):
    """(ref kind, number, text up to the next reference) for each reference."""
    matches = list(REF.finditer(answer))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(answer)
        # Stop at the end of the sentence or line that names the case.
        segment = answer[match.end():end]
        cut = re.search(r"[\n.؛;](\s|$)", segment)
        yield match.group(1).upper(), int(match.group(2)), segment[: cut.start() + 1] if cut else segment


def _places(user) -> list[str]:
    from apps.organizations.models import Municipality

    from .deterministic import _PLACES

    own = (user.municipality.name if user.municipality_id else "").lower()
    names = list(_PLACES) + list(Municipality.objects.exclude(pk=user.municipality_id).values_list("name", flat=True))
    return [name for name in names if name and name.lower() not in own and re.sub(r"^ال", "", name.lower()) not in own]


def _allowed_counts(user, agg=None) -> dict[str, set[int]]:
    """Each aggregate for the user's whole scope and for each department in
    it. G4: the scope figures are the message's own aggregates, and the
    department figures come from two grouped queries."""
    from django.db.models import Count, Q

    from apps.organizations.models import Department
    from apps.workflow.overdue import overdue_queryset

    from . import facts as F

    allowed: dict[str, set[int]] = {}

    def add(values):
        for key, value in values.items():
            if isinstance(value, int):
                allowed.setdefault(key, set()).add(value)

    add(agg if agg is not None else F.aggregates(user))
    departments = Department.objects.filter(municipality=user.municipality)
    if user.role in ("department_head", "employee"):
        departments = departments.filter(pk=user.department_id)
    issued = F.issued(user)
    rows = {
        row["report__department"]: row
        for row in issued.order_by().values("report__department").annotate(
            closed=Count("id", filter=Q(status="closed")),
            open=Count("id", filter=~Q(status="closed")),
            high_risk_open=Count("id", filter=Q(risk_level="high") & ~Q(status="closed")),
        )
    }
    overdue = dict(
        overdue_queryset(issued).order_by().values("report__department").annotate(c=Count("id")).values_list(
            "report__department", "c"
        )
    )
    for department_id in departments.values_list("id", flat=True):
        row = rows.get(department_id, {})
        add({
            "overdue": overdue.get(department_id, 0),
            "closed": row.get("closed", 0),
            "open": row.get("open", 0),
            "high_risk_open": row.get("high_risk_open", 0),
        })
    return allowed


def _count_problems(user, answer, agg=None) -> list[Problem]:
    text = answer
    for pattern in (REF, _ISO, _EN, _EN_US, _AR, _PERCENT, _DAYS):
        text = pattern.sub(" ", text)
    problems = []
    allowed = None
    for words, keys in _COUNT_WORDS:
        pattern = (
            rf"(\d{{1,5}})\s+(?:[^\s\d.،,:;]+\s+){{0,2}}?(?:{words})"
            rf"|(?:{words})[^\d\n.]{{0,25}}?\s*(\d{{1,5}})"
        )
        for match in re.finditer(pattern, text, re.IGNORECASE):
            number = int(match.group(1) or match.group(2))
            if allowed is None:
                allowed = _allowed_counts(user, agg)
            values = set().union(*(allowed.get(key, set()) for key in keys))
            if values and number not in values:
                problems.append(Problem("wrong_count", keys[0], f"{number} is not the number of {keys[0]} ({sorted(values)})"))
    return problems


def validate_answer(user, answer: str, question: str = "", agg=None) -> tuple[list[Problem], dict[str, dict]]:
    """Problems found, and the facts of every valid case named (by reference)."""
    from apps.audits.models import AuditReport

    from .tools import _issued, _qs

    problems: list[Problem] = []
    facts: dict[str, dict] = {}
    cases = _qs(user)
    issued = _issued(user)
    for kind, number, segment in _segments(answer):
        ref = record_code(number, kind)
        if kind == "RPT":
            if not scope_reports(AuditReport.objects.all(), user).filter(pk=number).exists():
                problems.append(Problem("unknown_reference", ref, "no such report in the user's scope"))
            continue
        rec = cases.filter(pk=number).first()
        if rec is None:
            problems.append(Problem("unknown_reference", ref, "no such recommendation in the user's scope"))
            continue
        if ref not in facts:
            facts[ref] = case_facts(rec, user)
            facts[ref]["issued"] = issued.filter(pk=number).exists()
        fact = facts[ref]
        for stated in _dates_in(segment):
            # Today's date is always a fair thing to state ("as of today, ...").
            if stated is None or (stated not in fact["dates"] and stated != timezone.localdate()):
                problems.append(Problem("wrong_date", ref, f"{stated or 'an invalid date'} is not a date of this case"))
        if fact["has_plan"] and _NO_PLAN.search(segment):
            problems.append(Problem(
                "plan_missing_claim", ref,
                f"the case has an action plan ({fact['plan_status']}, {fact['plan_progress']}%)",
            ))
        if fact["has_plan"] and re.search(r"(plan|progress|خطة|تقدم|إنجاز)", segment, re.IGNORECASE):
            for pct in _PERCENT.findall(segment):
                if int(pct) != fact["plan_progress"]:
                    problems.append(Problem("wrong_progress", ref, f"plan progress is {fact['plan_progress']}%, not {pct}%"))
        # D17: a quoted title, reason or note must be what is stored.
        for groups in _QUOTE.findall(segment):
            quoted = _norm_text(next(group for group in groups if group))
            if quoted and not any(quoted == text or quoted in text for text in fact["texts"]):
                problems.append(Problem("invented_quote", ref, f"'{quoted[:80]}' is not the title or a stored note of this case"))
        # D17: days overdue are the server's figure.
        if _OVERDUE_WORD.search(segment):
            for days in _DAYS.findall(segment):
                if int(days) != fact["days_overdue"]:
                    problems.append(Problem("wrong_days_overdue", ref, f"{ref} is {fact['days_overdue']} days overdue, not {days}"))
    # D17: every count matches the aggregate of the user's scope (or one department of it).
    problems += _count_problems(user, answer, agg)
    # D17: records hold no location; a place or another municipality is never a fact.
    from .deterministic import mentions_place

    for place in _places(user):
        if mentions_place(answer, place):
            problems.append(Problem("location_claim", place, "records hold no location; other municipalities are out of scope"))
            break
    return problems, facts


_RAW_CODE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")


def localize(text: str, lang: str) -> str:
    """D18: no raw status codes, no mistranslated stage, no repeated disclaimer."""
    from apps.workflow.presentation import STATUS_LABELS

    from .facts import PLAN_STATUS_LABELS, REPORT_STATUS_LABELS
    from .tools import ADVISORY_AR, ADVISORY_EN

    lang = "en" if lang == "en" else "ar"
    labels = {str(code): value[lang] for code, value in STATUS_LABELS.items()}
    for table in (REPORT_STATUS_LABELS, PLAN_STATUS_LABELS):
        for code, value in table.items():
            labels.setdefault(str(code), value[lang])
    labels.setdefault("head_review", "مراجعة رئيس الدائرة" if lang == "ar" else "Head review")
    out = _RAW_CODE.sub(lambda m: labels.get(m.group(0), m.group(0)), text or "")
    out = out.replace("مراجعة الرأس", "مراجعة رئيس الدائرة").replace("رأس الدائرة", "رئيس الدائرة")
    for advisory in (ADVISORY_AR, ADVISORY_EN):
        out = out.replace(advisory, "")
    return out.strip()


def correction_message(problems: list[Problem], facts: dict[str, dict], lang: str) -> str:
    """What the model is told when its first answer failed the checks."""
    lines = ["Your answer contradicts the database. Rewrite it using only the tool results. Problems:"]
    for problem in problems:
        lines.append(f"- {problem.ref}: {problem.detail}.")
    for ref, fact in facts.items():
        lines.append(
            f"- Facts for {ref}: status {fact['status']}; action plan "
            + (f"{fact['plan_status']} at {fact['plan_progress']}%" if fact["has_plan"] else "none")
            + (f"; binding deadline {fact['deadline']}" if fact["deadline"] else "")
            + "."
        )
    lines.append("Never name a case or report that the tools did not return. If data is missing, say so.")
    return "\n".join(lines)


def safe_answer(facts: dict[str, dict], lang: str) -> str:
    """Only what the database says, when the model could not be trusted twice."""
    from apps.workflow.presentation import status_label

    en = lang == "en"
    head = (
        "I could not verify the answer against the system's records, so it is not shown."
        if en else "تعذّر التحقق من الإجابة مقابل سجلات المنظومة، لذلك لا تُعرض."
    )
    if not facts:
        return head + (" Please ask about a specific recommendation number." if en else " يُرجى السؤال عن رقم توصية محدد.")
    lines = [head, "Verified records:" if en else "البيانات الموثّقة:"]
    for ref, fact in facts.items():
        status = PLAN_STATUS.get(fact["plan_status"], {}).get("en" if en else "ar", fact["plan_status"])
        plan = (
            (f"action plan {status}, {fact['plan_progress']}% done" if en else f"خطة العمل {status}، أُنجز {fact['plan_progress']}٪")
            if fact["has_plan"] else ("no action plan" if en else "لا توجد خطة عمل")
        )
        deadline = fact["deadline"]
        due = (
            (f"; binding deadline {deadline}" if en else f"؛ الموعد الملزم {date_ar(deadline)}") if deadline else ""
        )
        lines.append(f"- {ref}: {status_label(fact['status'], language=lang)}; {plan}{due}")
    return "\n".join(lines)
