"""Modular AI Trading Agent layer: compact context builder, deterministic risk validator,
5-agent event-driven orchestrator, and 3-mode Trade Approval Gateway.
"""

from scalper.agents.approval_gateway import ApprovalExecutionResult, TradeApprovalGateway
from scalper.agents.context_builder import (
    MarketContextBuilder,
    MarketDataUnavailableError,
    aggregate_candles,
)
from scalper.agents.orchestrator import (
    AGENT_TYPES,
    OPERATING_MODES,
    AgentOrchestrator,
    AgentRunOutcome,
)
from scalper.agents.risk_validator import (
    AgentRiskAssessment,
    AgentTradeRiskValidator,
    GoldAgentRiskProfile,
)

__all__ = [
    "AGENT_TYPES",
    "OPERATING_MODES",
    "AgentOrchestrator",
    "AgentRiskAssessment",
    "AgentRunOutcome",
    "AgentTradeRiskValidator",
    "ApprovalExecutionResult",
    "GoldAgentRiskProfile",
    "MarketContextBuilder",
    "MarketDataUnavailableError",
    "TradeApprovalGateway",
    "aggregate_candles",
]
