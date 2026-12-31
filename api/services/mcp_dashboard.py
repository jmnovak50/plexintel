"""Resolve visual selections against an authorized analytics result. Never aggregate here."""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, StrictBool, model_validator

from api.services import watch_analytics as wa
from api.services.mcp_presentation import Localized, Options

Duration = Literal["human", "hms", "decimal_hours", "minutes", "days", "exact"]
Precision = Annotated[int, Field(strict=True, ge=0, le=6)]
Metrics = Annotated[list[wa.Metric], Field(min_length=1, max_length=12)]
Group = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,39}$")]
TIME = {"hour", "day", "week", "month", "year"}


class Measures(Options):
    type: Literal["kpi", "table"]
    metrics: Metrics
    breakdown: Group | None = None
    comparison: bool | None = Field(None, strict=True, description="Totals only. Defaults to the query comparison.")
    precision: Precision | None = None
    duration_format: Duration | None = None

    @model_validator(mode="after")
    def compatible(self) -> Self:
        if len(set(self.metrics)) != len(self.metrics):
            raise ValueError("Duplicate measure")
        if self.breakdown and (self.type == "kpi" or self.comparison):
            raise ValueError("Use totals for indicators and comparisons")
        return self


class Chart(Options):
    type: Literal["bar", "distribution", "time_series", "ranked"]
    breakdown: Group
    metric: wa.Metric
    category: Literal["movies", "series"] | None = Field(
        None, description="Optional ranked subset of a media_type + item or media_type + series breakdown."
    )
    orientation: Literal["horizontal", "vertical"] | None = None
    precision: Precision | None = None
    duration_format: Duration | None = None

    @model_validator(mode="after")
    def orientation_supported(self) -> Self:
        if self.category and self.type != "ranked":
            raise ValueError("Category requires a ranking")
        if self.orientation and self.type not in ("bar", "distribution"):
            raise ValueError("Only bars and distributions have an orientation")
        return self


Section = Annotated[Measures | Chart, Field(discriminator="type")]


class Dashboard(Localized):
    duration_format: Duration = "human"
    source_position: Literal["header", "footer"] = "header"
    expand_definitions: StrictBool = False
    expand_coverage: StrictBool = False
    sections: list[Section] = Field(min_length=1, max_length=8)

    def validate_selection(self, query: wa.Query) -> None:
        groups = {b.id: b for b in query.breakdowns}
        if self.timezone and self.timezone != query.timezone:
            raise ValueError("Use the reporting timezone")
        for section in self.sections:
            if isinstance(section, Measures):
                if section.comparison and not query.compare:
                    raise ValueError("Comparison requires a second period")
                metrics = section.metrics
            else:
                metrics = [section.metric]
            if not set(metrics) <= set(query.metrics):
                raise ValueError("Request the selected metrics")
            if not section.breakdown:
                continue
            group = groups.get(section.breakdown)
            if group is None:
                raise ValueError("Unknown breakdown")
            if section.type == "time_series" and (
                len(group.dimensions) != 1 or group.dimensions[0] not in TIME or group.sort
            ):
                raise ValueError("Time series require a single chronological breakdown")
            if section.type == "ranked":
                if not group.sort or group.sort.metric != section.metric:
                    raise ValueError("Request ranking by the displayed metric")
                if section.category:
                    target = "item" if section.category == "movies" else "series"
                    if set(group.dimensions) != {"media_type", target}:
                        raise ValueError("Request media type and the corresponding title dimension")


def defaults(query: wa.Query) -> Dashboard:
    sections: list[Section] = [Measures(type="kpi", metrics=query.metrics)]
    for group in query.breakdowns:
        if group.sort:
            sections.append(Chart(type="ranked", breakdown=group.id, metric=group.sort.metric))
        elif len(query.metrics) == len(group.dimensions) == 1:
            kind = "time_series" if group.dimensions[0] in TIME else "bar"
            sections.append(Chart(type=kind, breakdown=group.id, metric=query.metrics[0]))
        else:
            sections.append(Measures(type="table", breakdown=group.id, metrics=query.metrics))
    return Dashboard(sections=sections)


class DashboardResult(BaseModel):
    version: Literal["watch-dashboard/1", "watch-preparing/1"] = "watch-dashboard/1"
    query: wa.Query
    report: wa.WatchStatistics | None
    presentation: Dashboard

    @model_validator(mode="after")
    def verify_result(self) -> Self:
        q, r = self.query, self.report
        self.presentation.validate_selection(q)
        if self.version == "watch-preparing/1":
            if r is not None or q.scope != "server":
                raise ValueError("Invalid preparation")
            return self
        if r is None:
            raise ValueError("Missing report")
        if q.scope == "self" and r.strategy != "direct":
            raise ValueError("Personal reports must be direct")
        expected = set(q.metrics)
        if (r.scope, r.subject, r.timezone, r.filters, r.viewer) != (q.scope, q.user, q.timezone, q.filters, q.viewer):
            raise ValueError("Incorrect report scope")
        if set(r.definitions) != expected or bool(r.previous) != bool(q.compare):
            raise ValueError("Incomplete report")
        if set(r.changes or {}) != (expected if q.compare else set()):
            raise ValueError("Incomplete comparison")
        groups = {b.id: b for b in q.breakdowns}
        for period in (r.current, r.previous):
            if period is None:
                continue
            if not period.page_traversal_complete or set(period.totals.values) != expected or set(period.breakdowns) != set(groups):
                raise ValueError("Incomplete period")
            for key, group in period.breakdowns.items():
                if any(set(row.values) != expected or set(row.dimensions) != set(groups[key].dimensions)
                       for row in group.rows):
                    raise ValueError("Incorrect group fields")
        return self
