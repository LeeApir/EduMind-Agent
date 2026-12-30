"""Local companion's independently approved evaluation configuration."""

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from datetime import UTC, date, datetime
from uuid import UUID

from pydantic import AwareDatetime, Field, ValidationError

from app.core.product_mode import course_generation_enabled
from app.services.course_output import require_practice_output
from app.services.course_step_settlement import GrantUnavailable
from app.services.course_topics import StrictModel
from app.services.generation_output_policy import OutputProtocol, TokenPrice
from app.services.provider_gateway import ProviderError


class HistoryPermit(StrictModel):
    owner: UUID
    consent: UUID
    expires_at: AwareDatetime
    courses: dict[UUID, str]


class PriceEvidence(StrictModel):
    version: str = Field(min_length=1, max_length=100)
    source: str = Field(min_length=1, max_length=500)
    verified_on: date
    expires_on: date
    input_micros_per_million: int = Field(ge=0)
    output_micros_per_million: int = Field(ge=0)

    def price(self) -> TokenPrice | None:
        if not self.verified_on <= datetime.now(UTC).date() <= self.expires_on:
            return None
        return TokenPrice(self.version, self.input_micros_per_million, self.output_micros_per_million)


class EvaluationPermit(StrictModel):
    owner: UUID
    consent: UUID
    activated_at: AwareDatetime
    expires_at: AwareDatetime
    output: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    pricing: PriceEvidence | None = None


@dataclass(frozen=True)
class DemoEvaluation:
    path: Path
    owner: UUID
    outbound_enabled: Path

    def binding(self):
        try:
            if not course_generation_enabled() or any(
                not p.is_file() or p.is_symlink()
                for p in (self.path, self.path.with_suffix(".enabled"), self.outbound_enabled)
            ):
                raise GrantUnavailable("EVALUATION_DISABLED")
            if self.path.stat().st_mode & 0o077 or self.path.stat().st_size > 8192:
                raise GrantUnavailable("EVALUATION_DISABLED")
            permit = EvaluationPermit.model_validate_json(self.path.read_bytes())
            profile, protocol = require_practice_output()
            route = profile.routes[protocol]
            if (
                permit.owner != self.owner or not permit.activated_at <= datetime.now(UTC) < permit.expires_at
                or protocol != OutputProtocol.RESPONSES or profile.responses_approval != permit.output
                or (route.provider, route.model, route.endpoint)
                != ("deepseek", "deepseek-flash", "https://api.deepseek.com/responses")
            ):
                raise GrantUnavailable("EVALUATION_DISABLED")
            return permit, route
        except (OSError, ValidationError, ProviderError):
            raise GrantUnavailable("EVALUATION_DISABLED") from None


    def historical(self, course: UUID, version: str) -> bool:
        path = self.path.with_name("historical-evaluation.json")
        try:
            if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
                return False
            if path.stat().st_size > 32768:
                return False
            permit = HistoryPermit.model_validate_json(path.read_bytes())
            current, _ = self.binding()
            return (
                permit.owner == current.owner and permit.consent == current.consent
                and datetime.now(UTC) < permit.expires_at <= current.expires_at
                and permit.courses.get(course) == version
            )
        except (OSError, ValidationError, GrantUnavailable):
            return False


demo_evaluation: ContextVar[DemoEvaluation | None] = ContextVar("demo_evaluation", default=None)


def owner_filter(alias: str) -> tuple[str, dict]:
    scope = demo_evaluation.get()
    if scope is None:
        return "TRUE", {}
    return f"{alias}.owner_id=:demo_owner", {"demo_owner": scope.owner}
