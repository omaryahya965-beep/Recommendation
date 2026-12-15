import os

from django.conf import settings
from rest_framework import serializers

from apps.accounts.serializers import UserSerializer
from apps.core.limits import NOTE_MAX
from apps.workflow.criteria import ANSWERS, CRITERIA
from apps.core.files import validate_stored_name

from .models import (
    ActionPlan,
    ActionStep,
    ApprovalRecord,
    Evidence,
    ManagementResponse,
    VerificationDecision,
)


def validate_upload(file):
    """Size and type checks run in DRF before any storage backend is invoked.

    Cloudinary does not replace these limits. MAX_UPLOAD_SIZE_MB and
    ALLOWED_UPLOAD_EXTENSIONS still apply in production.
    """
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if file.size > max_bytes:
        raise serializers.ValidationError(
            f"File exceeds the maximum size of {settings.MAX_UPLOAD_SIZE_MB} MB.",
            code="upload_too_large",
        )
    ext = os.path.splitext(file.name)[1].lower()
    if ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
        raise serializers.ValidationError(
            f"File type '{ext}' is not allowed. Allowed: "
            + ", ".join(settings.ALLOWED_UPLOAD_EXTENSIONS),
            code="upload_type_not_allowed",
        )
    return file


class ActionStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = ActionStep
        fields = [
            "id", "title", "order", "depends_on", "is_done", "progress_percent",
            "comments", "is_required_for_closure", "updated_at",
        ]
        read_only_fields = fields


class ActionPlanSerializer(serializers.ModelSerializer):
    steps = ActionStepSerializer(many=True, read_only=True)
    responsible_employee_detail = UserSerializer(source="responsible_employee", read_only=True)

    class Meta:
        model = ActionPlan
        fields = [
            "id", "recommendation", "responsible_employee", "responsible_employee_detail",
            "target_date", "notes", "status", "review_notes", "revision_count",
            "steps", "created_at", "updated_at",
        ]
        read_only_fields = fields


class ManagementResponseSerializer(serializers.ModelSerializer):
    submitted_by_detail = UserSerializer(source="submitted_by", read_only=True)
    # The authorization-checked endpoint, never the storage URL (S6).
    attachment = serializers.SerializerMethodField()
    attachment_name = serializers.SerializerMethodField()

    def get_attachment(self, obj):
        if not obj.attachment:
            return None
        path = f"/api/recommendations/{obj.recommendation_id}/response-attachment/"
        request = self.context.get("request")
        return request.build_absolute_uri(path) if request is not None else path

    def get_attachment_name(self, obj):
        return os.path.basename(obj.attachment.name) if obj.attachment else None

    class Meta:
        model = ManagementResponse
        fields = [
            "id", "recommendation", "decision", "justification", "attachment", "attachment_name",
            "submitted_by", "submitted_by_detail", "review_status",
            "audit_review_notes", "revision_count", "created_at", "updated_at",
        ]
        read_only_fields = fields


class ApprovalRecordSerializer(serializers.ModelSerializer):
    approved_by_detail = UserSerializer(source="approved_by", read_only=True)
    # "approved" | "closed" | "reopened" | "returned" (D26).
    outcome = serializers.SerializerMethodField()

    class Meta:
        model = ApprovalRecord
        fields = ["id", "approval_type", "approved_by", "approved_by_detail", "notes", "outcome", "created_at"]
        read_only_fields = fields

    def get_outcome(self, obj):
        from apps.workflow.presentation import approval_outcome

        return approval_outcome(obj, obj.recommendation)


class EvidenceSerializer(serializers.ModelSerializer):
    uploaded_by_detail = UserSerializer(source="uploaded_by", read_only=True)
    # The file's name only; the bytes are reached through `file_url` (S6).
    file = serializers.SerializerMethodField()

    def get_file(self, obj):
        return os.path.basename(obj.file.name) if obj.file else None
    file_url = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()

    class Meta:
        model = Evidence
        fields = [
            "id", "recommendation", "step", "file", "file_url", "uploaded_by",
            "uploaded_by_detail", "notes", "uploaded_at", "can_delete",
        ]
        read_only_fields = fields

    def get_can_delete(self, obj):
        """Whether the requesting user may delete this file now — the same
        rule `delete_evidence` enforces."""
        from apps.workflow.services.execution import evidence_delete_blocker

        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return False
        return evidence_delete_blocker(obj.recommendation, user, obj) is None

    def get_file_url(self, obj):
        """Authorization-checked download endpoint, not the raw storage URL.

        Handing out the storage URL directly makes a confidential evidence file
        readable by anyone who obtains the link. This route re-checks that the
        caller may see the parent recommendation and records the access.
        """
        if not obj.file:
            return None
        request = self.context.get("request")
        path = f"/api/evidence/{obj.pk}/download/"
        if request is not None:
            return request.build_absolute_uri(path)
        return path


