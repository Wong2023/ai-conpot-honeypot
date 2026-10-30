# Copyright (C) 2014 Johnny Vestergaard <jkv@unixcluster.dk>
# Copyright (C) 2026 MushMush Foundation
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

import asyncio
import threading

from conpot.core.attack_session import AttackSession


# one instance only
class SessionManager:
    def __init__(self):
        self._sessions = []
        self._sessions_lock = threading.RLock()
        self.log_queue = asyncio.Queue()
        self._loop = None

    def attach_event_loop(self, loop):
        """Bind the supervisor / test event loop used for thread-safe puts."""
        self._loop = loop

    def _find_sessions(
        self,
        protocol,
        source_ip,
        source_port=None,
        destination_ip=None,
        destination_port=None,
    ):
        """Identify a conversation by both endpoints, under the manager lock."""
        with self._sessions_lock:
            for session in self._sessions:
                if not session._ended and (
                    session.protocol,
                    session.source_ip,
                    session.source_port,
                    session.destination_ip,
                    session.destination_port,
                ) == (
                    protocol,
                    source_ip,
                    source_port,
                    destination_ip,
                    destination_port,
                ):
                    return session
        return None

    def get_session(
        self,
        protocol,
        source_ip,
        source_port,
        destination_ip=None,
        destination_port=None,
    ):
        with self._sessions_lock:
            session = self._find_sessions(
                protocol, source_ip, source_port, destination_ip, destination_port
            )
            if session is None:
                session = AttackSession(
                    protocol,
                    source_ip,
                    source_port,
                    destination_ip,
                    destination_port,
                    self.log_queue,
                    self._loop,
                )
                self._sessions.append(session)
            return session

    def delete_session(self, id):
        with self._sessions_lock:
            self._sessions[:] = [s for s in self._sessions if s.id != id]

    def purge_sessions(self):
        with self._sessions_lock:
            self._sessions = []
            self.log_queue = asyncio.Queue()
