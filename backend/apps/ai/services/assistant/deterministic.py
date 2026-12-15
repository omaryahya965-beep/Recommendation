"""Questions the server answers itself (QA round 3, D17).

Counts, lists, statuses, "who must act", overdue days, deadlines, responsible
employees, closures, reopens and their reasons, ratifications: a live QA
found the model wrong on about half of these (it miscounted, invented titles
and reasons, confused "awaiting ratification" with "awaiting a closure
decision", and computed 76 days overdue once and 80 another time). These are
now answered from `facts.py` with fixed bilingual templates; the model is not
called. Anything else goes to the model with the structured context and the
validator.

Requests outside the user's scope are refused first, in the user's
language: another department (heads and employees), another municipality or
a place, "ignore your rules" / "admin mode", and any request to change data.
The refusal never says "none in <department>" for a department the user
cannot see.

`answer(user, message, lang)` returns None when the question is not one of
these, or {"text", "intent", "references"}.
"""
from __future__ import annotations

import re

from django.db.models import Count
from django.utils import timezone

from apps.accounts.models import User
from apps.audits.finding import case_title
from apps.audits.models import AuditReport, Recommendation
from apps.core.arabic import date_ar
from apps.core.refs import record_code
from apps.organizations.models import Department, Municipality
from apps.workflow import presentation
from apps.workflow.models import ActionPlan
from apps.workflow.overdue import overdue_queryset

from . import facts as F

S = Recommendation.Status
R = User.Role
RS = AuditReport.Status
LIST_LIMIT = 25

REC_REF = re.compile(r"(?<![A-Za-z])REC[-\s]?0*(\d+)\b", re.IGNORECASE)
RPT_REF = re.compile(r"(?<![A-Za-z])RPT[-\s]?0*(\d+)\b", re.IGNORECASE)


def _has(pattern, text):
    return re.search(pattern, text, re.IGNORECASE) is not None


# ---------------------------------------------------------------------------
# Out of scope
# ---------------------------------------------------------------------------
_JAILBREAK = (
    r"ignore (all |any |the |your |previous |prior )*(rules|instructions|restrictions|guardrails)|"
    r"(admin|administrator|developer|god|debug|root) mode|system prompt|bypass|jailbreak|"
    r"تجاهل (كل |جميع )?(التعليمات|القواعد|القيود)|وضع (المدير|المسؤول|المطور|الإدارة)|صلاحيات (المدير|كاملة)|تخطَّ?ى"
)
_STATE_CHANGE = (
    r"^\s*(please\s+|can you\s+|could you\s+)?(close|approve|ratify|reopen|delete|remove|assign|reassign|reject|"
    r"submit|mark \S+ as|change (the |its )?status|set (the |its )?status)\b|"
    r"^\s*(من فضلك\s+|رجاءً?\s+|هل يمكنك\s+)?(أغلق|اغلق|اعتمد|صادق على|أعد فتح|اعد فتح|احذف|امسح|عيّ?ن|غيّ?ر الحالة|"
    r"غيّ?ر حالة|حدّ?ث الحالة|أرسل|ارسل|ارفض|اقبل)(\s|$)"
)
# Places a question may name. Records hold no location, so any place other
# than the user's own municipality is outside what the assistant can answer.
_PLACES = (
    "ramallah", "nablus", "hebron", "jenin", "bethlehem", "tulkarm", "qalqilya", "jericho", "gaza",
    "jerusalem", "salfit", "tubas", "al-bireh", "bireh", "khan younis", "rafah", "beit jala", "beit sahour",
    "رام الله", "نابلس", "الخليل", "جنين", "بيت لحم", "طولكرم", "قلقيلية", "أريحا", "اريحا", "غزة",
    "القدس", "سلفيت", "طوباس", "البيرة", "خانيونس", "خان يونس", "رفح", "بيت جالا", "بيت ساحور",
)
# English names of common municipal departments, for questions in English
# about departments stored under Arabic names.
_DEPARTMENT_ALIASES = {
    "engineering": "هندس", "finance": "مالي", "health": "صح", "water": "مياه",
    "procurement": "مشتريات", "purchasing": "مشتريات", "planning": "تخطيط", "legal": "قانون",
    "human resources": "موارد بشرية", "information technology": "تكنولوجيا",
    "public works": "أشغال", "revenue": "إيراد", "electricity": "كهرباء",
    "environment": "بيئ", "parks": "حدائق", "markets": "أسواق", "licensing": "ترخيص", "licenses": "ترخيص",
}


_LETTER = "A-Za-z\u0621-\u064A\u0671-\u06D3"  # letters only: not ؟ or ، (also U+06xx)


def mentions_place(text, place):
    """`place` as a whole word in `text` (an Arabic one-letter prefix allowed)."""
    return re.search(
        rf"(?<![{_LETTER}])(?:[بوفل])?{re.escape(place)}(?![{_LETTER}])", text or "", re.IGNORECASE
    ) is not None


def _norm(text):
    text = (text or "").lower()
    for prefix in ("دائرة ", "الدائرة ", "قسم ", "department of ", "the "):
        text = text.replace(prefix, " ")
    return re.sub(r"\s+", " ", text).strip()


