# Copyright (C) 2013  Johnny Vestergaard <jkv@unixcluster.dk>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc.,
# 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

import time

import codecs
import socket
from struct import unpack
from conpot.protocols.s7comm.tpkt import TPKT
from conpot.protocols.s7comm.cotp import COTP as COTP_BASE_packet
from conpot.protocols.s7comm.cotp import COTP_ConnectionRequest
from conpot.protocols.s7comm.cotp import COTP_ConnectionConfirm
from conpot.protocols.s7comm.s7 import S7
from conpot.protocols.s7comm.s7_memory_map import S7MemoryMap
from conpot.protocols.modbus.ai_honeypot import trigger_session_summary
from conpot.core.unified_logger import log_ics_request
import conpot.core as conpot_core
from conpot.core.protocol_wrapper import conpot_protocol
from conpot.utils.asyncio_serve import serve_tcp_sync_handler

import asyncio
import logging

logger = logging.getLogger(__name__)


@conpot_protocol
class S7Server(object):
    def __init__(self, template, template_directory, args):
        self.timeout = 5
        self.ssl_lists = {}
        self.memory_map = S7MemoryMap()
        self.server = None

        for ssl in template.get("system_status_lists", []):
            ssl_id = ssl["id"]
            ssl_dict = {}
            self.ssl_lists[ssl_id] = ssl_dict
            for item in ssl.get("items", []):
                ssl_dict[item["id"]] = item.get("value", "")

        self.memory_map.load_config(template.get("memory_areas", []))

        logger.debug("Conpot debug info: S7 SSL/SZL: {0}".format(self.ssl_lists))
        logger.info("Conpot S7Comm initialized")

    @staticmethod
    def _recv_exact(sock, size):
        chunks = bytearray()
        while len(chunks) < size:
            chunk = sock.recv(size - len(chunks))
            if not chunk:
                if chunks:
                    raise ValueError("truncated S7 frame")
                return b""
            chunks.extend(chunk)
        return bytes(chunks)

    @classmethod
    def _recv_frame(cls, sock):
        header = cls._recv_exact(sock, 4)
        if not header:
            return b""
        version, reserved, length = unpack("!BBH", header)
        if version != 3 or reserved != 0 or length < 7:
            raise ValueError("invalid TPKT header")
        body = cls._recv_exact(sock, length - 4)
        if not body:
            raise ValueError("truncated TPKT body")
        return header + body

    def handle(self, sock, address):
        sock.settimeout(self.timeout)
        destination = sock.getsockname()
        session = conpot_core.get_session(
            "s7comm",
            address[0],
            address[1],
            destination[0],
            destination[1],
        )
        started = time.monotonic()
        context = {
            "session_id": str(session.id),
            "src_ip": address[0],
            "src_port": address[1],
            "dst_ip": destination[0],
            "dst_port": destination[1],
            "protocol": "s7comm",
        }
        connected = negotiated = False
        logger.info("New S7 connection from %s:%s (%s)", *address, session.id)
        session.log_event(event_type="NEW_CONNECTION")
        try:
            while True:
                data = self._recv_frame(sock)
                if not data:
                    break
                cotp = COTP_BASE_packet().parse(TPKT().parse(data).payload)
                if cotp.tpdu_type == 0xE0 and not connected:
                    request = COTP_ConnectionRequest().dissect(cotp.payload)
                    confirm = COTP_ConnectionConfirm(
                        request.src_ref,
                        request.dst_ref,
                        0,
                        request.src_tsap,
                        request.dst_tsap,
                        0x0A,
                    ).assemble()
                    response = TPKT(3, COTP_BASE_packet(0xD0, 0, confirm).pack()).pack()
                    connected = True
                elif cotp.tpdu_type == 0xF0 and connected:
                    packet = S7(
                        memory_map=self.memory_map, ssl_lists=self.ssl_lists
                    ).parse(cotp.trailer)
                    if packet.pdu_type == 1 and packet.param == 0xF0:
                        parameters, payload, response_type, result = (
                            packet.parameters,
                            b"",
                            3,
                            0,
                        )
                        negotiated = True
                    elif negotiated:
                        try:
                            parameters, payload = packet.handle(
                                address[0],
                                session=session,
                                session_context=context,
                            )
                            response_type = (
                                3 if packet.param in (4, 5, 0x28, 0x29) else 7
                            )
                            result = 0
                        except Exception as error:
                            logger.warning(
                                "S7 request rejected (%s): %s", session.id, error
                            )
                            parameters, payload, response_type, result = (
                                b"",
                                b"",
                                3,
                                0x8104,
                            )
                            log_ics_request(
                                **{
                                    key: context[key]
                                    for key in (
                                        "session_id",
                                        "src_ip",
                                        "src_port",
                                        "dst_ip",
                                        "dst_port",
                                    )
                                },
                                protocol="s7comm",
                                unit_id=1,
                                function_code=packet.param,
                                request_type="ERROR",
                                raw_pdu_hex=data.hex(),
                                extra={
                                    "error": str(error),
                                    "is_error": True,
                                    "result_info": result,
                                },
                            )
                    else:
                        raise ValueError("S7 request before negotiation")
                    s7_response = S7(
                        response_type, 0, packet.request_id, result, parameters, payload
                    ).pack()
                    response = TPKT(
                        3, COTP_BASE_packet(0xF0, 0x80, s7_response).pack()
                    ).pack()
                else:
                    raise ValueError("unexpected COTP TPDU")
                sock.sendall(response)
                session.log_event(request=data.hex(), response=response.hex())
        except (socket.timeout, OSError):
            logger.debug("S7 connection ended: %s (%s)", address, session.id)
        except Exception as error:
            session.log_event(error=str(error))
            logger.warning(
                "Invalid S7 connection from %s (%s): %s", address, session.id, error
            )
        finally:
            session.log_event(event_type="CONNECTION_LOST")
            trigger_session_summary(
                context,
                reason="session_closed",
                duration_sec=time.monotonic() - started,
            )

    async def start(self, host, port):
        self.host = host
        self.port = port
        self._stop = asyncio.Event()
        self._ready = asyncio.Event()
        logger.info("S7Comm server started on: {0}".format((host, port)))
        await serve_tcp_sync_handler(
            host,
            port,
            self,
            stop_event=self._stop,
            ready_event=self._ready,
            name="S7Server",
        )

    def stop(self):
        if hasattr(self, "_stop"):
            self._stop.set()
