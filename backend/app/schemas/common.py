"""Shared response types. Money and quantities are serialised as exact decimal STRINGS
("73400.00", "41.5") so no client ever sees a binary-float approximation."""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, Generic, TypeVar

from pydantic import BaseModel, PlainSerializer

from app.utils.money import format_money, format_quantity

MoneyStr = Annotated[Decimal, PlainSerializer(format_money, return_type=str)]
QuantityStr = Annotated[Decimal, PlainSerializer(format_quantity, return_type=str)]

T = TypeVar("T")


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
