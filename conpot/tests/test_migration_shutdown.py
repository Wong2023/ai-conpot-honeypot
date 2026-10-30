"""Orderly shutdown must retain final threaded and UDP protocol events."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from configparser import ConfigParser
import json
import socket
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from conpot.cli import _stop_services
from conpot.core.attack_session import AttackSession
from conpot.core.log_worker import LogWorker
from conpot.core.loggers.json_log import JsonLogger
from conpot.core.session_manager import SessionManager
from conpot.utils.asyncio_serve import serve_tcp_sync_handler, serve_udp_datagram
from conpot.utils.greenlet import spawn_startable_task


def config():
    result = ConfigParser()
    result.read_dict(
        {
            "common": {"sensorid": "shutdown-test"},
            "session": {"timeout": "5"},
            **{
                name: {"enabled": "false"}
                for name in ("sqlite", "json", "hpfriends", "syslog", "taxii")
            },
        }
    )
    return result


def test_final_executor_events_reach_disk_before_log_worker_exits(tmp_path):
    async def check():
        manager = SessionManager()
        manager.attach_event_loop(asyncio.get_running_loop())
        worker = LogWorker(config(), {}, manager, None)
        path = tmp_path / "native.ndjson"
        worker.json_logger = JsonLogger(path)
        session = manager.get_session("s7comm", "192.0.2.1", 1234, "192.0.2.2", 102)

        class Producer:
            def __init__(self):
                self.stopped = asyncio.Event()

            async def start(self):
                await self.stopped.wait()

                def final_events():
                    for index in range(250):
                        session.log_event(event_type="CONNECTION_LOST", sequence=index)

                await asyncio.to_thread(final_events)

            def stop(self):
                self.stopped.set()

        producer = Producer()
        # Consumer first intentionally: shutdown order must not depend on the list.
        handles = [
            (worker, spawn_startable_task(worker)),
            (producer, spawn_startable_task(producer)),
        ]
        await asyncio.sleep(0)
        await asyncio.wait_for(_stop_services(handles), timeout=5)
        await asyncio.wait_for(manager.log_queue.join(), timeout=1)
        assert manager.log_queue.empty()
        events = [json.loads(line) for line in path.read_text().splitlines()]
        assert len(events) == 250
        assert {event["data"]["sequence"] for event in events} == set(range(250))
        assert all(event["event_type"] == "CONNECTION_LOST" for event in events)
        assert all(event["conpot_version"] == "1.0.0" for event in events)
        worker.json_logger.fileHandle.close()

    asyncio.run(check())


def test_event_from_another_async_loop_uses_the_supervisor_queue_loop():
    async def check():
        owner = asyncio.get_running_loop()
        observed = []

        class RecordingQueue(asyncio.Queue):
            def put_nowait(self, event):
                observed.append(asyncio.get_running_loop())
                return super().put_nowait(event)

        queue = RecordingQueue()
        session = AttackSession("test", "192.0.2.1", 1, "192.0.2.2", 2, queue, owner)

        async def other_loop():
            session.log_event(event_type="FINAL")

        await asyncio.to_thread(lambda: asyncio.run(other_loop()))
        event = await asyncio.wait_for(queue.get(), 1)
        assert event["event_type"] == "FINAL"
        assert observed == [owner]

    asyncio.run(check())


def test_tcp_shutdown_covers_accepted_handler_before_its_first_tick():
    async def check():
        stop, ready, gate = asyncio.Event(), asyncio.Event(), asyncio.Event()
        scheduled = asyncio.Event()
        observed = []

        class Handler:
            def handle(self, conn, address):
                conn.settimeout(0.5)
                try:
                    observed.append(conn.recv(1))
                except TimeoutError:
                    observed.append("timeout")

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


def test_udp_shutdown_waits_for_in_progress_async_handlers():
    async def check():
        stop, ready, entered, release = (asyncio.Event() for _ in range(4))
        completed = []

        class Handler:
            async def handle(self, data, address):
                entered.set()
                await release.wait()
                completed.append(data)

        handler = Handler()
        serving = asyncio.create_task(
            serve_udp_datagram(
                "127.0.0.1",
                0,
                handler,
                stop_event=stop,
                ready_event=ready,
            )
        )
        await asyncio.wait_for(ready.wait(), 1)
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender.setblocking(False)
        try:
            await asyncio.get_running_loop().sock_sendto(
                sender, b"final", ("127.0.0.1", handler.port)
            )
            await asyncio.wait_for(entered.wait(), 1)
            stop.set()
            await asyncio.sleep(0.05)
            assert not serving.done()
            release.set()
            await asyncio.wait_for(serving, 1)
            assert completed == [b"final"]
        finally:
            sender.close()
            release.set()

    asyncio.run(check())


def test_native_logging_is_not_starved_by_protocol_executor():
    async def check():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        occupied, release = threading.Event(), threading.Event()

        def client_handler():
            occupied.set()
            release.wait(3)

        producer = loop.run_in_executor(None, client_handler)
        manager = SessionManager()
        manager.attach_event_loop(loop)
        worker = LogWorker(config(), {}, manager, None)
        written = []
        worker._dispatch = written.append
        consuming = asyncio.create_task(worker.start())
        try:
            while not occupied.is_set():
                await asyncio.sleep(0.01)
            session = manager.get_session("s7comm", "192.0.2.1", 1234)
            session.log_event(event_type="READ_VAR")
            worker.stop()
            await asyncio.wait_for(consuming, 1)
            assert len(written) == 1
            assert written[0]["event_type"] == "READ_VAR"
        finally:
            release.set()
            await producer

    asyncio.run(check())


def test_shutdown_interrupts_a_handler_that_detaches_the_socket_descriptor():
    async def check():
        entered = threading.Event()
        stop, ready = asyncio.Event(), asyncio.Event()
        observed = []

        class Handler:
            def handle(self, conn, address):
                # SSL wrapping similarly detaches the original socket descriptor.
                with socket.socket(fileno=conn.detach()) as wrapped:
                    wrapped.settimeout(0.5)
                    entered.set()
                    try:
                        observed.append(wrapped.recv(1))
                    except TimeoutError:
                        observed.append("timeout")

        handler = Handler()
        serving = asyncio.create_task(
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
        assert await asyncio.to_thread(entered.wait, 1)
        stop.set()
        await asyncio.wait_for(serving, 2)
        writer.close()
        await writer.wait_closed()
        assert observed == [b""]

    asyncio.run(check())


def test_partial_service_startup_stops_already_started_protocols():
    from conpot.core import protocol_startup

    async def check():
        class Protocol:
            def __init__(self):
                self._ready = asyncio.Event()
                self.stopped = asyncio.Event()
                self.finished = asyncio.Event()

            async def start(self, host, port):
                self._ready.set()
                try:
                    await self.stopped.wait()
                finally:
                    self.finished.set()

            def stop(self):
                self.stopped.set()

        protocol = Protocol()
        with (
            patch.object(
                protocol_startup,
                "collect_protocols",
                return_value=[(protocol, "127.0.0.1", 0)],
            ),
            patch.object(
                protocol_startup,
                "create_log_worker",
                side_effect=RuntimeError("startup failed"),
            ),
        ):
            try:
                await protocol_startup.start_services(
                    "", "", None, None, {}, None, None
                )
            except RuntimeError as error:
                assert str(error) == "startup failed"
            else:
                raise AssertionError("Startup failure should be propagated")
        assert protocol.stopped.is_set()
        assert protocol.finished.is_set()

    asyncio.run(check())


def test_application_startup_failure_resets_template_emulators():
    from conpot import cli
    from conpot.protocols.modbus import ai_honeypot, slave

    databus = Mock()
    databus.initialize.side_effect = RuntimeError("invalid template")
    with (
        patch.object(cli.conpot_core, "get_sessionManager", return_value=Mock()),
        patch.object(cli.conpot_core, "get_databus", return_value=databus),
        patch.object(cli.conpot_core, "close_fs") as close_fs,
        patch.object(ai_honeypot, "stop_background_workers") as stop_workers,
        patch.object(slave, "stop_hmi_server") as stop_hmi,
    ):
        try:
            asyncio.run(cli._async_main(None, None, "", {}, ""))
        except RuntimeError as error:
            assert str(error) == "invalid template"
        else:
            raise AssertionError("Template failure should be propagated")
    databus.reset.assert_called_once_with()
    close_fs.assert_called_once_with()
    stop_workers.assert_called_once_with()
    stop_hmi.assert_called_once_with()