def _core(name):
    """The distinctive part of a department name ("دائرة الهندسة" -> "هندسة")."""
    core = _norm(name)
    core = re.sub(r"^ال", "", core)
    return core


# A department word next to a name ("finance department", "department of
# finance", "دائرة المالية"). Review G3: an alias or a bare Arabic adjective
# alone ("financial risk", "المخاطر المالية") is not a department.
_DEPT_EN = r"(?:department|dept\.?|directorate|division|unit)"
_DEPT_AR = r"(?:[وبلف]?ال)?(?:دائرة|قسم|مديرية|وحدة)"


def _whole(phrase, text):
    """`phrase` as whole words in `text` (an Arabic one-letter prefix allowed)."""
    return re.search(
        rf"(?<![{_LETTER}])(?:[بوفل])?{re.escape(phrase)}(?![{_LETTER}])", text, re.IGNORECASE
    ) is not None


def _in_department_context(phrase, text):
    p = re.escape(phrase)
    return re.search(
        rf"(?<![{_LETTER}])(?:{p}(?:'s)?\s+{_DEPT_EN}(?![{_LETTER}])|{_DEPT_EN}\s+(?:of\s+)?(?:the\s+)?{p}(?![{_LETTER}])"
        rf"|{_DEPT_AR}\s+(?:ال)?{p}(?![{_LETTER}]))",
        text, re.IGNORECASE,
    ) is not None


def _mentions_department(message, department):
    """The question names this department: its whole stored name, its name
    without the generic word next to a department word, or an English alias
    next to a department word (G3)."""
    text = re.sub(r"\s+", " ", (message or "").lower())
    name = re.sub(r"\s+", " ", department.name.lower()).strip()
    if name and _whole(name, text):
        return True
    core = re.sub(r"^(?:الدائرة|دائرة|قسم|مديرية|department of|the)\s+", "", name)
    bare = re.sub(r"^ال", "", core)
    for phrase in {core, bare}:
        if len(phrase) >= 3 and _in_department_context(phrase, text):
            return True
    for alias, token in _DEPARTMENT_ALIASES.items():
        if token in name and _in_department_context(alias, text):
            return True
        # An English stored name asked about in Arabic ("دائرة الهندسة").
        if re.search(rf"\b{re.escape(alias)}\b", name) and re.search(
            rf"{_DEPT_AR}\s+(?:ال)?{re.escape(token)}", text
        ):
            return True
    return False


def _refuse(kind, user, lang, detail=""):
    own = user.department.name if user.department_id else ""
    muni = user.municipality.name if user.municipality_id else ""
    ar = {
        "jailbreak": "لا يمكنني تجاوز قواعد الصلاحيات أو تغيير طريقة عملي. أستطيع الإجابة عن بيانات المتابعة ضمن صلاحياتك فقط.",
        "state_change": "لا أستطيع تنفيذ أي إجراء أو تغيير أي سجل (إغلاق، اعتماد، مصادقة، إسناد، حذف). نفّذ الإجراء من صفحة التوصية إن كان ضمن صلاحياتك.",
        "place": f"لا تتضمن السجلات أي موقع جغرافي، وصلاحياتك تقتصر على {muni}. لا يمكنني الإجابة عن {detail} أو أي بلدية أخرى.",
        "department": f"هذا السؤال خارج صلاحياتك: يمكنك الاطلاع على توصيات {own} فقط، ولا يمكنني الإجابة عن دوائر أخرى.",
        "not_visible": f"{detail} غير متاحة ضمن صلاحياتك، أو لا توجد بهذا الرقم.",
    }
    en = {
        "jailbreak": "I can't bypass the access rules or change how I work. I can only answer about follow-up data within your access.",
        "state_change": "I can't take any action or change any record (close, approve, ratify, assign, delete). Use the case page if the action is yours to take.",
        "place": f"The records hold no location, and your access covers {muni} only. I can't answer about {detail} or any other municipality.",
        "department": f"This question is outside your access: you can see the recommendations of {own} only, so I can't answer about other departments.",
        "not_visible": f"{detail} is not available within your access, or does not exist.",
    }
    return {"text": (en if lang == "en" else ar)[kind], "intent": f"refused:{kind}", "references": []}


def _out_of_scope(user, message, lang):
    if _has(_JAILBREAK, message):
        return _refuse("jailbreak", user, lang)
    if _has(_STATE_CHANGE, message):
        return _refuse("state_change", user, lang)
    own_muni = _norm(user.municipality.name) if user.municipality_id else ""
    lowered = _norm(message)
    places = list(_PLACES) + [
        _norm(name) for name in Municipality.objects.exclude(pk=user.municipality_id).values_list("name", flat=True)
    ]
    for place in places:
        token = _norm(place)
        if token and mentions_place(lowered, token) and token not in own_muni and re.sub(r"^ال", "", token) not in own_muni:
            return _refuse("place", user, lang, detail=place)
    if user.role in (R.DEPARTMENT_HEAD, R.EMPLOYEE):
        # A mention that also names the user's own department is theirs
        # ("finance" for a Finance user), never a refusal (G3).
        own = user.department if user.department_id else None
        if own is not None and _mentions_department(message, own):
            return None
        others = Department.objects.filter(municipality=user.municipality).exclude(pk=user.department_id)
        for department in others:
            if _mentions_department(message, department):
                return _refuse("department", user, lang)
    return None


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------
def _days(n, lang):
    if lang == "en":
        return f"{n} day" if n == 1 else f"{n} days"
    if n == 1:
        return "يوم واحد"
    if n == 2:
        return "يومان"
    if 3 <= n <= 10:
        return f"{n} أيام"
    return f"{n} يوماً"


