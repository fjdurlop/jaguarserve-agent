"""What the model returns for one supplier sheet."""

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict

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
]
CATEGORIES: tuple[str, ...] = get_args(Category)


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
    category: Category | None
    summary: str | None
    specs: list[Spec]


def response_format() -> dict:
    """Structured-output parameter for an OpenAI-compatible server."""
    return {
        "type": "json_schema",
        "json_schema": {"name": "product_sheet", "schema": ProductSheet.model_json_schema(), "strict": True},
    }
