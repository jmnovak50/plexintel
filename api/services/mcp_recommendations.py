"""Projection of the authorized recommendation page. No additional score or history queries."""
import json
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator

from api.services.agent_tool_service import AgentRecommendationsResponse
from api.services.mcp_presentation import Column, Options, Presentation
from api.services.recommendation_query_service import resolve_recommendation_view

_FIELDS = json.loads((Path(__file__).parents[1] / "resources/recommendation_fields.json").read_text())
RecommendationField = StrEnum("RecommendationField", {field: field for field in _FIELDS})
View = Literal["movies", "shows", "seasons", "episodes", "all"]
Media = Literal["movie", "movies", "episode", "episodes", "show", "shows", "series", "season", "seasons"]
Limit = Annotated[int, Field(strict=True, ge=1, le=250)]
Probability = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]
User = Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]


class Order(Options):
    field: Literal["score", "title", "year", "media_type"] = "score"
    direction: Literal["asc", "desc"] = "desc"

    def sql_sort(self) -> list[str]:
        field = "predicted_probability" if self.field == "score" else self.field
        return [f"{field}:{self.direction}"]


class Query(Options):
    user: User | None = None
    view: View | None = None
    media_type: Media | None = None
    limit: Limit = 25
    min_score: Probability | None = None
    max_score: Probability | None = None
    order_by: Order = Field(default_factory=Order)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.view and self.media_type and self.view != resolve_recommendation_view(media_type=self.media_type):
            raise ValueError("Conflicting media filters")
        if self.min_score is not None and self.max_score is not None and self.min_score > self.max_score:
            raise ValueError("Inverted score bounds")
        return self


class Layout(Presentation[RecommendationField]):
    registry = _FIELDS

    @model_validator(mode="after")
    def supported(self) -> Self:
        if self.sort and self.sort.field in {"poster_url", "why"}:
            raise ValueError("Choose a sortable field")
        for c in self.columns or []:
            if c.label and c.field in {"score", "why", "title_traits", "taste_match", "explanation", "rank"}:
                raise ValueError("Evidence and prediction labels are fixed")
        return self

    def resolved(self) -> Self:
        if self.columns:
            return self
        fields = ["rank", "title", "year", "score"]
        if self.show_posters:
            fields.insert(1, "poster_url")
        return self.model_copy(update={"columns": [
            Column[RecommendationField](field=name, precision=1 if name == "score" else None)
            for name in fields
        ]})


class Item(BaseModel):
    rank: int
    rating_key: int = Field(gt=0)
    title: str
    show_title: str | None
    media_type: str
    year: int | None
    score: Probability
    scored_at: datetime | None
    poster_url: str | None
    summary: str | None
    duration: int | None
    genres: str | None
    title_traits: list[str]
    taste_match: str | None
    explanation: str | None


class Result(BaseModel):
    version: Literal["recommendations/1"] = "recommendations/1"
    source: Literal["PlexIntel predictions"] = "PlexIntel predictions"
    query: Query
    presentation: Layout
    count: int
    items: list[Item]


def project(page: AgentRecommendationsResponse, query: Query, layout: Layout, origin: str) -> Result:
    layout = layout.resolved()
    fields = {c.field for c in layout.columns}
    if layout.sort:
        fields.add(layout.sort.field)
    if "why" in fields:
        fields.update(("title_traits", "taste_match", "explanation"))
    items = []
    for rank, row in enumerate(page.items, 1):
        fact = (row.viewing_history_connection or {}).get("display_text")
        items.append(Item(
            rank=rank, rating_key=row.rating_key, media_type=row.media_type,
            title=row.title, show_title=row.show_title, year=row.year,
            score=row.score, scored_at=row.scored_at,
            poster_url=f"{origin}/api/posters/{row.rating_key}?w=180" if "poster_url" in fields else None,
            summary=row.summary if "summary" in fields else None,
            duration=row.duration if "duration" in fields else None,
            genres=row.genres if "genres" in fields else None,
            title_traits=row.title_traits if "title_traits" in fields else [],
            taste_match=fact if "taste_match" in fields and isinstance(fact, str) and fact.strip() else None,
            explanation=row.explanation if "explanation" in fields else None,
        ))
    return Result(query=query, presentation=layout, count=page.count, items=items)