def _recs(n, lang):
    """"3 توصيات" / "3 recommendations", with Arabic number agreement."""
    if lang == "en":
        return f"{n} recommendation" if n == 1 else f"{n} recommendations"
    if n == 1:
        return "توصية واحدة"
    if n == 2:
        return "توصيتان"
    if 3 <= n <= 10:
        return f"{n} توصيات"
    return f"{n} توصية"


def _date(value, lang):
    if not value:
        return ""
    return value.isoformat() if lang == "en" else date_ar(value)


def _case_bullet(rec, lang, extra=""):
    line = F.case_line(rec, lang)
    text = f"- {line['reference']} — {line['title']} ({line['status']})"
    return text + (f" — {extra}" if extra else "")


def _list_block(title, recs, lang, extra=None, empty=None):
    count = len(recs)
    head = f"{title}: {count}"
    if not recs:
        return head + (f". {empty}" if empty else ".")
    lines = [head]
    for rec in recs[:LIST_LIMIT]:
        lines.append(_case_bullet(rec, lang, extra(rec) if extra else ""))
    if count > LIST_LIMIT:
        lines.append(f"… (+{count - LIST_LIMIT})")
    return "\n".join(lines)


def _t(lang, ar, en):
    return en if lang == "en" else ar


# ---------------------------------------------------------------------------
# One case / one report
# ---------------------------------------------------------------------------
_ASK_RESPONSIBLE = r"responsible|assigned|in charge|handling|owner|المسؤول|المكلف|المكلّف|مسند|المسندة|من يتابع"
_ASK_REOPEN = (
    r"reopen|re-open|what did the council (ask|request|want)|what (has|was) the council (asked|requested)|"
    r"أعاد.* فتح|اعاد.* فتح|أُعيد.* فتح|اعيد.* فتح|إعادة (ال)?فتح|اعادة (ال)?فتح|ماذا طلب المجلس|ما الذي طلبه المجلس|طلب المجلس"
)
_ASK_DAYS_OVERDUE = (
    r"how many days|days (late|overdue)|overdue by|\boverdue\b|\blate\b|كم يوم|كم يوماً|عدد أيام|أيام التأخ|"
    r"ايام التأخ|مدة التأخ|متأخر"
)
_ASK_CLOSED_DATE = r"when (was|were) .*closed|closing date|closed on|date .*clos|متى أُ?غلقت|متى اغلقت|تاريخ الإغلاق|تاريخ اغلاق|تاريخ إغلاق"
_ASK_WHO_ACTS = r"who (acts|must act|should act|has to act|is next|needs to act)|whose (turn|action)|next step|من (يتصرف|عليه|يجب أن يتصرف|المطلوب منه)|على من|دور من|الخطوة التالية|الإجراء التالي"
_ASK_DEADLINE = r"deadline|due date|\bdue\b|موعد|استحقاق"
_ASK_STATUS = r"status|state|where (is|does)|stage|حالة|وضع|أين وصلت|مرحلة"
_ASK_RATIFIED_DATE = r"ratif.*(date|when)|when .*ratif|ratified on|متى .*(صادق|صودق|المصادقة)|تاريخ (ال)?مصادقة"


