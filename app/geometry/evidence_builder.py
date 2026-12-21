"""Convert geometry metrics into immutable, ID-addressable evidence records."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import ValidationError

from app.schemas.evidence import Evidence, EvidenceCategory, EvidenceProvenance
from app.schemas.plan import ApartmentPlan

SCHEMA_VERSION = "1.0"
ENGINE_VERSION = "app.geometry.tools@0.1.0"


def compute_plan_hash(plan: ApartmentPlan | Mapping[str, Any]) -> str:
    """Return a stable SHA-256 hash of the canonical validated plan payload."""
    if isinstance(plan, ApartmentPlan):
        payload: Any = plan.model_dump(mode="json")
    else:
        try:
            parsed = ApartmentPlan.model_validate(dict(plan))
        except ValidationError:
            payload = dict(plan)
        else:
            payload = parsed.model_dump(mode="json")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


class EvidenceBuilder:
    """Build deterministic evidence records scoped to one plan hash."""

    def __init__(self, plan_hash: str) -> None:
        self.plan_hash = plan_hash
        self._occurrences: dict[str, int] = {}

    @property
    def provenance(self) -> EvidenceProvenance:
        """Return the provenance block shared by this plan's evidence records."""
        return EvidenceProvenance(
            schema_version=SCHEMA_VERSION,
            plan_hash=self.plan_hash,
            engine=ENGINE_VERSION,
        )

    def build(
        self,
        *,
        category: EvidenceCategory,
        subject_ids: Iterable[str],
        metric: str,
        value: float | bool | str,
        unit: str,
        method: str,
        limitations: Iterable[str] = (),
    ) -> Evidence:
        """Create one evidence record with an ID deterministic for this plan hash."""
        subjects = list(subject_ids)
        key = "|".join([self.plan_hash, category, metric, ",".join(subjects), str(value), unit])
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:6].upper()
        plan_tag = self.plan_hash.removeprefix("sha256:")[:8].upper()
        base_id = f"EV-{category.upper()}-{plan_tag}-{digest}"
        occurrence = self._occurrences.get(base_id, 0) + 1
        self._occurrences[base_id] = occurrence
        evidence_id = base_id if occurrence == 1 else f"{base_id}-{occurrence}"
        return Evidence(
            id=evidence_id,
            category=category,
            subject_ids=subjects,
            metric=metric,
            value=value,
            unit=unit,
            method=method,
            provenance=self.provenance,
            limitations=list(limitations),
        )
