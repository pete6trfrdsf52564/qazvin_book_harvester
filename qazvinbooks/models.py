"""Validated records emitted by the crawler."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BookRecord(BaseModel):
    """One bibliographic record. Only catalog metadata: no holdings, loans or files."""

    model_config = ConfigDict(extra="allow")

    source_key: str = Field(min_length=1)
    source_server: str | None = None
    source_db_id: str | None = None
    source_rec_id: str | None = None
    source_mfn: str | None = None
    source_rnum: str | None = None
    title: str = Field(min_length=1)
    subtitle: str | None = None
    material_type: str | None = None
    primary_author: str | None = None
    authors: list[str] = Field(default_factory=list)
    publisher: str | None = None
    publication_place: str | None = None
    publication_year: str | None = None
    edition: str | None = None
    subject: str | None = None
    subjects: list[str] = Field(default_factory=list)
    isbn: str | None = None
    issn: str | None = None
    language: str | None = None
    description: str | None = None
    abstract: str | None = None
    physical_description: str | None = None
    page_count: int | None = None
    call_number: str | None = None
    record_url: str | None = None
    full_record_url: str | None = None
    raw_card_html: str | None = None
    raw_full_html: str | None = None
    full_record_text: str | None = None
    result_fields: dict[str, Any] = Field(default_factory=dict)
    full_record_fields: dict[str, Any] = Field(default_factory=dict)
    full_record_fetched: bool = False
    query_text: str | None = None
    query_key: str | None = None
    page_index: int | None = None
    source_page_url: str | None = None

    @field_validator("source_key", "title", mode="before")
    @classmethod
    def strip_required_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("authors", "subjects", mode="before")
    @classmethod
    def coerce_list(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return value
