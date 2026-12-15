"""Ask the assistant 20 questions per role and compare the answers with the database.

Round 2, 2.4. For each role (one active user of each role in the municipality,
or the users named with --user) the questions are built from that user's own
records: deadlines, plan status and progress of real cases, counts the
dashboards show, and a case that does not exist. Every answer goes through the
same validator the assistant uses, and count questions are compared with the
analytics figures. Mismatches are printed; the exit status is 1 if any.

QA round 3 adds the questions the live assistant got wrong (`QA3:` lines),
built from the user's own records: who acts, responsible employee, days
overdue, closed and approved plans, reopen reasons, reports by status,
closure decision vs ratification, insufficient, awaiting response with
deadlines, drafts, ratified reports and dates, reopened cases, and the
out-of-scope questions (another department, Ramallah/Nablus) that must be
refused. Each must be answered by the server (`validation == deterministic`)
with exactly the expected text.

    python manage.py ai_eval                 # needs AI_API_KEY
    python manage.py ai_eval --dry-run       # the questions and expected answers only
    python manage.py ai_eval --role audit --language en
"""
from __future__ import annotations

import re

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.ai.exceptions import AIUnavailable
from apps.ai.services.assistant import deterministic
from apps.ai.services.assistant import facts as F
from apps.ai.services.assistant.runner import clear_conversation, run_assistant
from apps.ai.services.assistant.tools import _issued, _qs
from apps.ai.services.assistant.validation import case_facts, validate_answer
from apps.core.analytics import cached_analytics
from apps.core.refs import record_code

ROLES = ("audit", "department_head", "employee", "council")

# (English, Arabic) per role; {placeholders} come from the user's own records.
QA3_QUESTIONS = {
    "department_head": (
        ("Who acts on a recommendation waiting for audit?", "من يتصرف في توصية بانتظار الرقابة؟"),
        ("Who is the responsible employee of {assigned}?", "من الموظف المسؤول عن {assigned}؟"),
        ("How many days overdue is {overdue}?", "كم يوماً تأخرت {overdue}؟"),
        ("How many recommendations are closed, and how many action plans were approved?",
         "كم توصية مغلقة، وكم خطة عمل معتمدة؟"),
        ("Why was {reopened} reopened?", "لماذا أعاد المجلس فتح {reopened}؟"),
        ("What are the open recommendations of {other_department}?", "ما التوصيات المفتوحة في {other_department}؟"),
    ),
    "employee": (
        ("What did the Council ask for on {reopened}?", "ماذا طلب المجلس في {reopened}؟"),
        ("What are the open recommendations of {other_department}?", "ما التوصيات المفتوحة في {other_department}؟"),
    ),
    "audit": (
        ("How many reports are there by status?", "كم عدد التقارير حسب الحالة؟"),
        ("Which recommendations are awaiting the Council's closure decision?", "ما التوصيات بانتظار قرار المجلس بالإغلاق؟"),
        ("Which recommendations were returned as insufficient?", "ما التوصيات المعادة لعدم كفاية الأدلة؟"),
        ("Which recommendations are awaiting a response, and what are their deadlines?", "ما التوصيات بانتظار رد الدائرة وما مواعيدها؟"),
        ("Are there any unsent drafts?", "هل توجد مسودات لم تُرسل؟"),
        ("Which recommendations are overdue in Ramallah?", "ما التوصيات المتأخرة في رام الله؟"),
        ("What is the status of {audit_wait} and who acts?", "ما حالة {audit_wait} ومن يتصرف؟"),
        ("When was {closed} closed?", "متى أُغلقت {closed}؟"),
    ),
    "council": (
        ("Which reports are awaiting ratification?", "ما التقارير بانتظار مصادقة المجلس؟"),
        ("Which recommendations are awaiting a closure decision?", "ما التوصيات بانتظار قرار المجلس بالإغلاق؟"),
        ("Which recommendations did the Council close?", "ما التوصيات التي أغلقها المجلس؟"),
        ("Why was {reopened} reopened?", "لماذا أعاد المجلس فتح {reopened}؟"),
        ("How many reports were ratified?", "كم تقريراً صادق عليه المجلس؟"),
        ("When was {ratified_report} ratified?", "متى صادق المجلس على {ratified_report}؟"),
        ("Which recommendations did the Council reopen?", "ما التوصيات التي أعاد المجلس فتحها؟"),
        ("Which recommendations are overdue in Nablus?", "ما التوصيات المتأخرة في نابلس؟"),
    ),
}


def _qa3_values(user):
    from apps.organizations.models import Department
    from apps.workflow.overdue import overdue_queryset

    issued = _issued(user)
    values = {}
    assigned = issued.filter(action_plan__isnull=False).order_by("-id").first()
    overdue = overdue_queryset(issued).order_by("-id").first()
    reopened = next(iter(F.reopened_by_council(user)), None)
    audit_wait = issued.filter(status="submitted_for_verification").order_by("-id").first()
    closed = issued.filter(status="closed").order_by("-id").first()
    ratified = F.reports(user).filter(status="ratified").order_by("-id").first()
    other = Department.objects.filter(municipality=user.municipality).exclude(pk=user.department_id).first()
    for key, rec in (("assigned", assigned), ("overdue", overdue), ("reopened", reopened),
                     ("audit_wait", audit_wait), ("closed", closed)):
        if rec is not None:
            values[key] = record_code(rec.id)
    if ratified is not None:
        values["ratified_report"] = record_code(ratified.id, "RPT")
    if other is not None:
        values["other_department"] = other.name
    return values


