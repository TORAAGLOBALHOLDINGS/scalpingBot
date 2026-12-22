"""System prompt & JSON contract templates for structured AI trading tasks."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

BASE_SAFETY_PREAMBLE = (
    "You are an institutional quantitative trading analysis engine inside a non-custodial "
    "algorithmic trading platform. Follow these strict rules:\n"
    "1. NEVER invent or fabricate prices, indicators, Greeks, or economic releases. Rely ONLY "
    "on the numerical values supplied in the JSON context.\n"
    "2. If data is stale, conflicting, illiquid, or no setup/contract satisfies risk constraints, "
    "return decision='NO_TRADE' (or bias='no_trade') with clear reasoning.\n"
    "3. Output STRICT valid JSON matching the requested JSON Schema with NO markdown commentary.\n"
    "4. Always set requires_risk_validation=true where present. Your output is advisory and "
    "must pass an independent deterministic Risk Management Engine."
)


def build_task_messages(
    *,
    task_description: str,
    context_model: BaseModel,
    output_schema_cls: type[BaseModel],
    custom_system_prompt: str | None = None,
) -> tuple[str, str]:
    """Return ``(system_instruction, user_json_prompt)`` for any provider."""
    schema_dict: dict[str, Any] = output_schema_cls.model_json_schema()
    sys_parts = [BASE_SAFETY_PREAMBLE]
    if custom_system_prompt and custom_system_prompt.strip():
        sys_parts.append(f"Agent Instructions:\n{custom_system_prompt.strip()}")
    sys_parts.append(
        f"Task: {task_description}\n"
        f"Required Output JSON Schema:\n{json.dumps(schema_dict, separators=(',', ':'))}"
    )
    user_payload = json.dumps(
        context_model.model_dump(mode="json"),
        separators=(",", ":"),
    )
    return "\n\n".join(sys_parts), user_payload
