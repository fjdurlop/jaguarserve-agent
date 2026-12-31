"""What the model returns for one supplier sheet."""

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, field_validator

OTHER = "other"  # fits none of them. A word, because a small model does not learn to leave this field empty.

# Same names the catalog uses (ingest lowercases them).
Category = Literal[
    "centrifuge",
    "defibrillator",
    "ecg",
    "examination table",
    "hospital bed",
    "infusion pump",
    "microscope",
    "nebulizer",
    "oxygen concentrator",
    "patient monitor",
    "pulse oximeter",
    "spirometer",
    "sterilizer",
    "stretcher",
    "suction unit",
    "surgical light",
    "syringe pump",
    "ultrasound",
    "ventilator",
    "x-ray",
    "other",
]
CATEGORIES: tuple[str, ...] = tuple(c for c in get_args(Category) if c != OTHER)


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    value: str


class ProductSheet(BaseModel):
    """No defaults on purpose: every key is required, so a missing fact is an explicit null."""

    model_config = ConfigDict(extra="forbid")

    sku: str | None
    name: str | None
    manufacturer: str | None
    category: Category
    summary: str | None
    specs: list[Spec]

    @field_validator("category", mode="before")
    @classmethod
    def empty_is_other(cls, value):  # a person may leave it empty in a review file
        return OTHER if value is None else value


def response_format() -> dict:
    """Structured-output parameter for an OpenAI-compatible server."""
    return {
        "type": "json_schema",
        "json_schema": {"name": "product_sheet", "schema": ProductSheet.model_json_schema(), "strict": True},
    }
