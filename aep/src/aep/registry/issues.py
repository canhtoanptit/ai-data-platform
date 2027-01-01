"""What validation reports: one `Issue` per failure, collected, never raised."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["error", "warning"]


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule: str
    severity: Severity
    file: str
    path: str
    message: str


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


def error(rule: str, file: str, path: str, message: str) -> Issue:
    return Issue(rule=rule, severity="error", file=file, path=path, message=message)


def warning(rule: str, file: str, path: str, message: str) -> Issue:
    return Issue(rule=rule, severity="warning", file=file, path=path, message=message)
