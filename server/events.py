"""Server-Sent Events: the dashboard is told of every change to a call as it happens."""
import asyncio

from server.store import Store

KEEP_ALIVE = 15  # seconds of silence before a comment is sent, so nothing drops the connection
BACKLOG = 100  # events held for a reader that has fallen behind


async def stream(store: Store, *sessions: str):
    """One reader's events, of the calls of the sessions they may see. Saves come from worker threads and are handed to this event loop."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue(BACKLOG)

    def offer(data: str) -> None:
        if queue.full():
            queue.get_nowait()  # drop the oldest: each event is a whole call, so newer ones matter more
        queue.put_nowait(data)

    def listen(data: str) -> None:
        loop.call_soon_threadsafe(offer, data)

    for session in sessions:
        store.subscribe(listen, session)
    try:
        yield ": connected\n\n"
        while True:
            try:
                data = await asyncio.wait_for(queue.get(), KEEP_ALIVE)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
            else:
                yield f"event: call\ndata: {data}\n\n"
    finally:
        store.unsubscribe(listen)
