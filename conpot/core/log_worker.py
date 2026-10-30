# Copyright (C) 2014 MushMush Foundation
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
import time

from datetime import datetime, timezone

import configparser

import conpot
from conpot.core.loggers.sqlite_log import SQLiteLogger
from conpot.core.loggers.hpfriends import HPFriendsLogger
from conpot.core.loggers.syslog import SysLogger
from conpot.core.loggers.taxii_log import TaxiiLogger
from conpot.core.loggers.json_log import JsonLogger
from .loggers.helpers import json_default

logger = logging.getLogger(__name__)


class LogWorker(object):
    def __init__(
        self, config, template, session_manager, public_ip, template_directory=None
    ):
        self.config = config
        self.log_queue = session_manager.log_queue
        self.session_manager = session_manager
        self.sqlite_logger = None
        self.json_logger = None
        self.friends_feeder = None
        self.syslog_client = None
        self.public_ip = public_ip
        self.taxii_logger = None
        self.template = template
        if template_directory:
            self.template_name = os.path.basename(os.path.normpath(template_directory))
        else:
            self.template_name = None
        try:
            self.sensorid = config.get("common", "sensorid")
        except (configparser.NoSectionError, configparser.NoOptionError):
            self.sensorid = "default"

        if config.getboolean("sqlite", "enabled"):
            self.sqlite_logger = SQLiteLogger()

        if config.getboolean("json", "enabled"):
            filename = config.get("json", "filename")
            self.json_logger = JsonLogger(filename)

        if config.getboolean("hpfriends", "enabled"):
            host = config.get("hpfriends", "host")
            port = config.getint("hpfriends", "port")
            ident = config.get("hpfriends", "ident")
            secret = config.get("hpfriends", "secret")
            channels = eval(config.get("hpfriends", "channels"))
            try:
                self.friends_feeder = HPFriendsLogger(
                    host, port, ident, secret, channels
                )
            except Exception as e:
                logger.exception(e)
                self.friends_feeder = None

        if config.getboolean("syslog", "enabled"):
            host = config.get("syslog", "host")
            port = config.getint("syslog", "port")
            facility = config.get("syslog", "facility")
            logdevice = config.get("syslog", "device")
            logsocket = config.get("syslog", "socket")
            self.syslog_client = SysLogger(host, port, facility, logdevice, logsocket)

        if config.getboolean("taxii", "enabled"):
            self.taxii_logger = TaxiiLogger(
                config, template, template_directory=template_directory
            )

        self.enabled = True
        self._stop = asyncio.Event()
        self._stop_marker = object()
        self._loop = None

    def _process_sessions(self):
        try:
            session_timeout = self.config.get("session", "timeout")
        except (configparser.NoSectionError, configparser.NoOptionError):
            session_timeout = 5
        with self.session_manager._sessions_lock:
            for session in list(self.session_manager._sessions):
                with session._data_lock:
                    sec_last_event = session._last_event_time.timestamp()
                    sec_now = datetime.now(timezone.utc).timestamp()
                    if sec_now - sec_last_event >= float(session_timeout):
                        logger.info("Session timed out: %s", session.id)
                        session.set_ended()
                        self.session_manager.delete_session(session.id)

    def _dispatch(self, event):
        if self.public_ip:
            event["public_ip"] = self.public_ip

        if self.friends_feeder:
            self.friends_feeder.log(json.dumps(event, default=json_default))

        if self.sqlite_logger:
            self.sqlite_logger.log(event)

        if self.syslog_client:
            self.syslog_client.log(event)

        if self.taxii_logger:
            self.taxii_logger.log(event)

        if self.json_logger:
            self.json_logger.log(event)

    async def start(self):
        """Consume through the stop marker, after protocol producers have exited."""
        self.enabled = True
        self._stop.clear()
        self._loop = asyncio.get_running_loop()
        # Persistent TCP clients occupy the protocol executor; logging must not
        # wait for one of those clients to disconnect before reaching disk.
        dispatcher = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="conpot-native-log"
        )
        try:
            while self.enabled:
                try:
                    event = await asyncio.wait_for(self.log_queue.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    self._process_sessions()
                    continue
                try:
                    if event is self._stop_marker:
                        break
                    event["sensorid"] = self.sensorid
                    event["template"] = self.template_name
                    event["conpot_version"] = conpot.__version__
                    await self._loop.run_in_executor(dispatcher, self._dispatch, event)
                finally:
                    self.log_queue.task_done()
        finally:
            self.enabled = False
            dispatcher.shutdown(wait=False, cancel_futures=True)

    def stop(self):
        # Call only after protocol producers finish; the marker follows final records.
        def enqueue_stop():
            if not self._stop.is_set():
                self._stop.set()
                self.log_queue.put_nowait(self._stop_marker)

        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        owner_loop = self._loop or self.session_manager._loop
        if (
            owner_loop is not None
            and owner_loop.is_running()
            and owner_loop is not current_loop
        ):
            owner_loop.call_soon_threadsafe(enqueue_stop)
        else:
            enqueue_stop()
