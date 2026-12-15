from __future__ import annotations

import asyncio
import sys

from scalper.options.engine.runtime import main

sys.exit(asyncio.run(main()))
