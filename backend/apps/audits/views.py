import csv
import logging

from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.http import StreamingHttpResponse
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.exceptions import WorkflowError
from apps.core.models import log_action
from apps.core.dedupe import reject_duplicates
from apps.core.permissions import (
    IsAudit,
    IsCouncil,
    IsDepartmentHead,
    scope_recommendations,
    scope_reports,
)
from apps.workflow import services
from apps.workflow.models import ActionStep, Evidence
from apps.core.refs import record_code
from apps.workflow.presentation import annotate_workflow
from apps.workflow.serializers import (
    ActionPlanInputSerializer,
    EvidenceInputSerializer,
    RespondInputSerializer,
    NotesInputSerializer,
    ReviewInputSerializer,
    StepProgressInputSerializer,
    VerifyInputSerializer,
)

from .filters import ReferenceSearchFilter, RecommendationFilterSet, RecommendationOrderingFilter
from .models import AuditReport, Recommendation
from .serializers import (
    AuditReportDetailSerializer,
    AuditReportSerializer,
    RecommendationCreateSerializer,
    RecommendationDetailSerializer,
    RecommendationListSerializer,
    RecommendationUpdateSerializer,
    is_overdue,
)

User = get_user_model()


def _clip_for_log(value, limit=500):
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    return value


# A spreadsheet treats a cell starting with one of these as a formula.
_FORMULA_TRIGGERS = ("=", "+", "-", "@", chr(9), chr(13))


def _csv_cell(value):
    """CSV text for one value. Only a missing value becomes an empty cell:
    `value or ""` used to blank out legitimate zeros (priority score 0).

    Text that starts like a formula is prefixed with a quote (OWASP CSV
    injection guidance, S16): Excel/Sheets then show it as text instead of
    evaluating `=HYPERLINK(...)` typed into a finding. Numbers stay numbers.
    """
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_FORMULA_TRIGGERS):
        return "'" + value
    return value


class _EchoBuffer:
    """csv.writer sink that returns each row instead of accumulating it."""

    def write(self, value):
        return value


class PendingApprovalsView(APIView):
    """Council: reports awaiting ratification."""

    permission_classes = [IsCouncil]

    def get(self, request):
        reports = (
            AuditReport.objects.filter(
                municipality=request.user.municipality,
                status=AuditReport.Status.PENDING_COUNCIL,
            )
            .select_related("department", "created_by", "municipality")
            .annotate(recommendations_count=Count("recommendations"))
            # Meta.ordering is ignored once Count() adds a GROUP BY, so the
            # queue order must be explicit: longest-waiting report first.
            .order_by("updated_at", "id")
        )
        return Response(
            AuditReportSerializer(reports, many=True, context={"request": request}).data
        )


