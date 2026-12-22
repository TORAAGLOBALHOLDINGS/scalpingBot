"""Provider-agnostic LLM integration layer (OpenAI, Google Gemini, encrypted vault & budgets).

Security & Execution Invariants:
* Located outside both ``scalper.options`` and ``SCALPING_PACKAGES`` so domain boundaries remain
  strictly isolated.
* Plaintext provider API keys are sealed via ``KeyRing`` (AES-256-GCM) and never logged,
  returned in HTTP responses, or placed inside prompts.
* Provider failures or malformed outputs NEVER synthesize trading signals.
"""

from scalper.ai_providers.base import (
    AIProvider,
    AIProviderAuthError,
    AIProviderBudgetExceededError,
    AIProviderError,
    AIProviderMalformedOutputError,
    AIProviderNotConfiguredError,
    AIProviderRateLimitError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    ProviderCallResult,
)
from scalper.ai_providers.gemini_provider import GeminiProvider
from scalper.ai_providers.openai_provider import OpenAIProvider
from scalper.ai_providers.schemas import (
    SUPPORTED_PROVIDERS,
    ConnectionResult,
    DecisionAction,
    EntryOrderProposal,
    MarketAnalysisOutput,
    MarketContext,
    MarketRegimeLabel,
    ModelInfo,
    OptionsContext,
    OptionsContractCandidateContext,
    OptionsDecisionOutput,
    OptionsExitConditions,
    TokenUsage,
    TradeContext,
    TradeDecisionOutput,
    TradeReviewContext,
    TradeReviewOutput,
)
from scalper.ai_providers.service import AIProviderService, mask_api_key

__all__ = [
    "SUPPORTED_PROVIDERS",
    "AIProvider",
    "AIProviderAuthError",
    "AIProviderBudgetExceededError",
    "AIProviderError",
    "AIProviderMalformedOutputError",
    "AIProviderNotConfiguredError",
    "AIProviderRateLimitError",
    "AIProviderService",
    "AIProviderTimeoutError",
    "AIProviderUnavailableError",
    "ConnectionResult",
    "DecisionAction",
    "EntryOrderProposal",
    "GeminiProvider",
    "MarketAnalysisOutput",
    "MarketContext",
    "MarketRegimeLabel",
    "ModelInfo",
    "OpenAIProvider",
    "OptionsContext",
    "OptionsContractCandidateContext",
    "OptionsDecisionOutput",
    "OptionsExitConditions",
    "ProviderCallResult",
    "TokenUsage",
    "TradeContext",
    "TradeDecisionOutput",
    "TradeReviewContext",
    "TradeReviewOutput",
    "mask_api_key",
]
