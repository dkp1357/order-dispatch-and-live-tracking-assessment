import asyncio
import logging
import os
import signal
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from backend.core.config import get_settings
from backend.db.session import AsyncSessionLocal, create_redis_client
from backend.modules.dispatch.service import (
    dispatch_order,
    expire_timed_out_offers,
    sweep_stale_riders,
)
from backend.modules.orders.service import enqueue_dispatch

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("tomato.dispatch.worker")


async def ensure_consumer_group(redis: Redis, stream: str, group: str) -> None:
    try:
        await redis.xgroup_create(name=stream, groupname=group, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def process_message(
    redis: Redis, stream: str, group: str, msg_id: str, fields: dict[str, str]
) -> None:
    order_id_raw = fields.get("order_id")
    if not order_id_raw:
        await redis.xack(stream, group, msg_id)
        return

    try:
        order_id = UUID(order_id_raw)
    except ValueError:
        await redis.xack(stream, group, msg_id)
        return

    try:
        async with AsyncSessionLocal() as db:
            offered = await dispatch_order(db, redis, order_id)
        await redis.xack(stream, group, msg_id)
        if not offered:
            # Schedule a gentle retry only if order is still waiting unassigned
            settings = get_settings()
            async with AsyncSessionLocal() as db:
                from backend.db.models import Order, OrderStatus

                order = await db.get(Order, order_id)
                if order and order.status == OrderStatus.READY.value and order.rider_id is None:
                    await asyncio.sleep(settings.dispatch_requeue_delay_seconds)
                    await enqueue_dispatch(redis, order_id, reason="retry_no_rider")
    except Exception:
        logger.exception("Error processing dispatch message %s for order %s", msg_id, order_id)


async def consume_loop(redis: Redis, stop_event: asyncio.Event) -> None:
    settings = get_settings()
    stream = settings.dispatch_stream_name
    group = settings.dispatch_consumer_group
    consumer_name = f"worker-{os.getpid()}"
    await ensure_consumer_group(redis, stream, group)

    logger.info("Dispatch consumer started (%s reading %s/%s)", consumer_name, stream, group)
    while not stop_event.is_set():
        try:
            messages = await redis.xreadgroup(
                groupname=group,
                consumername=consumer_name,
                streams={stream: ">"},
                count=20,
                block=1000,
            )
            for _stream_name, entries in messages:
                for msg_id, fields in entries:
                    await process_message(redis, stream, group, msg_id, fields)
        except Exception:
            logger.exception("Error in dispatch consume loop")
            await asyncio.sleep(1.0)


async def timeout_sweeper_loop(redis: Redis, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            async with AsyncSessionLocal() as db:
                count = await expire_timed_out_offers(db, redis)
                if count:
                    logger.info("Expired %d timed-out dispatch offer(s)", count)
        except Exception:
            logger.exception("Error in offer timeout sweeper")
        await asyncio.sleep(1.0)


async def stale_rider_sweeper_loop(redis: Redis, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            async with AsyncSessionLocal() as db:
                await sweep_stale_riders(db, redis)
        except Exception:
            logger.exception("Error in stale rider sweeper")
        await asyncio.sleep(5.0)


async def pel_recovery_loop(redis: Redis, stop_event: asyncio.Event) -> None:
    settings = get_settings()
    stream = settings.dispatch_stream_name
    group = settings.dispatch_consumer_group
    consumer_name = f"worker-{os.getpid()}"
    while not stop_event.is_set():
        await asyncio.sleep(10.0)
        try:
            _next_id, entries, _deleted = await redis.xautoclaim(
                name=stream,
                groupname=group,
                consumername=consumer_name,
                min_idle_time=15000,
                start_id="0-0",
                count=20,
            )
            for msg_id, fields in entries:
                await process_message(redis, stream, group, msg_id, fields)
        except Exception:
            logger.exception("Error in PEL recovery loop")


async def run_worker() -> None:
    redis = create_redis_client()
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    tasks = [
        asyncio.create_task(consume_loop(redis, stop_event)),
        asyncio.create_task(timeout_sweeper_loop(redis, stop_event)),
        asyncio.create_task(stale_rider_sweeper_loop(redis, stop_event)),
        asyncio.create_task(pel_recovery_loop(redis, stop_event)),
    ]
    await stop_event.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await redis.aclose()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
