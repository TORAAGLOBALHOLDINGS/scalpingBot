"""Import every model so ``Base.metadata`` is complete (used by Alembic)."""

from scalper.db.base import Base
from scalper.db.models.ai_agents import (
    AIAgent,
    AIAgentRun,
    AIAgentVersion,
    AIProviderCredential,
    AIProviderSetting,
    AITradeDecision,
    AITradeReview,
    AIUsageRecord,
    TradeJournalEntry,
)
from scalper.db.models.bots import Bot, BotConfig, KillSwitch, Strategy
from scalper.db.models.exchange import ApiCredential, ExchangeAccount, ExchangeBalanceSnapshot
from scalper.db.models.identity import AuditLog, EmailToken, User, UserSession
from scalper.db.models.market import Candle, DataGap, MarketTrade, OrderbookSnapshot
from scalper.db.models.research import BackgroundJob, BacktestRun, BacktestTrade, PaperSession
from scalper.db.models.signals import AIPrediction, ModelVersion, RiskEvent, StrategySignal
from scalper.db.models.studio import (
    StudioDataset,
    StudioDeployment,
    StudioExperiment,
    StudioFeatureSet,
    StudioGenAIConversation,
    StudioMonitoringAlertConfig,
    StudioProject,
    StudioRegisteredModel,
    StudioStrategy,
)
from scalper.db.models.trading import (
    Order,
    OrderEvent,
    OrderFill,
    Position,
    Trade,
    TradePerformance,
)

__all__ = [
    "AIAgent",
    "AIAgentRun",
    "AIAgentVersion",
    "AIPrediction",
    "AIProviderCredential",
    "AIProviderSetting",
    "AITradeDecision",
    "AITradeReview",
    "AIUsageRecord",
    "ApiCredential",
    "AuditLog",
    "BackgroundJob",
    "BacktestRun",
    "BacktestTrade",
    "Base",
    "Bot",
    "BotConfig",
    "Candle",
    "DataGap",
    "EmailToken",
    "ExchangeAccount",
    "ExchangeBalanceSnapshot",
    "KillSwitch",
    "MarketTrade",
    "ModelVersion",
    "Order",
    "OrderEvent",
    "OrderFill",
    "OrderbookSnapshot",
    "PaperSession",
    "Position",
    "RiskEvent",
    "Strategy",
    "StrategySignal",
    "StudioDataset",
    "StudioDeployment",
    "StudioExperiment",
    "StudioFeatureSet",
    "StudioGenAIConversation",
    "StudioMonitoringAlertConfig",
    "StudioProject",
    "StudioRegisteredModel",
    "StudioStrategy",
    "Trade",
    "TradeJournalEntry",
    "TradePerformance",
    "User",
    "UserSession",
]
