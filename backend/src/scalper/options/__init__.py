"""Options Trading domain (strictly separated from the scalping environment).

Boundary rules (enforced by ``tests/unit/test_options_domain_boundary.py``):

* ``scalper.options`` MUST NOT import the scalping trading stack
  (``scalper.strategies``, ``scalper.risk``, ``scalper.execution``, ``scalper.paper``,
  ``scalper.engine``, ``scalper.backtest``, ``scalper.exchanges``, ``scalper.instruments``,
  ``scalper.ml``, ``scalper.studio``, ``scalper.marketdata``).
* The scalping stack MUST NOT import ``scalper.options``.
* Shared infrastructure only: ``scalper.core``, ``scalper.db.base``, ``scalper.db.models.identity``
  (users / audit), ``scalper.security.crypto`` and ``scalper.api.deps`` (auth, CSRF, rate limits).

The options domain owns its own tables (``options_*``), Redis namespace (``options:*``),
kill switch, risk profiles, paper balances, and live-trading flag
(``SCALPER_OPTIONS_LIVE_TRADING_ENABLED``).
"""
