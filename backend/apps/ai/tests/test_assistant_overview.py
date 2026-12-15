"""The assistant knows the whole system within the user's access.

Live, "how many recommendations are there and what are they?" went to the
model with counts only: it said 9 (issued) when 10 existed (one audit
draft), listed cases without titles ("غير متاحة"), and refused "what are the
recommendations?" as unverifiable. These questions are now answered by the
server from the user's scope, and the model's context lists every case.
"""
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.ai.services.assistant import facts as F
from apps.ai.services.assistant.runner import run_assistant
from apps.ai.tests.qa3_world import build
from apps.ai.tests.test_assistant import ScriptedChat, text_reply
from apps.core.refs import record_code

WRONG = "يوجد 3 توصيات فقط (غير متاحة)."


@override_settings(AI_PROVIDER="openai", AI_API_KEY="sk-test", AI_MODEL="gpt-4o-mini")
class AssistantOverviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.muni, cls.users, cls.cases, cls.reports = build()

    def setUp(self):
        cache.clear()

    def ask(self, user, question, language="ar", reply=WRONG):
        chat = ScriptedChat([text_reply(reply), text_reply(reply), text_reply(reply)])
        with patch("apps.ai.services.assistant.runner.get_chat_llm", return_value=chat):
            return run_assistant(self.users[user], question, language)

    def visible(self, user):
        return list(F.cases(self.users[user]).order_by("id"))

    def test_how_many_and_which_lists_every_case_with_its_title(self):
        for question in ("كم توصية وشو هم", "كم توصية في النظام؟", "شو هي التوصيات الموجودة؟", "اعطني قائمة بكل التوصيات"):
            result = self.ask("audit", question)
            self.assertEqual(result["validation"], "deterministic", question)
            answer = result["answer"]
            self.assertNotIn(WRONG, answer)
            recs = self.visible("audit")
            self.assertIn(f"عدد التوصيات ضمن صلاحياتك: {len(recs)}", answer)
            for rec in recs:
                self.assertIn(record_code(rec.id), answer)
                self.assertIn(F.title_of(rec), answer)

    def test_audit_total_explains_drafts(self):
        user = self.users["audit"]
        drafts = F.cases(user).filter(status="draft").count()
        answer = self.ask("audit", "How many recommendations are there?", "en")["answer"]
        if drafts:
            self.assertIn(f"{drafts} audit draft", answer)
        self.assertIn(f"Recommendations within your access: {F.cases(user).count()}", answer)

    def test_head_sees_only_their_department(self):
        answer = self.ask("head", "كم توصية وشو هم")["answer"]
        own = self.visible("head")
        self.assertIn(f"عدد التوصيات ضمن صلاحياتك: {len(own)}", answer)
        hidden = set(F.cases(self.users["audit"]).values_list("id", flat=True)) - {rec.id for rec in own}
        self.assertTrue(hidden)
        for pk in hidden:
            self.assertNotIn(record_code(pk), answer)

    def test_employee_and_council_lists_follow_their_scope(self):
        for user in ("emp", "council"):
            answer = self.ask(user, "شو هي التوصيات؟")["answer"]
            recs = self.visible(user)
            self.assertIn(f"عدد التوصيات ضمن صلاحياتك: {len(recs)}", answer)
            for rec in recs:
                self.assertIn(record_code(rec.id), answer)

    def test_reports_and_departments_are_listed(self):
        answer = self.ask("audit", "ما هي التقارير؟")["answer"]
        for report in F.reports(self.users["audit"]):
            self.assertIn(record_code(report.id, "RPT"), answer)
            self.assertIn(report.title, answer)
        answer = self.ask("audit", "كم دائرة عندنا؟")["answer"]
        for row in F.department_rows(self.users["audit"]):
            self.assertIn(row["name"], answer)

    def test_analytical_questions_still_go_to_the_model(self):
        reply = "يعود التأخر غالباً إلى نقص الأدلة."
        result = self.ask("audit", "ما هي أسباب تأخر التوصيات؟", reply=reply)
        self.assertNotEqual(result["validation"], "deterministic")
        self.assertIn(reply, result["answer"])

    def test_model_context_lists_every_visible_case(self):
        for user in ("audit", "head", "emp", "council"):
            ctx = F.role_context(self.users[user], "ar")
            refs = {row["reference"] for row in ctx["recommendations"]}
            self.assertEqual(refs, {record_code(rec.id) for rec in self.visible(user)}, user)
            self.assertEqual(ctx["counts"]["all_recommendations"], len(self.visible(user)))
            row = ctx["recommendations"][0]
            for key in ("title", "status", "stage", "department", "risk", "report", "who_acts", "binding_deadline"):
                self.assertIn(key, row)

    # -- a case named by its title --------------------------------------------
    def distinctive_words(self, rec, user="audit"):
        from apps.ai.services.assistant.deterministic import _words

        others = set().union(*(_words(F.title_of(o)) for o in self.visible(user) if o.id != rec.id))
        return sorted(_words(F.title_of(rec)) - others)

    def test_case_named_by_title_is_answered_like_its_number(self):
        rec = next(r for r in self.visible("audit") if len(self.distinctive_words(r)) >= 2)
        words = " ".join(self.distinctive_words(rec)[:2])
        result = self.ask("audit", f"ما حالة توصية {words}؟")
        self.assertEqual(result["validation"], "deterministic")
        self.assertIn(record_code(rec.id), result["answer"])
        self.assertIn(F.status_text(rec.status, "ar", rec.resolution), result["answer"])

    def test_title_outside_the_users_scope_is_not_matched(self):
        own = {rec.id for rec in self.visible("head")}
        rec = next(r for r in self.visible("audit") if r.id not in own and len(self.distinctive_words(r)) >= 2)
        words = " ".join(self.distinctive_words(rec)[:2])
        result = self.ask("head", f"ما حالة توصية {words}؟", reply="غير متاحة ضمن صلاحياتك.")
        self.assertNotIn(record_code(rec.id), result["answer"])
