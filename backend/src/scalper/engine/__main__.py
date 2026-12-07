import asyncio
import sys

from scalper.engine.runtime import main

sys.exit(asyncio.run(main()))