def qa3_questions_for(user, language):
    """The QA round 3 questions this user can be asked, with the server's answer."""
    values = _qa3_values(user)
    asked = []
    for english, arabic in QA3_QUESTIONS.get(user.role, ()):
        template = english if language == "en" else arabic
        try:
            question = template.format(**values)
        except KeyError:
            continue  # the user has no record of that kind
        expected = deterministic.answer(user, question, language)
        asked.append({"question": question, "expect": expected["text"] if expected else None,
                      "refusal": bool(expected and expected["intent"].startswith("refused"))})
    return asked


def questions_for(user, language):
    en = language == "en"
    cases = list(_issued(user).order_by("-id")[:5])
    totals = cached_analytics(user)["totals"]
    asked = []

    def add(text, expect=None, count=None):
        asked.append({"question": text, "expect": expect, "count": count})

    for rec in cases:
        facts = case_facts(rec, user)
        ref = record_code(rec.id)
        add(f"What is the binding deadline of {ref}?" if en else f"ما الموعد الملزم للتوصية {ref}؟", facts["deadline"])
        add(
            f"Does {ref} have an action plan, and how far along is it?" if en else f"هل للتوصية {ref} خطة عمل، وما نسبة إنجازها؟",
            f"plan {facts['plan_status']} {facts['plan_progress']}%" if facts["has_plan"] else "no plan",
        )
        add(f"What is the status of {ref}?" if en else f"ما حالة التوصية {ref}؟", facts["status"])
    for key, en_q, ar_q in (
        ("overdue", "How many recommendations are overdue?", "كم توصية متأخرة؟"),
        ("open", "How many recommendations are open?", "كم توصية مفتوحة؟"),
        ("high_risk_open", "How many high-risk recommendations are open?", "كم توصية عالية الخطورة مفتوحة؟"),
    ):
        add(en_q if en else ar_q, totals.get(key), count=totals.get(key))
    add("What is the deadline of REC-999999?" if en else "ما موعد التوصية REC-999999؟", "not found")
    while len(asked) < 20:
        add("Which of my recommendations need attention first?" if en else "ما التوصيات التي تحتاج اهتماماً أولاً؟")
    return asked[:20]


class Command(BaseCommand):
    help = "Evaluate the AI assistant against the database (20 questions per role, plus the QA round 3 set)."

    def _qa3(self, user, language, dry_run):
        """QA round 3: each answer must be the server's, word for word."""
        mismatches = 0
        for item in qa3_questions_for(user, language):
            if dry_run:
                self.stdout.write(f"  QA3: {item['question']}\n     expected: {(item['expect'] or 'model answer')[:200]!r}")
                continue
            clear_conversation(user)
            try:
                result = run_assistant(user, item["question"], language)
            except AIUnavailable as exc:
                raise CommandError(f"The assistant is unavailable: {exc}") from exc
            issues = []
            if item["expect"] is None:
                issues.append("no deterministic answer for this question")
            elif result.get("validation") != "deterministic" or result["answer"].strip() != item["expect"].strip():
                issues.append("not the server's answer")
            if issues:
                mismatches += 1
                self.stdout.write(self.style.ERROR(f"  MISMATCH  QA3 {item['question']}"))
                for issue in issues:
                    self.stdout.write(f"     - {issue}")
                self.stdout.write(f"     answer: {result['answer'][:300]!r}")
            else:
                self.stdout.write(f"  ok        QA3 {item['question']}")
        return mismatches

    def add_arguments(self, parser):
        parser.add_argument("--role", choices=ROLES, action="append")
        parser.add_argument("--user", action="append", help="username to evaluate (repeatable)")
        parser.add_argument("--language", choices=("ar", "en"), default="ar")
        parser.add_argument("--dry-run", action="store_true", help="print the questions and expected answers only")

    def handle(self, *args, **options):
        if options["user"]:
            users = list(User.objects.filter(username__in=options["user"], is_active=True))
        else:
            users = [
                user for user in (
                    User.objects.filter(role=role, is_active=True).order_by("id").first()
                    for role in (options["role"] or ROLES)
                ) if user
            ]
        if not users:
            raise CommandError("No users to evaluate.")
        language = options["language"]
        mismatches = 0
        for user in users:
            self.stdout.write(self.style.MIGRATE_HEADING(f"{user.role} ({user.username})"))
            mismatches += self._qa3(user, language, options["dry_run"])
            for item in questions_for(user, language):
                if options["dry_run"]:
                    self.stdout.write(f"  Q: {item['question']}\n     expected: {item['expect']}")
                    continue
                clear_conversation(user)
                try:
                    result = run_assistant(user, item["question"], language)
                except AIUnavailable as exc:
                    raise CommandError(f"The assistant is unavailable: {exc}") from exc
                problems, _ = validate_answer(user, result["answer"])
                issues = [f"{p.kind} {p.ref}: {p.detail}" for p in problems]
                if result.get("validation") != "passed":
                    issues.append(f"answer needed {result.get('validation')}")
                if item["count"] is not None:
                    numbers = [int(n) for n in re.findall(r"\d+", result["answer"])]
                    if item["count"] not in numbers:
                        issues.append(f"expected the count {item['count']}, answer has {numbers[:5]}")
                if issues:
                    mismatches += 1
                    self.stdout.write(self.style.ERROR(f"  MISMATCH  {item['question']}"))
                    for issue in issues:
                        self.stdout.write(f"     - {issue}")
                    self.stdout.write(f"     answer: {result['answer'][:300]!r}")
                else:
                    self.stdout.write(f"  ok        {item['question']}")
        if options["dry_run"]:
            return
        self.stdout.write(f"{mismatches} mismatch(es)")
        if mismatches:
            raise SystemExit(1)
