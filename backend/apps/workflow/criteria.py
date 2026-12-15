"""The six verification criteria (QA round 3, D19).

Internal audit answers six questions before deciding on evidence. Until D19
the answers only existed in the browser, so a "Sufficient" decision with a
closure referral could be recorded with nothing assessed. The rules, for
every NEW verification:

* Sufficient: all six answered "yes" (review finding 1, G1). A "no" or
  "na" means the evidence is not sufficient: the auditor records Partial or
  Insufficient. Before G1 a "no" was accepted, and the case then sat in
  closure review with a referral that could never pass;
* a closure referral (combined, or later from closure review): the latest
  sufficient verification answered every criterion "yes" (still checked,
  for cases verified under the old rule);
* Partial/Insufficient keep their own rules (what, why, required, deadline).

The answers are stored in the `verified_*` audit-trail entry (`criteria`).
A sufficient verification recorded before this rule has no answers there and
is not invalidated: it can still be referred.
"""
from __future__ import annotations

from apps.core.exceptions import WorkflowError

CRITERIA = ("executed", "approved", "applied", "effect", "sufficient", "sustained")
ANSWERS = ("yes", "no", "na")


def unanswered(criteria: dict) -> list[str]:
    return [key for key in CRITERIA if criteria.get(key) not in ("yes", "no")]


def not_yes(criteria: dict) -> list[str]:
    return [key for key in CRITERIA if criteria.get(key) != "yes"]


def check_sufficient(criteria: dict, referral: bool = False) -> None:
    """Sufficient needs every criterion "yes" (the referral rule is the same,
    so `referral` no longer adds anything; kept for callers)."""
    if not any(key in criteria for key in CRITERIA):
        raise WorkflowError(
            "A sufficient verification must answer every criterion: " + ", ".join(CRITERIA) + ".",
            code="criteria_unanswered",
            params={"criteria": list(CRITERIA)},
        )
    failed = not_yes(criteria)
    if failed:
        raise WorkflowError(
            "Sufficient needs every criterion answered yes; record Partial or Insufficient instead: "
            + ", ".join(failed) + ".",
            code="sufficient_criteria_not_met",
            params={"criteria": failed},
        )


def recorded_criteria(rec):
    """The answers of the latest sufficient verification, or None when it was
    recorded without them (before D19)."""
    from apps.core.models import AuditTrail

    entry = (
        AuditTrail.objects.filter(recommendation=rec, action="verified_sufficient")
        .order_by("-created_at", "-id")
        .values_list("metadata", flat=True)
        .first()
    )
    if not entry or not isinstance(entry.get("criteria"), dict):
        return None
    return entry["criteria"]


def referral_blockers(rec, user):
    """Guard precondition of `submit_for_closure`."""
    from .guards import Blocker

    criteria = recorded_criteria(rec)
    if criteria is None:
        return []
    failed = not_yes(criteria)
    return [Blocker("closure_criteria_not_met", {"criteria": failed})] if failed else []