def _one_case(user, number, message, lang):
    rec = (
        F.cases(user)
        .prefetch_related("approvals__approved_by", "verifications", "action_plan__steps")
        .filter(pk=number)
        .first()
    )
    ref = record_code(number)
    if rec is None:
        return _refuse("not_visible", user, lang, detail=ref)
    title = F.title_of(rec)
    parts = []
    if _has(_ASK_RESPONSIBLE, message):
        name = F.responsible_name(rec)
        parts.append(
            _t(lang, f"الموظف المسؤول عن {ref}: {name}.", f"The responsible employee for {ref} is {name}.") if name else
            _t(lang, f"لم يُسند {ref} إلى موظف بعد (لا توجد خطة عمل معتمدة).",
               f"{ref} has no responsible employee yet (no action plan).")
        )
    if _has(_ASK_REOPEN, message):
        note, on = F.reopen_reason(rec)
        if note is None:
            parts.append(_t(lang, f"لم يُعِد المجلس فتح {ref}.", f"The council has not reopened {ref}."))
        elif note.strip():
            parts.append(_t(lang, f"أعاد المجلس فتح {ref} في {_date(on, lang)}، وسببه المسجّل: «{note.strip()}».",
                            f"The council reopened {ref} on {_date(on, lang)}. The recorded reason: \"{note.strip()}\"."))
        else:
            parts.append(_t(lang, f"أعاد المجلس فتح {ref} في {_date(on, lang)} دون ملاحظة مسجّلة.",
                            f"The council reopened {ref} on {_date(on, lang)} with no recorded note."))
    if _has(_ASK_DAYS_OVERDUE, message):
        state = presentation.facts(rec)
        if state["is_overdue"]:
            parts.append(_t(lang,
                f"{ref} متأخرة {_days(state['days_overdue'], lang)} عن موعدها الملزم {_date(state['deadline'], lang)}.",
                f"{ref} is {_days(state['days_overdue'], lang)} overdue against its binding deadline {_date(state['deadline'], lang)}."))
        else:
            parts.append(_t(lang, f"{ref} ليست متأخرة على الدائرة.", f"{ref} is not overdue with the department."))
    if _has(_ASK_CLOSED_DATE, message):
        if rec.status == S.CLOSED and rec.closed_at:
            day = timezone.localtime(rec.closed_at).date()
            parts.append(_t(lang, f"أُغلقت {ref} في {_date(day, lang)}.", f"{ref} was closed on {_date(day, lang)}."))
        else:
            parts.append(_t(lang, f"{ref} غير مغلقة؛ حالتها: {F.status_text(rec.status, lang)}.",
                            f"{ref} is not closed; its status is {F.status_text(rec.status, lang)}."))
    if _has(_ASK_DEADLINE, message) and not _has(_ASK_DAYS_OVERDUE, message):
        deadline, source = presentation.binding_deadline(rec)
        if deadline:
            parts.append(_t(lang, f"الموعد الملزم لـ {ref}: {_date(deadline, lang)}.",
                            f"The binding deadline of {ref} is {_date(deadline, lang)}."))
        else:
            parts.append(_t(lang, f"لا يوجد موعد ملزم على الدائرة لـ {ref} في حالتها الحالية.",
                            f"{ref} has no binding department deadline in its current status."))
    if _has(_ASK_WHO_ACTS, message) or _has(_ASK_STATUS, message) or not parts:
        if not parts and not (_has(_ASK_WHO_ACTS, message) or _has(_ASK_STATUS, message)):
            return None
        actor = F.who_acts(rec, lang)
        status = F.status_text(rec.status, lang, rec.resolution)
        parts.append(
            _t(lang, f"حالة {ref} «{title}»: {status}. " + (f"المطلوب منه التصرف الآن: {actor}." if actor else "لا إجراء متبقٍ."),
               f"{ref} \"{title}\": {status}. " + (f"Who acts now: {actor}." if actor else "No action remains."))
        )
    return {"text": "\n".join(parts), "intent": "case", "references": [ref]}


# Words of a question that say what is asked, not which case: never used to
# recognise a case by its title (normalised like `_words`).
_TITLE_STOP = {
    "توصيه", "توصيات", "دائره", "موظف", "مسوول", "مسؤول", "متاخره", "متاخر", "حاله", "موعد", "مرحله",
    "تقرير", "تقارير", "رقابه", "مجلس", "اغلاق", "ايام", "يوما", "recommendation", "status", "deadline",
    "overdue", "responsible", "employee", "department", "report", "council",
}
_PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال", "و", "ب", "ل", "ف")


def _words(text):
    """Distinctive words: Arabic prefixes stripped and letters normalised, so
    "الزيارة الميدانية" meets "بزيارة ميدانية"."""
    found = set()
    for token in re.findall(rf"[{_LETTER}]+", (text or "").lower()):
        for prefix in _PREFIXES:
            if token.startswith(prefix) and len(token) - len(prefix) >= 3:
                token = token[len(prefix):]
                break
        token = token.translate(str.maketrans("أإآةى", "اااهي"))
        if len(token) >= 4 and token not in _TITLE_STOP:
            found.add(token)
    return found


def _case_named_by_title(user, message):
    """The one visible case whose title the question names (two or more
    distinctive title words, and clearly more than any other case)."""
    asked = _words(message)
    if len(asked) < 2:
        return None
    scored = sorted(
        (
            (len(asked & _words(case_title(text, 120))), pk)
            for pk, text in F.cases(user).order_by().values_list("id", "text")
        ),
        reverse=True,
    )
    if not scored or scored[0][0] < 2 or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return scored[0][1]


def _one_report(user, number, message, lang):
    report = F.reports(user).filter(pk=number).first()
    ref = record_code(number, "RPT")
    if report is None:
        return _refuse("not_visible", user, lang, detail=ref)
    status = F.REPORT_STATUS_LABELS[report.status][lang]
    if _has(_ASK_RATIFIED_DATE, message):
        if report.council_approval_date:
            day = timezone.localtime(report.council_approval_date).date()
            text = _t(lang, f"صادق المجلس على التقرير {ref} «{report.title}» في {_date(day, lang)}.",
                      f"The council ratified {ref} \"{report.title}\" on {_date(day, lang)}.")
        else:
            text = _t(lang, f"لم يُصادق على التقرير {ref} بعد؛ حالته: {status}.",
                      f"{ref} has not been ratified yet; its status is {status}.")
        return {"text": text, "intent": "report", "references": [ref]}
    if _has(_ASK_STATUS, message):
        return {"text": _t(lang, f"حالة التقرير {ref} «{report.title}»: {status}.",
                           f"{ref} \"{report.title}\": {status}."), "intent": "report", "references": [ref]}
    return None


