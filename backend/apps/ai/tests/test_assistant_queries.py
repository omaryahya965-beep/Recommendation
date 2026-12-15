"""Review finding 6 (G4): the cost of one assistant message.

Round 3 recomputed the aggregates in `role_context`, again in the validator
(`_allowed_counts`, plus four counts per department), and walked every case
with a council decision in Python (`reopened_by_council`,
`closed_by_council`), each twice. The aggregates are now computed once per
message and passed down, and the council decisions are counted in the
database. The number of queries for one message has a ceiling and does not
grow with the number of cases.
"""
from unittest.mock import patch

from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.ai.services.assistant import facts as F
from apps.ai.services.assistant.runner import run_assistant
from apps.ai.tests.qa3_world import build
from apps.ai.tests.test_assistant import ScriptedChat, text_reply
from apps.audits.models import AuditReport, Recommendation
from apps.workflow.models import ApprovalRecord

# One model-answered message for Internal Audit, counts in the answer (so the
# validator checks them). Round 3: 71 for audit; after G4: 27-32.
QUERY_CEILING = 40


def add_council_decisions(world_users, muni, n):
    """`n` more cases, each with a council closure decision on record."""
    report = AuditReport.objects.filter(municipality=muni).order_by("id").first()
    for i in range(n):
        rec = Recommendation.objects.create(report=report, text=f"Extra {i}\nbody", risk_level="low",
                                            status=Recommendation.Status.CLOSED)
        ApprovalRecord.objects.create(recommendation=rec, approved_by=world_users["council"],
                                      approval_type=ApprovalRecord.ApprovalType.CLOSURE_COUNCIL, notes="ok")


@override_settings(AI_PROVIDER="openai", AI_API_KEY="sk-test", AI_MODEL="gpt-4o-mini")
class AssistantQueryBudgetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.muni, cls.users, cls.cases, cls.reports = build()

    def setUp(self):
        cache.clear()

    def queries_for_one_message(self, user):
        answer = "There are 2 closed recommendations, 1 overdue and 3 open."
        chat = ScriptedChat([text_reply(answer), text_reply(answer)])
        with patch("apps.ai.services.assistant.runner.get_chat_llm", return_value=chat):
            with CaptureQueriesContext(connection) as ctx:
                run_assistant(user, "Give me a short narrative of the portfolio.", "en")
        return len(ctx.captured_queries)

    def test_one_message_has_a_query_ceiling(self):
        for role in ("audit", "council", "head", "emp"):
            used = self.queries_for_one_message(self.users[role])
            self.assertLessEqual(used, QUERY_CEILING, f"{role}: {used} queries")

    def test_queries_do_not_grow_with_the_number_of_cases(self):
        before = self.queries_for_one_message(self.users["audit"])
        add_council_decisions(self.users, self.muni, 15)
        after = self.queries_for_one_message(self.users["audit"])
        self.assertLessEqual(after - before, 2, f"{before} -> {after}")

    def test_aggregates_run_once_per_message(self):
        chat = ScriptedChat([text_reply("There are 2 closed recommendations."), text_reply("ok")])
        with patch("apps.ai.services.assistant.runner.get_chat_llm", return_value=chat), patch.object(
            F, "aggregates", wraps=F.aggregates
        ) as spy:
            run_assistant(self.users["audit"], "Give me a short narrative of the portfolio.", "en")
        self.assertEqual(spy.call_count, 1)

    def test_council_counts_match_the_decision_outcomes(self):
        """The SQL counts equal the per-decision outcomes of `approval_outcome`
        (the Decisions panel), including a closed case reopened earlier."""
        from datetime import timedelta

        from apps.workflow.presentation import approval_outcome

        add_council_decisions(self.users, self.muni, 3)
        rec = Recommendation.objects.filter(status=Recommendation.Status.CLOSED).order_by("-id").first()
        earlier = ApprovalRecord.objects.create(
            recommendation=rec, approved_by=self.users["council"],
            approval_type=ApprovalRecord.ApprovalType.CLOSURE_COUNCIL, notes="first: reopened",
        )
        first = rec.approvals.order_by("created_at").first().created_at
        ApprovalRecord.objects.filter(pk=earlier.pk).update(created_at=first - timedelta(days=30))
        for role in ("audit", "council", "head", "emp"):
            user = self.users[role]
            expected = {"reopened": set(), "closed": set()}
            for case in F.issued(user).prefetch_related("approvals"):
                for record in case.approvals.all():
                    if record.approval_type == ApprovalRecord.ApprovalType.CLOSURE_COUNCIL:
                        expected[approval_outcome(record, case)].add(case.id)
            agg = F.aggregates(user)
            self.assertEqual(agg["reopened_by_council"], len(expected["reopened"]), role)
            self.assertEqual(agg["closed_by_council"], len(expected["closed"]), role)
            self.assertEqual({r.id for r in F.reopened_by_council(user)}, expected["reopened"], role)
        self.assertIn(rec.id, {r.id for r in F.reopened_by_council(self.users["audit"])})
        self.assertIn(rec.id, {r.id for r in F.closed_by_council(self.users["audit"])})
