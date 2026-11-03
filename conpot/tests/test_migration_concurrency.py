"""Regressions for executor-thread sessions and bounded socket shutdown."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
import socket
import sys
import time
from unittest.mock import patch

import pytest
from conpot.core.session_manager import SessionManager
from conpot.core.attack_session import AttackSession
from conpot.utils.asyncio_serve import serve_tcp_sync_handler


def test_same_ip_connections_have_distinct_endpoints_and_ids():
    manager = SessionManager()

    def connect(port):
        return manager.get_session("modbus", "192.0.2.1", port, "192.0.2.2", 502)

    with ThreadPoolExecutor(max_workers=16) as pool:
        sessions = list(pool.map(connect, range(10000, 10100)))
    assert len({s.id for s in sessions}) == 100
    assert {s.source_port for s in sessions} == set(range(10000, 10100))
    with ThreadPoolExecutor(max_workers=16) as pool:
        repeated = list(pool.map(connect, [10000] * 100))
    assert all(s is sessions[0] for s in repeated)
    sessions[0].set_ended()
    assert connect(10000).id != sessions[0].id


def test_concurrent_events_are_not_overwritten():
    class Queue:
        def __init__(self):
            self.events = []

        def put(self, event):
            self.events.append(event)

    queue = Queue()
    session = AttackSession("modbus", "192.0.2.1", 10000, "192.0.2.2", 502, queue)
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda n: session.add_event({"sequence": n}), range(1000)))
    assert len(session.data) == len(queue.events) == 1000
    assert {e["data"]["sequence"] for e in queue.events} == set(range(1000))


def test_shutdown_unblocks_executor_connection():
    async def check():
        entered, exited = threading.Event(), threading.Event()

        class Handler:
            def handle(self, sock, peer):
                entered.set()
                try:
                    sock.recv(1)
                finally:
                    exited.set()

        handler = Handler()
        stop, ready = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(
            serve_tcp_sync_handler(
                "127.0.0.1", 0, handler, stop_event=stop, ready_event=ready
            )
        )
        await asyncio.wait_for(ready.wait(), 2)
        reader, writer = await asyncio.open_connection("127.0.0.1", handler.port)
        assert await asyncio.to_thread(entered.wait, 2)
        stop.set()
        await asyncio.wait_for(task, 3)
        assert exited.is_set()
        writer.close()
        await writer.wait_closed()

    asyncio.run(check())


def test_tcp_shutdown_covers_accepted_handler_before_its_first_tick():
    async def check():
        stop, ready, gate = asyncio.Event(), asyncio.Event(), asyncio.Event()
        scheduled = asyncio.Event()
        observed = []

        class Handler:
            def handle(self, conn, address):
                # Winsock reports WSAESHUTDOWN for a blocking recv; its timeout
                # readiness poll need not report a locally shut-down socket.
                conn.settimeout(None if sys.platform == "win32" else 0.5)
                try:
                    observed.append(conn.recv(1))
                except OSError as exc:
                    if getattr(exc, "winerror", None) == 10058:
                        observed.append(b"")
                    else:
                        raise

        handler = Handler()
        original_create_task = asyncio.create_task

        def delayed_create_task(coroutine, *args, **kwargs):
            if coroutine.cr_code.co_name == "_run_handler":

                async def delayed():
                    scheduled.set()
                    await gate.wait()
                    return await coroutine

                return original_create_task(delayed(), *args, **kwargs)
            return original_create_task(coroutine, *args, **kwargs)

        with patch.object(asyncio, "create_task", side_effect=delayed_create_task):
            serving = original_create_task(
                serve_tcp_sync_handler(
                    "127.0.0.1",
                    0,
                    handler,
                    stop_event=stop,
                    ready_event=ready,
                )
            )
            await asyncio.wait_for(ready.wait(), 1)
            reader, writer = await asyncio.open_connection("127.0.0.1", handler.port)
            await asyncio.wait_for(scheduled.wait(), 1)
            stop.set()
            # Give shutdown a turn while the accepted connection's handler is gated.
            await asyncio.sleep(0.05)
            gate.set()
            await asyncio.wait_for(serving, 2)
            writer.close()
            await writer.wait_closed()
        assert observed == [b""]

    asyncio.run(check())


@pytest.mark.parametrize("connect_delay, pause_delay", [(0.1, 0.02), (0.49, 0.45)])
def test_accept_retains_connected_client_across_event_loop_pause(
    connect_delay, pause_delay
):
    """A real accepted socket must survive readiness racing a former 500ms poll."""

    async def check():
        handled = []
        result = []
        finished = threading.Event()

        class Handler:
            def handle(self, conn, address):
                handled.append(address[1])
                conn.settimeout(2)
                assert conn.recv(1) == b"Q"
                conn.sendall(b"K")

        handler = Handler()
        stop, ready = asyncio.Event(), asyncio.Event()
        serving = asyncio.create_task(
            serve_tcp_sync_handler(
                "127.0.0.1", 0, handler, stop_event=stop, ready_event=ready
            )
        )
        await asyncio.wait_for(ready.wait(), 2)

        def client():
            time.sleep(connect_delay)
            try:
                with socket.create_connection(("127.0.0.1", handler.port), 2) as conn:
                    port = conn.getsockname()[1]
                    conn.sendall(b"Q")
                    result.append((port, conn.recv(1)))
            except Exception as exc:
                result.append(exc)
            finally:
                finished.set()

        thread = threading.Thread(target=client)
        thread.start()
        try:
            await asyncio.sleep(pause_delay)
            # Network readiness can accumulate while the loop is paused, as during
            # stop-the-world GC. The independent client is not paused with the loop.
            time.sleep(0.65)
            assert await asyncio.to_thread(finished.wait, 3)
            assert len(result) == 1 and isinstance(result[0], tuple), result
            assert result[0][1] == b"K"
            assert handled == [result[0][0]]
        finally:
            stop.set()
            await asyncio.wait_for(serving, 2)
            thread.join(2)
        assert not thread.is_alive()

    asyncio.run(check())


def test_shutdown_cancels_idle_accept_without_polling_deadline():
    async def check():
        class Handler:
            def handle(self, conn, address):
                raise AssertionError("idle server must not invoke a handler")

        stop, ready = asyncio.Event(), asyncio.Event()
        serving = asyncio.create_task(
            serve_tcp_sync_handler(
                "127.0.0.1", 0, Handler(), stop_event=stop, ready_event=ready
            )
        )
        await asyncio.wait_for(ready.wait(), 2)
        await asyncio.sleep(0.02)
        stop.set()
        await asyncio.wait_for(serving, 1)
        assert serving.done()

    asyncio.run(check())
