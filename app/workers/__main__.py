"""python -m app.workers : run the inbox consumer and the outbox dispatcher until Ctrl+C / SIGTERM."""
from __future__ import annotations

import asyncio
import logging
import signal

from app.db.session import close_pool, init_pool
from app.workers import inbox, outbox


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    await init_pool()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        await asyncio.gather(inbox.run_forever(stop), outbox.run_forever(stop))
    finally:
        await close_pool()
        logging.getLogger(__name__).info("workers stopped")


if __name__ == "__main__":
    asyncio.run(main())
