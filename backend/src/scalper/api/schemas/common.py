"""Shared API field types."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from pydantic import PlainSerializer

from scalper.core.money import plain

# Monetary/quantity values are serialized as fixed-point strings (never floats, never "1E-8").
DecimalStr = Annotated[Decimal, PlainSerializer(plain, return_type=str, when_used="json")]