class AuditReportViewSet(viewsets.ModelViewSet):
    """Reports: creation and lifecycle actions are audit-only; ratification
    is council-only. All list access is scoped by role."""

    http_method_names = ["get", "post", "patch", "head", "options"]
    filterset_fields = ["status", "department", "engagement_type"]
    search_fields = ["title"]

    def get_queryset(self):
        # created_by_detail serializes the author's department and
        # municipality names; without them joined here every row costs a query.
        qs = (
            AuditReport.objects.select_related(
                "department", "municipality",
                "created_by__department", "created_by__municipality",
            )
            .annotate(
                recommendations_count=Count("recommendations", distinct=True),
                # For `ready_for_council` without a query per report.
                at_council_gate=Count(
                    "recommendations",
                    filter=Q(recommendations__status=Recommendation.Status.PENDING_COUNCIL),
                    distinct=True,
                ),
            )
            # Meta.ordering is ignored once Count() adds a GROUP BY; without
            # this the register came back in arbitrary order.
            .order_by("-created_at", "-id")
        )
        return scope_reports(qs, self.request.user)

    def get_serializer_class(self):
        if self.action == "retrieve":
            return AuditReportDetailSerializer
        return AuditReportSerializer

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "submit_to_department",
                           "submit_to_council"):
            return [IsAudit()]
        if self.action == "ratify":
            return [IsCouncil()]
        return [IsAuthenticated()]

    @reject_duplicates
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        report = serializer.save(
            created_by=self.request.user, municipality=self.request.user.municipality
        )
        log_action(self.request.user, "report_created", report=report, title=report.title)

    def perform_update(self, serializer):
        if serializer.instance.status != AuditReport.Status.DRAFT:
            raise WorkflowError("Only draft reports can be edited.", code="report_not_draft")
        serializer.save()

    @action(detail=True, methods=["post"], url_path="submit-to-department")
    def submit_to_department(self, request, pk=None):
        report = services.submit_report_to_department(self.get_object(), request.user)
        return Response(AuditReportSerializer(report, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="submit-to-council")
    def submit_to_council(self, request, pk=None):
        report = services.submit_report_to_council(self.get_object(), request.user)
        return Response(AuditReportSerializer(report, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def ratify(self, request, pk=None):
        serializer = NotesInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        report = services.ratify_report(
            self.get_object(), request.user, notes=serializer.validated_data.get("notes", "")
        )
        return Response(AuditReportSerializer(report, context={"request": request}).data)


class RecommendationViewSet(viewsets.ModelViewSet):
    """Recommendations and every workflow action on them. Status is never
    writable directly — each action maps to a validated service call."""

    http_method_names = ["get", "post", "patch", "head", "options"]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    # Consumed by the throttled `export` action below.
    throttle_scope = "export"
    filter_backends = [DjangoFilterBackend, ReferenceSearchFilter, RecommendationOrderingFilter]
    filterset_class = RecommendationFilterSet
    # The report title too: the global search promises "number, report or words".
    search_fields = ["text", "root_cause", "report__title"]
    # risk_level/risk sort by severity; target_date by the plan's date;
    # deadline by the binding deadline; waiting by queue age.
    ordering_fields = [
        "priority_score", "created_at", "risk_level", "risk", "status",
        "target_date", "deadline", "waiting", "id",
    ]

    def get_queryset(self, detail=None):
        qs = Recommendation.objects.select_related(
            "report__department", "report__municipality",
            "action_plan__responsible_employee", "response", "similar_recommendation",
        ).prefetch_related("action_plan__steps")
        if detail or (detail is None and self.action == "retrieve"):
            qs = qs.prefetch_related(
                "approvals__approved_by", "evidence_files__uploaded_by",
                "verifications__reviewed_by", "verifications__assigned_to",
                "trail_entries__user", "response__submitted_by",
                "reminder_dispatches__recipient",
            )
        # Stage, binding deadline, overdue and queue age, computed in SQL so
        # filters, ordering and every row agree (apps.workflow.presentation).
        return annotate_workflow(scope_recommendations(qs, self.request.user))

    def get_serializer_class(self):
        if self.action == "create":
            return RecommendationCreateSerializer
        if self.action == "retrieve":
            return RecommendationDetailSerializer
        if self.action in ("update", "partial_update"):
            return RecommendationUpdateSerializer
        return RecommendationListSerializer

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "review",
                           "review_plan", "verify", "confirm_recurrence",
                           "submit_for_closure", "return_to_verification"):
            return [IsAudit()]
        if self.action in ("respond", "submit_plan", "review_implementation"):
            return [IsDepartmentHead()]
        if self.action == "council_closure":
            return [IsCouncil()]
        return [IsAuthenticated()]

    @reject_duplicates
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        recommendation = serializer.save()
        log_action(
            self.request.user, "recommendation_created",
            recommendation=recommendation, report=recommendation.report,
            text=recommendation.text[:200],
        )
        # Recurrence flagging is local, deterministic and cheap, so it runs
        # inline — but it is still advisory, so a failure must not cost the
        # auditor their recommendation.
        try:
            from apps.ai_similarity.service import flag_if_recurring

            flag_if_recurring(recommendation, user=self.request.user)
        except Exception:
            logging.getLogger("apps.ai").warning(
                "recurrence_flagging_skipped rec=%s", recommendation.pk, exc_info=True
            )
        # LLM-backed quality analysis and match explanations deliberately do NOT
        # run here. Each can spend up to AI_TIMEOUT_SECONDS talking to a remote
        # provider, and two of them inside a create request risks exhausting the
        # serverless function budget and failing a write the auditor already
        # completed. They are computed on demand by the /api/ai/ endpoints,
        # which cache their result, so nothing is lost by deferring them.

    def update(self, request, *args, **kwargs):
        """Edit an unissued draft and answer with the full case, like every
        other action on this resource."""
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        if (
            instance.status != Recommendation.Status.DRAFT
            or instance.report.status != AuditReport.Status.DRAFT
        ):
            raise WorkflowError(
                "Only draft recommendations in a draft report can be edited.",
                code="draft_only",
            )
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)

        tracked = ("text", "root_cause", "risk_level", "priority_score")
        before = {field: getattr(instance, field) for field in tracked}
        recommendation = serializer.save()
        changes = {
            field: {"from": _clip_for_log(before[field]), "to": _clip_for_log(getattr(recommendation, field))}
            for field in tracked
            if before[field] != getattr(recommendation, field)
        }
        if changes:
            log_action(
                request.user, "recommendation_updated",
                recommendation=recommendation, report=recommendation.report,
                changes=changes,
            )
        if "text" in changes or "root_cause" in changes:
            self._refresh_recurrence(recommendation, request.user)
        return self._detail(request, recommendation)

    def _refresh_recurrence(self, recommendation, user):
        """The wording changed, so the stored embedding and any automatic
        recurrence flag describe the old text. A human-confirmed recurrence
        is the auditor's decision and is left alone."""
        if recommendation.recurrence_confirmed:
            return
        recommendation.embedding = None
        recommendation.embedding_model = ""
        recommendation.is_recurring = False
        recommendation.similar_recommendation = None
        recommendation.similarity_score = None
        recommendation.save(update_fields=[
            "embedding", "embedding_model", "is_recurring",
            "similar_recommendation", "similarity_score", "updated_at",
        ])
        try:
            from apps.ai_similarity.service import flag_if_recurring

            flag_if_recurring(recommendation, user=user)
        except Exception:
            logging.getLogger("apps.ai").warning(
                "recurrence_flagging_skipped rec=%s", recommendation.pk, exc_info=True
            )

    def _detail(self, request, recommendation):
        """The full case after an action, loaded like a normal case read."""
        data = RecommendationDetailSerializer(
            self.get_queryset(detail=True).get(pk=recommendation.pk), context={"request": request}
        ).data
        return Response(data)

    # -- Department response ------------------------------------------------
    @action(detail=True, methods=["post"])
    def respond(self, request, pk=None):
        recommendation = self.get_object()
        data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        # Multipart submissions (attachment) carry the nested plan as a JSON string.
        plan_raw = data.get("plan")
        if isinstance(plan_raw, str) and plan_raw.strip():
            import json
            try:
                data["plan"] = json.loads(plan_raw)
            except json.JSONDecodeError:
                return Response({"plan": "Invalid JSON."}, status=status.HTTP_400_BAD_REQUEST)
        elif plan_raw == "":
            data.pop("plan")
        serializer = RespondInputSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        plan_data = self._resolve_plan_data(serializer.validated_data.get("plan"))
        services.submit_response(
            recommendation,
            request.user,
            decision=serializer.validated_data["decision"],
            justification=serializer.validated_data.get("justification", ""),
            attachment=serializer.validated_data.get("attachment"),
            plan_data=plan_data,
            stored_name=serializer.validated_data.get("stored_name") or "",
        )
        return self._detail(request, recommendation)

    # -- Audit review of the response ----------------------------------------
    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        recommendation = self.get_object()
        serializer = ReviewInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.review_response(
            recommendation, request.user,
            accept=serializer.validated_data["accept"],
            notes=serializer.validated_data.get("notes", ""),
        )
        return self._detail(request, recommendation)

    # -- Action plan ----------------------------------------------------------
    @action(detail=True, methods=["post"], url_path="action-plan")
    def submit_plan(self, request, pk=None):
        recommendation = self.get_object()
        serializer = ActionPlanInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.submit_action_plan(
            recommendation, request.user,
            self._resolve_plan_data(serializer.validated_data),
        )
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"], url_path="action-plan/review")
    def review_plan(self, request, pk=None):
        recommendation = self.get_object()
        serializer = ReviewInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.review_action_plan(
            recommendation, request.user,
            approve=serializer.validated_data["accept"],
            notes=serializer.validated_data.get("notes", ""),
        )
        return self._detail(request, recommendation)

    # -- Execution -------------------------------------------------------------
    @action(detail=True, methods=["post"], url_path=r"steps/(?P<step_id>\d+)/progress")
    def step_progress(self, request, pk=None, step_id=None):
        recommendation = self.get_object()
        serializer = StepProgressInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            step = ActionStep.objects.get(pk=step_id, plan__recommendation=recommendation)
        except ActionStep.DoesNotExist:
            return Response({"detail": "Step not found."}, status=status.HTTP_404_NOT_FOUND)
        services.update_step_progress(
            recommendation, step, request.user,
            progress_percent=serializer.validated_data.get("progress_percent"),
            is_done=serializer.validated_data.get("is_done"),
            comments=serializer.validated_data.get("comments"),
        )
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"])
    @reject_duplicates
    def evidence(self, request, pk=None):
        recommendation = self.get_object()
        serializer = EvidenceInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        step = None
        step_id = serializer.validated_data.get("step")
        if step_id:
            try:
                step = ActionStep.objects.get(pk=step_id, plan__recommendation=recommendation)
            except ActionStep.DoesNotExist:
                return Response({"detail": "Step not found."}, status=status.HTTP_404_NOT_FOUND)
        evidence = services.add_evidence(
            recommendation, request.user,
            file=serializer.validated_data.get("file"),
            step=step,
            notes=serializer.validated_data.get("notes", ""),
            stored_name=serializer.validated_data.get("stored_name") or "",
        )
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"], url_path=r"evidence/(?P<evidence_id>\d+)/delete")
    def delete_evidence(self, request, pk=None, evidence_id=None):
        recommendation = self.get_object()
        try:
            evidence = Evidence.objects.get(pk=evidence_id, recommendation=recommendation)
        except Evidence.DoesNotExist:
            return Response({"detail": "Evidence not found."}, status=status.HTTP_404_NOT_FOUND)
        services.delete_evidence(recommendation, request.user, evidence)
        return self._detail(request, recommendation)

    @action(detail=True, methods=["get"], url_path="response-attachment")
    def response_attachment(self, request, pk=None):
        """The management response's supporting document, for callers who may
        see this case (row scoping via get_object); every access is logged."""
        from apps.core.media_views import serve_protected_file
        from apps.core.models import log_action

        recommendation = self.get_object()
        response = getattr(recommendation, "response", None)
        if response is None or not response.attachment:
            return Response({"detail": "No attachment.", "code": "not_found"}, status=404)
        log_action(
            request.user, "response_attachment_downloaded", recommendation=recommendation,
            report=recommendation.report, file_name=response.attachment.name,
        )
        return serve_protected_file(response.attachment, request)

    @action(detail=True, methods=["post"], url_path="mark-implemented")
    def mark_implemented(self, request, pk=None):
        recommendation = self.get_object()
        services.mark_implemented(recommendation, request.user)
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"], url_path="review-implementation")
    def review_implementation(self, request, pk=None):
        recommendation = self.get_object()
        serializer = ReviewInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.review_implementation(
            recommendation, request.user,
            accept=serializer.validated_data["accept"],
            notes=serializer.validated_data.get("notes", ""),
        )
        return self._detail(request, recommendation)

    # -- Verification ------------------------------------------------------------
    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        recommendation = self.get_object()
        serializer = VerifyInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "criteria" not in request.data and (data.get("send_to_council") or data.get("decision") == "sufficient"):
            # Review G3 (finding 5): a page loaded before the criteria rule
            # sends no `criteria` key. The rule stands; the page must reload.
            raise WorkflowError(
                "This page is out of date. Reload it and record the decision again.",
                code="client_out_of_date",
            )
        if data.get("send_to_council"):
            services.verify_and_submit_for_closure(
                recommendation, request.user,
                notes=data.get("notes", ""),
                closure_notes=data.get("closure_notes", ""),
                criteria=data.get("criteria") or {},
            )
        else:
            services.verify(
                recommendation, request.user,
                decision=data["decision"],
                notes=data.get("notes", ""),
                rejected_items=data.get("rejected_items", ""),
                rejection_reason=data.get("rejection_reason", ""),
                required_action=data.get("required_action", ""),
                action_deadline=data.get("action_deadline"),
                criteria=data.get("criteria") or {},
            )
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"], url_path="submit-for-closure")
    def submit_for_closure(self, request, pk=None):
        recommendation = self.get_object()
        serializer = NotesInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.submit_for_closure(
            recommendation, request.user, notes=serializer.validated_data.get("notes", "")
        )
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"], url_path="return-to-verification")
    @reject_duplicates
    def return_to_verification(self, request, pk=None):
        recommendation = self.get_object()
        serializer = NotesInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.return_to_verification(
            recommendation, request.user, notes=serializer.validated_data.get("notes", "")
        )
        return self._detail(request, recommendation)

    @action(detail=True, methods=["post"], url_path="council-closure")
    def council_closure(self, request, pk=None):
        recommendation = self.get_object()
        serializer = ReviewInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.council_closure(
            recommendation, request.user,
            accept=serializer.validated_data["accept"],
            notes=serializer.validated_data.get("notes", ""),
        )
        return self._detail(request, recommendation)

    # -- Export -------------------------------------------------------------------
    @action(
        detail=False,
        methods=["get"],
        url_path="export",
        throttle_classes=[ScopedRateThrottle],
    )
    def export(self, request):
        """CSV of the COMPLETE filtered result set, not just the current page.

        Runs through the same scoping, filter backends and search as the list
        endpoint, so an export can never widen what the user is allowed to see.
        Streams so a large municipality does not build the whole file in memory.
        """
        queryset = self.filter_queryset(self.get_queryset())

        columns = [
            ("reference", lambda r: record_code(r.id)),
            ("report", lambda r: r.report.title),
            ("engagement_type", lambda r: r.report.get_engagement_type_display()),
            ("department", lambda r: r.report.department.name),
            ("text", lambda r: " ".join((r.text or "").split())),
            ("root_cause", lambda r: " ".join((r.root_cause or "").split())),
            ("risk_level", lambda r: r.get_risk_level_display()),
            ("priority_score", lambda r: r.priority_score),
            ("status", lambda r: r.get_status_display()),
            ("resolution", lambda r: r.get_resolution_display() if r.resolution else ""),
            ("is_recurring", lambda r: "yes" if r.is_recurring else "no"),
            (
                "recurrence_confirmed",
                lambda r: "yes" if r.recurrence_confirmed else "no",
            ),
            (
                "responsible_employee",
                lambda r: getattr(
                    getattr(r, "action_plan", None), "responsible_employee", None
                )
                and r.action_plan.responsible_employee.full_name_ar,
            ),
            (
                "target_date",
                lambda r: getattr(getattr(r, "action_plan", None), "target_date", "") or "",
            ),
            ("overdue", lambda r: "yes" if is_overdue(r) else "no"),
            ("created_at", lambda r: r.created_at.date().isoformat()),
            ("closed_at", lambda r: r.closed_at.date().isoformat() if r.closed_at else ""),
        ]

        def rows():
            buffer = _EchoBuffer()
            writer = csv.writer(buffer)
            # BOM so Excel opens the Arabic columns as UTF-8 rather than mojibake.
            yield "﻿"
            yield writer.writerow([name for name, _ in columns])
            for rec in queryset.iterator(chunk_size=500):
                yield writer.writerow([_csv_cell(accessor(rec)) for _, accessor in columns])

        filename = f"recommendations-{timezone.localdate().isoformat()}.csv"
        response = StreamingHttpResponse(rows(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        log_action(request.user, "recommendations_exported", count=queryset.count())
        return response

    # -- Recurrence (human-in-the-loop) --------------------------------------------
    @action(detail=True, methods=["post"], url_path="confirm-recurrence")
    def confirm_recurrence(self, request, pk=None):
        recommendation = self.get_object()
        confirmed = bool(request.data.get("confirmed"))
        services.confirm_recurrence(recommendation, request.user, confirmed)
        return self._detail(request, recommendation)

    # `check-similar` was removed here: it duplicated
    # GET /api/ai/recommendations/{id}/similar/ with a second, slightly
    # different scoring path and no caller in the frontend. One similarity
    # surface means one set of thresholds and one explanation of a match.

    # -- Helpers ----------------------------------------------------------------
    def _resolve_plan_data(self, plan_input):
        if not plan_input:
            return None
        try:
            employee = User.objects.get(pk=plan_input["responsible_employee"])
        except User.DoesNotExist:
            raise WorkflowError("Responsible employee not found.", code="employee_not_found")
        return {
            "responsible_employee": employee,
            "target_date": plan_input["target_date"],
            "notes": plan_input.get("notes", ""),
            "steps": plan_input.get("steps"),
        }