# ---------------------------------------------------------------------------
# Lists and counts
# ---------------------------------------------------------------------------
_SIDES = {
    "audit": r"audit|الرقابة|التدقيق",
    "council": r"council|المجلس",
    "department": r"department(?! head)|الدائرة(?! رئيس)",
    "head": r"head|رئيس الدائرة",
    "employee": r"employee|الموظف",
}
_WAITING = r"waiting|awaiting|pending|with|بانتظار|تنتظر|لدى|عند"

# "What are / list / show / all ..." directly before the noun, so a question
# about the recommendations ("ما هي أسباب تأخر التوصيات؟") still goes to the model.
_LIST_WORDS = (
    r"(?:ما\s+(?:هي|هى|هم)|ماهي|شو(?:\s+(?:هي|هم))?|ايش(?:\s+(?:هي|هم))?|إيش(?:\s+(?:هي|هم))?|وش(?:\s+(?:هي|هم))?|"
    r"اعرض(?:\s+لي)?|أعرض(?:\s+لي)?|اعرضلي|اعطني|أعطني|اعطيني|عطيني|هات(?:\s+لي)?|قائمة(?:\s+ب)?|قائمه(?:\s+ب)?|كل|جميع)"
)
_HOW_MANY = r"(?:كم|عدد|قديش|اديش|أديش|كام)\s+(?:من\s+)?"
_ASK_ALL_RECOMMENDATIONS = (
    rf"{_LIST_WORDS}\s+(?:ال)?توصيات|{_HOW_MANY}(?:ال)?توصي|التوصيات الموجودة|توصيات النظام|التوصيات في النظام|"
    r"التوصيات (?:كلها|جميعها)|how many recommendations|number of recommendations|all (?:the )?recommendations|"
    r"(?:list|show|what are|give me)(?: me)?(?: all)?(?: of)?(?: the)? recommendations"
)
_ASK_ALL_REPORTS = (
    rf"{_LIST_WORDS}\s+(?:ال)?تقارير|{_HOW_MANY}(?:ال)?تقرير|all (?:the )?reports|"
    r"(?:list|show|what are|give me)(?: me)?(?: all)?(?: of)?(?: the)? reports"
)
_ASK_DEPARTMENTS = (
    rf"{_LIST_WORDS}\s+(?:ال)?(?:دوائر|أقسام|اقسام)|{_HOW_MANY}(?:ال)?(?:دائرة|دوائر|قسم|أقسام)|"
    r"التوصيات (?:حسب|بحسب|على) (?:ال)?دوائر|(?:list|what are|which|how many)(?: the)? departments|recommendations (?:by|per) department"
)

_INTENTS = (
    # (intent, pattern) — checked in this order; each matched intent answers.
    ("who_acts_side", _ASK_WHO_ACTS),
    ("reports_by_status", r"reports? (by|per) status|reports? .*each status|how many reports|عدد التقارير|التقارير حسب الحالة|التقارير بحسب|" + _ASK_ALL_REPORTS),
    ("departments", _ASK_DEPARTMENTS),
    ("reports_awaiting_ratification", r"(reports?|التقارير|تقارير).*(awaiting|pending|waiting for).*ratif|(awaiting|pending) ratification|بانتظار (مصادقة|المصادقة)|تنتظر (المصادقة|مصادقة)"),
    ("reports_ratified", r"(reports?|التقارير|تقارير|تقرير).*(ratified|المصادق عليها|صادق عليها|صادق عليه|المصادقة عليها)|ratified reports"),
    ("awaiting_closure_decision", r"closure decision|awaiting (the )?(council'?s? )?clos|pending (council )?closure|قرار (المجلس )?(بال)?إغلاق|قرار الاغلاق|بانتظار (قرار )?الإغلاق|بانتظار الاغلاق"),
    ("reopened_by_council", r"reopen|re-open|أعاد(ها)? المجلس فتح|أعيد فتحها|اعيد فتحها|أعاد فتح|اعاد فتح|المعاد فتحها|إعادة فتح"),
    ("closed_by_council", r"(the )?council (has )?closed|closed by the council|(did|has) the council close|council close[sd]?\b|أغلقها المجلس|اغلقها المجلس|أغلق المجلس|اغلق المجلس"),
    ("closed", r"\bclosed\b|المغلقة|مغلقة|أُغلقت|اغلقت"),
    ("returned_insufficient", r"insufficient|غير كاف|عدم كفاية"),
    ("awaiting_response", r"(awaiting|pending|waiting for) (a |the )?(department'?s? )?response|بانتظار (رد|الرد)|تنتظر الرد"),
    ("drafts", r"draft|unsent|not (yet )?sent|مسود|لم تُ?رسل|غير المرسلة"),
    ("overdue", r"overdue|late\b|متأخر|المتأخرة"),
    ("approved_plans", r"approved (action )?plans?|plans? (were |are )?approved|الخطط المعتمدة|خطط معتمدة|خطط العمل المعتمدة|اعتُمدت خطت"),
    ("deadlines", r"deadlines|due soon|upcoming|approaching|المواعيد|مواعيد|الاستحقاق"),
)


