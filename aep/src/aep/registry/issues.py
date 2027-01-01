"""What validation reports: one `Issue` per failure, collected, never raised. `Issue` and its two
constructors live in `aep.common.issues`, because the policy bundle build reports them too."""

from pydantic import BaseModel, ConfigDict, Field

from aep.common.issues import Issue, Severity, error, warning

__all__ = ["Issue", "Severity", "ValidationReport", "error", "warning"]


class ValidationReport(BaseModel):
    """`valid` is true when no issue is an error; warnings and `info` never fail a pack."""

    model_config = ConfigDict(extra="forbid")

    valid: bool
    issues: list[Issue] = Field(default_factory=list)
    info: list[str] = Field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def rule_ids(self) -> set[str]:
        return {i.rule for i in self.issues}
