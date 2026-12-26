"""Declarative MCP Apps presentation. Each dataset supplies its field allowlist."""
from enum import StrEnum
import json
from pathlib import Path
from typing import Annotated, ClassVar, Generic, Literal, Self, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

FieldName = TypeVar("FieldName", bound=StrEnum)
Size = Literal["small", "medium", "large"]
Format = Literal[
    "text", "long_text", "image", "integer", "decimal", "percent", "date", "time",
    "datetime", "duration", "list", "episode", "title_year", "series_title",
]
Label = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
Zone = Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$")]
Locale = Annotated[str, Field(pattern=r"^[a-zA-Z]{2,3}(-[a-zA-Z]{4})?(-([a-zA-Z]{2}|[0-9]{3}))?$")]


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Localized(Options):
    timezone: Zone | None = Field(None, description="IANA time zone. Omit to retain the source clock.")
    locale: Locale | None = Field(None, description="Language with optional script and region, e.g. en-US.")

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                if value.startswith(("posix/", "right/")) or value in ("localtime", "posixrules"):
                    raise ValueError
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError, OSError):
                raise ValueError("Use a supported IANA timezone") from None
        return value


class Column(Localized, Generic[FieldName]):
    field: FieldName
    label: Label | None = None
    format: Format | None = None
    size: Size | None = None
    align: Literal["left", "center", "right"] | None = None
    wrap: StrictBool = True
    truncate: int | None = Field(None, strict=True, ge=1, le=2000, description="Maximum visible characters")
    precision: int | None = Field(None, strict=True, ge=0, le=6)


class Sort(Options, Generic[FieldName]):
    field: FieldName
    direction: Literal["asc", "desc"] = "asc"


class Presentation(Localized, Generic[FieldName]):
    registry: ClassVar[dict]
    title: Label | None = None
    subtitle: str | None = Field(None, max_length=240)
    layout: Literal["table", "cards"] = "table"
    responsive: Literal["cards", "scroll"] = "cards"
    columns: list[Column[FieldName]] | None = Field(
        None, min_length=1, max_length=24,
        description="Exact visible fields in order. Include poster_url explicitly for a poster column.",
    )
    sort: Sort[FieldName] | None = None
    show_posters: StrictBool = True
    poster_size: Size = "medium"

    @model_validator(mode="after")
    def validate_columns(self) -> Self:
        seen = set()
        for column in self.columns or ():
            formats = self.registry[column.field]["formats"]
            fmt = column.format or formats[0]
            if fmt not in formats:
                raise ValueError(f"{column.field} supports {', '.join(formats)}")
            if (column.field, fmt) in seen:
                raise ValueError("Duplicate column")
            seen.add((column.field, fmt))
            if column.precision is not None and fmt not in ("decimal", "percent"):
                raise ValueError("Precision requires decimal or percent format")
            if column.timezone and fmt not in ("date", "time", "datetime"):
                raise ValueError("Column timezone requires a timestamp format")
            if fmt == "image" and not self.show_posters:
                raise ValueError("Remove the poster column or enable posters")
        return self


# The same manifest is bundled into the iframe at build time.
_FIELDS = json.loads((Path(__file__).parents[1] / "resources/recent_addition_fields.json").read_text())
RecentField = StrEnum("RecentField", {field: field for field in _FIELDS})


class RecentPresentation(Presentation[RecentField]):
    registry = _FIELDS