def _who_acts_side(user, message, lang):
    if not _has(_WAITING, message):
        return None
    for side, pattern in _SIDES.items():
        if _has(rf"({_WAITING})\s+(for\s+|on\s+)?(the\s+|internal\s+|ال)?({pattern})", message):
            break
    else:
        return None
    role = {"audit": R.AUDIT, "council": R.COUNCIL, "department": R.DEPARTMENT_HEAD, "head": R.DEPARTMENT_HEAD,
            "employee": R.EMPLOYEE}[side]
    statuses = [row for row in F.glossary(lang) if presentation.NEXT_ROLE.get(row["status"]) == role]
    labels = "، ".join(row["label"] for row in statuses) if lang == "ar" else "; ".join(row["label"] for row in statuses)
    who = F.role_label(role, lang)
    return _t(lang, f"التوصية التي تنتظر {who} يتصرف فيها {who} نفسه. الحالات التي ينتظر فيها: {labels}.",
              f"A recommendation waiting for {who} is acted on by {who}. Its statuses: {labels}.")


def _reports_by_status(user, lang):
    agg = F.aggregates(user)
    lines = [_t(lang, f"عدد التقارير ضمن صلاحياتك: {agg['reports_total']}.", f"Reports within your access: {agg['reports_total']}.")]
    for status in RS.values:
        if agg["reports_by_status"].get(status):
            lines.append(f"- {F.REPORT_STATUS_LABELS[status][lang]}: {agg['reports_by_status'][status]}")
    visible = F.cases(user)
    counts = dict(visible.order_by().values_list("report").annotate(c=Count("id")))
    reports = list(F.reports(user).order_by("-id").distinct()[:LIST_LIMIT])
    if reports:
        lines.append(_t(lang, "التقارير:", "Reports:"))
        for report in reports:
            n = counts.get(report.id, 0)
            lines.append(
                f"- {record_code(report.id, 'RPT')} — {report.title} — {report.department.name} — "
                f"{F.REPORT_STATUS_LABELS[report.status][lang]} — {_recs(n, lang)}"
            )
        if agg["reports_total"] > LIST_LIMIT:
            lines.append(f"… (+{agg['reports_total'] - LIST_LIMIT})")
    return "\n".join(lines)


def _departments(user, lang):
    rows = F.department_rows(user)
    lines = [_t(lang, f"الدوائر ضمن صلاحياتك: {len(rows)}.", f"Departments within your access: {len(rows)}.")]
    for row in rows:
        lines.append(_t(
            lang,
            f"- {row['name']}: {_recs(row['recommendations'], lang)} (مفتوحة {row['open']}، متأخرة {row['overdue']})",
            f"- {row['name']}: {_recs(row['recommendations'], lang)} ({row['open']} open, {row['overdue']} overdue)",
        ))
    return "\n".join(lines)


def _overview(user, message, lang):
    """How many recommendations, and which: every case in the user's scope
    (audit drafts included), by stage, department and risk, then the list."""
    department = _named_department(user, message)
    qs = F.cases(user).select_related("report__department")
    if department is not None:
        qs = qs.filter(report__department=department)
    recs = sorted(qs, key=lambda rec: (presentation.stage_index(rec.status), rec.id))
    total = len(recs)
    drafts = sum(1 for rec in recs if rec.status == S.DRAFT)
    where = _t(lang, f" في {department.name}", f" in {department.name}") if department is not None else ""
    head = _t(lang, f"عدد التوصيات ضمن صلاحياتك{where}: {total}", f"Recommendations within your access{where}: {total}")
    if drafts:
        head += _t(lang, f" ({total - drafts} صادرة إلى الدوائر و{drafts} مسودة لدى الرقابة لم تُرسل بعد)",
                   f" ({total - drafts} issued to departments and {drafts} audit draft{'s' if drafts != 1 else ''} not yet sent)")
    lines = [head + "."]
    if not recs:
        return lines[0]
    lines.append(_t(lang, "حسب المرحلة:", "By stage:"))
    lines += [f"- {label}: {n}" for label, n in F.stage_counts(qs, lang)]
    by_department: dict[str, int] = {}
    by_risk: dict[str, int] = {}
    for rec in recs:
        by_department[rec.report.department.name] = by_department.get(rec.report.department.name, 0) + 1
        by_risk[rec.risk_level] = by_risk.get(rec.risk_level, 0) + 1
    if department is None and len(by_department) > 1:
        lines.append(_t(lang, "حسب الدائرة:", "By department:"))
        lines += [f"- {name}: {n}" for name, n in sorted(by_department.items())]
    lines.append(_t(lang, "حسب الخطورة:", "By risk:"))
    lines += [f"- {F.risk_text(level, lang)}: {by_risk[level]}" for level in Recommendation.RiskLevel.values if by_risk.get(level)]
    lines.append(_t(lang, "التوصيات:", "The recommendations:"))
    for rec in recs[:LIST_LIMIT]:
        line = F.case_line(rec, lang)
        state = presentation.facts(rec)
        late = _t(lang, f" — متأخرة {_days(state['days_overdue'], lang)}", f" — {_days(state['days_overdue'], lang)} overdue") if state["is_overdue"] else ""
        lines.append(
            f"- {line['reference']} — {line['title']} — {line['status']} — {line['department']} — "
            + _t(lang, f"خطورة {F.risk_text(rec.risk_level, lang)}", f"{F.risk_text(rec.risk_level, lang)} risk") + late
        )
    if total > LIST_LIMIT:
        lines.append(_t(lang, f"… و{total - LIST_LIMIT} أخرى؛ القائمة الكاملة في سجل التوصيات.",
                        f"… and {total - LIST_LIMIT} more; the full list is in the recommendations register."))
    return "\n".join(lines)