class VerificationDecisionSerializer(serializers.ModelSerializer):
    reviewed_by_detail = UserSerializer(source="reviewed_by", read_only=True)
    assigned_to_detail = UserSerializer(source="assigned_to", read_only=True)

    class Meta:
        model = VerificationDecision
        fields = [
            "id", "decision", "reviewed_by", "reviewed_by_detail", "notes",
            "rejected_items", "rejection_reason", "required_action",
            "action_deadline", "assigned_to", "assigned_to_detail", "created_at",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Input serializers for workflow actions
# ---------------------------------------------------------------------------
class ActionStepInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=255)
    order = serializers.IntegerField(required=False, min_value=0)
    comments = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    depends_on_index = serializers.IntegerField(required=False, allow_null=True, min_value=0)


class ActionPlanInputSerializer(serializers.Serializer):
    responsible_employee = serializers.IntegerField()
    target_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    steps = ActionStepInputSerializer(many=True, required=False)


class RespondInputSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=ManagementResponse.Decision.choices)
    justification = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    attachment = serializers.FileField(required=False, allow_null=True, validators=[validate_upload])
    stored_name = serializers.CharField(required=False, allow_blank=True, max_length=255)
    plan = ActionPlanInputSerializer(required=False, allow_null=True)

    def validate(self, attrs):
        stored = (attrs.get("stored_name") or "").strip()
        if stored:
            try:
                attrs["stored_name"] = validate_stored_name(stored, allowed_prefix="responses/")
            except ValueError as exc:
                raise serializers.ValidationError({"stored_name": str(exc)}, code="invalid_upload") from exc
            ext = os.path.splitext(attrs["stored_name"])[1].lower()
            if ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
                raise serializers.ValidationError(
                    {"stored_name": f"File type '{ext}' is not allowed."}, code="upload_type_not_allowed"
                )
        if attrs["decision"] == ManagementResponse.Decision.DISAGREE:
            if not attrs.get("justification", "").strip():
                raise serializers.ValidationError(
                    {"justification": "Disagreement requires a written justification."},
                    code="disagreement_requires_justification",
                )
            if not attrs.get("attachment") and not attrs.get("stored_name"):
                raise serializers.ValidationError(
                    {"attachment": "Disagreement requires a supporting attachment."},
                    code="attachment_required",
                )
        return attrs


class NotesInputSerializer(serializers.Serializer):
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)


class ReviewInputSerializer(serializers.Serializer):
    accept = serializers.BooleanField()
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)


class StepProgressInputSerializer(serializers.Serializer):
    progress_percent = serializers.IntegerField(required=False, min_value=0, max_value=100)
    is_done = serializers.BooleanField(required=False)
    comments = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)


class EvidenceInputSerializer(serializers.Serializer):
    file = serializers.FileField(required=False, allow_null=True, validators=[validate_upload])
    stored_name = serializers.CharField(required=False, allow_blank=True, max_length=255)
    step = serializers.IntegerField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)

    def validate(self, attrs):
        stored = (attrs.get("stored_name") or "").strip()
        if stored:
            try:
                attrs["stored_name"] = validate_stored_name(stored, allowed_prefix="evidence/")
            except ValueError as exc:
                raise serializers.ValidationError({"stored_name": str(exc)}, code="invalid_upload") from exc
            ext = os.path.splitext(attrs["stored_name"])[1].lower()
            if ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
                raise serializers.ValidationError(
                    {"stored_name": f"File type '{ext}' is not allowed."}, code="upload_type_not_allowed"
                )
        if not attrs.get("file") and not attrs.get("stored_name"):
            raise serializers.ValidationError({"file": "A file is required."}, code="file_required")
        return attrs


class VerifyInputSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=VerificationDecision.Decision.choices)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    rejected_items = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    rejection_reason = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    required_action = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    action_deadline = serializers.DateField(required=False, allow_null=True)
    # W4: "Sufficient + send to council" in one step. Both transitions and
    # both audit-trail entries are still written.
    send_to_council = serializers.BooleanField(required=False, default=False)
    closure_notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)
    # D19: the six criteria, {criterion: "yes" | "no" | "na"}. The service
    # decides which answers each decision needs.
    criteria = serializers.DictField(
        child=serializers.ChoiceField(choices=ANSWERS), required=False, default=dict
    )

    def validate_criteria(self, value):
        unknown = sorted(set(value) - set(CRITERIA))
        if unknown:
            raise serializers.ValidationError(f"Unknown criteria: {', '.join(unknown)}.", code="invalid")
        return value

    def validate(self, attrs):
        if attrs.get("send_to_council") and attrs["decision"] != VerificationDecision.Decision.SUFFICIENT:
            raise serializers.ValidationError(
                {"send_to_council": "Only a sufficient verification can be sent to the council."},
                code="send_to_council_requires_sufficient",
            )
        return attrs
