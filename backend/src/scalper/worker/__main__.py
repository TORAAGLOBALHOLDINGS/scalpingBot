"""CLI entrypoint: ``python -m scalper.worker``."""

from __future__ import annotations

import asyncio
import sys

from scalper.worker.runtime import main

if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