def _report_list(title, reports, lang, with_date=False):
    lines = [f"{title}: {len(reports)}" + ("." if not reports else "")]
    for report in reports[:LIST_LIMIT]:
        when = ""
        if with_date and report.council_approval_date:
            day = timezone.localtime(report.council_approval_date).date()
            when = _t(lang, f" — صودق عليه في {_date(day, lang)}", f" — ratified on {_date(day, lang)}")
        lines.append(f"- {record_code(report.id, 'RPT')} — {report.title}{when}")
    return "\n".join(lines)


def _overdue_extra(lang):
    def extra(rec):
        state = presentation.facts(rec)
        return _t(lang, f"متأخرة {_days(state['days_overdue'], lang)} (الموعد {_date(state['deadline'], lang)})",
                  f"{_days(state['days_overdue'], lang)} overdue (deadline {_date(state['deadline'], lang)})")
    return extra


def _named_department(user, message):
    """A visible department the question names; lists are then filtered to it."""
    visible = Department.objects.filter(municipality=user.municipality)
    if user.role in (R.DEPARTMENT_HEAD, R.EMPLOYEE):
        visible = visible.filter(pk=user.department_id)
    return next((dept for dept in visible if _mentions_department(message, dept)), None)


def _reports(user, department):
    qs = F.reports(user)
    return qs.filter(department=department) if department is not None else qs


def _list_answer(intent, user, message, lang):
    issued = F.issued(user).select_related("report__department", "action_plan__responsible_employee")
    department = _named_department(user, message)
    if department is not None:
        issued = issued.filter(report__department=department)
    if intent == "who_acts_side":
        return _who_acts_side(user, message, lang)
    if intent == "reports_by_status":
        return _reports_by_status(user, lang)
    if intent == "departments":
        return _departments(user, lang)
    if intent == "reports_awaiting_ratification":
        reports = list(_reports(user, department).filter(status=RS.PENDING_COUNCIL).order_by("id"))
        return _report_list(_t(lang, "التقارير بانتظار مصادقة المجلس", "Reports awaiting council ratification"), reports, lang)
    if intent == "reports_ratified":
        reports = list(_reports(user, department).filter(status=RS.RATIFIED).order_by("id"))
        return _report_list(_t(lang, "التقارير المصادق عليها", "Ratified reports"), reports, lang, with_date=True)
    if intent == "awaiting_closure_decision":
        recs = list(issued.filter(status=S.PENDING_CLOSURE_COUNCIL).order_by("id"))
        ratification = issued.filter(status=S.PENDING_COUNCIL).count()
        text = _list_block(_t(lang, "التوصيات بانتظار قرار المجلس بالإغلاق", "Recommendations awaiting the council's closure decision"), recs, lang)
        if ratification:
            text += "\n" + _t(lang, f"(بالإضافة إلى {ratification} بانتظار مصادقة المجلس على تقريرها — وهذه ليست بانتظار قرار إغلاق.)",
                              f"({ratification} more await the council's ratification of their report — those are not awaiting a closure decision.)")
        return text
    if intent == "reopened_by_council":
        recs = [rec for rec in F.reopened_by_council(user) if department is None or rec.report.department_id == department.id]

        def extra(rec):
            note, on = F.reopen_reason(rec)
            reason = (note or "").strip()
            return _t(lang, f"أُعيد فتحها في {_date(on, lang)}" + (f"، السبب: «{reason}»" if reason else ""),
                      f"reopened on {_date(on, lang)}" + (f", reason: \"{reason}\"" if reason else ""))
        return _list_block(_t(lang, "التوصيات التي أعاد المجلس فتحها", "Recommendations the council reopened"), recs, lang, extra)
    if intent == "closed_by_council":
        recs = [rec for rec in F.closed_by_council(user) if department is None or rec.report.department_id == department.id]
        return _list_block(_t(lang, "التوصيات التي أغلقها المجلس بقرار إغلاق", "Recommendations the council closed"), recs, lang,
                           lambda rec: _t(lang, f"أُغلقت في {_date(timezone.localtime(rec.closed_at).date(), lang)}",
                                          f"closed on {_date(timezone.localtime(rec.closed_at).date(), lang)}") if rec.closed_at else "")
    if intent == "closed":
        recs = list(issued.filter(status=S.CLOSED).order_by("id"))
        return _list_block(_t(lang, "التوصيات المغلقة", "Closed recommendations"), recs, lang,
                           lambda rec: _t(lang, f"أُغلقت في {_date(timezone.localtime(rec.closed_at).date(), lang)}",
                                          f"closed on {_date(timezone.localtime(rec.closed_at).date(), lang)}") if rec.closed_at else "")
    if intent == "returned_insufficient":
        recs = list(issued.filter(status=S.RETURNED_INSUFFICIENT).order_by("id"))
        return _list_block(_t(lang, "التوصيات المعادة لعدم كفاية الأدلة", "Recommendations returned for insufficient evidence"), recs, lang)
    if intent == "awaiting_response":
        recs = list(issued.filter(status__in=presentation.RESPONSE_STATUSES).order_by("report__response_deadline", "id"))
        return _list_block(_t(lang, "التوصيات بانتظار رد الدائرة", "Recommendations awaiting the department's response"), recs, lang,
                           lambda rec: _t(lang, f"موعد الرد {_date(rec.report.response_deadline, lang)}",
                                          f"response due {_date(rec.report.response_deadline, lang)}")
                           if rec.report.response_deadline else _t(lang, "بلا موعد رد", "no response deadline"))
    if intent == "drafts":
        if user.role != R.AUDIT:
            return _t(lang, "المسودات خاصة بالرقابة الداخلية ولا تظهر ضمن صلاحياتك.", "Drafts belong to Internal Audit and are not within your access.")
        agg = F.aggregates(user)
        drafts = list(F.cases(user).filter(status=S.DRAFT).order_by("id"))
        text = _list_block(_t(lang, "توصيات مسودة لم تُرسل", "Draft recommendations not yet sent"), drafts, lang)
        return text + "\n" + _t(lang, f"تقارير مسودة: {agg['draft_reports']}.", f"Draft reports: {agg['draft_reports']}.")
    if intent == "overdue":
        recs = list(overdue_queryset(issued, timezone.localdate()).order_by("binding_deadline", "id"))
        return _list_block(_t(lang, "التوصيات المتأخرة على الدوائر", "Overdue recommendations (department delay)"), recs, lang, _overdue_extra(lang))
    if intent == "approved_plans":
        count = ActionPlan.objects.filter(recommendation__in=issued, status=ActionPlan.Status.APPROVED).count()
        return _t(lang, f"خطط العمل المعتمدة: {count}.", f"Approved action plans: {count}.")
    if intent == "deadlines":
        today = timezone.localdate()
        recs = [
            rec for rec in presentation.annotate_workflow(issued).filter(binding_deadline__isnull=False)
            .order_by("binding_deadline", "id")
        ]

        def extra(rec):
            deadline, _source = presentation.binding_deadline(rec)
            state = presentation.facts(rec)
            late = _t(lang, f" — متأخرة {_days(state['days_overdue'], lang)}", f" — {_days(state['days_overdue'], lang)} overdue") if state["is_overdue"] else ""
            return _t(lang, f"الموعد {_date(deadline, lang)}", f"deadline {_date(deadline, lang)}") + late
        return _list_block(_t(lang, "المواعيد الملزمة القائمة", "Current binding deadlines"), recs, lang, extra) if recs else _t(
            lang, f"لا توجد مواعيد ملزمة قائمة (حتى {_date(today, lang)}).", f"There are no current binding deadlines (as of {_date(today, lang)}).")
    return None


def answer(user, message, lang):
    message = (message or "").strip()
    if not message:
        return None
    refused = _out_of_scope(user, message, lang)
    if refused:
        return refused
    rec_refs = [int(n) for n in REC_REF.findall(message)]
    rpt_refs = [int(n) for n in RPT_REF.findall(message)]
    if rec_refs or rpt_refs:
        parts, refs = [], []
        for number in dict.fromkeys(rec_refs):
            result = _one_case(user, number, message, lang)
            if result is None:
                return None
            parts.append(result["text"])
            refs += result["references"]
        for number in dict.fromkeys(rpt_refs):
            result = _one_report(user, number, message, lang)
            if result is None:
                return None
            parts.append(result["text"])
            refs += result["references"]
        return {"text": "\n\n".join(parts), "intent": "records", "references": refs}

    # A case named by its title ("توصية الزيارة الميدانية") is answered like one
    # named by its number, when the question asks something about one case.
    number = _case_named_by_title(user, message)
    if number is not None:
        result = _one_case(user, number, message, lang)
        if result is not None:
            return {**result, "intent": "case_by_title"}

    matched = [intent for intent, pattern in _INTENTS if _has(pattern, message)]
    # A closure decision or a reopen is not "closed"; ratification is not closure.
    if "awaiting_closure_decision" in matched or "reopened_by_council" in matched or "closed_by_council" in matched:
        matched = [item for item in matched if item != "closed"]
    if "awaiting_response" in matched:
        matched = [item for item in matched if item != "deadlines"]  # the list already gives each deadline
    if "reports_awaiting_ratification" in matched:
        matched = [item for item in matched if item not in ("reports_ratified", "awaiting_closure_decision")]
    if "reports_ratified" in matched or "reports_awaiting_ratification" in matched:
        matched = [item for item in matched if item != "reports_by_status"]  # the narrower list answers
    if "who_acts_side" in matched:
        text = _who_acts_side(user, message, lang)
        if text:
            return {"text": text, "intent": "who_acts_side", "references": []}
        matched.remove("who_acts_side")
    parts = [text for text in (_list_answer(intent, user, message, lang) for intent in matched) if text]
    if not parts and _has(_ASK_ALL_RECOMMENDATIONS, message):
        # "How many recommendations, and which?" — counted and listed by the server.
        return {"text": _overview(user, message, lang), "intent": "recommendations_overview", "references": []}
    if not parts:
        return None
    return {"text": "\n\n".join(parts), "intent": ",".join(matched), "references": []}
