from __future__ import annotations

import socket
import struct
import threading
import time
from dataclasses import dataclass


SERVERDATA_RESPONSE_VALUE = 0
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_AUTH = 3


class RconError(RuntimeError):
    pass


@dataclass(frozen=True)
class RconPacket:
    request_id: int
    packet_type: int
    body: str


def encode_packet(packet: RconPacket) -> bytes:
    body = packet.body.encode("utf-8")
    payload = struct.pack("<ii", packet.request_id, packet.packet_type) + body + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


def decode_packet(sock: socket.socket) -> RconPacket:
    length_bytes = _recv_exact(sock, 4)
    (length,) = struct.unpack("<i", length_bytes)
    if length < 10:
        raise RconError(f"invalid packet length: {length}")
    payload = _recv_exact(sock, length)
    request_id, packet_type = struct.unpack("<ii", payload[:8])
    body = payload[8:-2].decode("utf-8", errors="replace")
    return RconPacket(request_id=request_id, packet_type=packet_type, body=body)


def _recv_exact(sock: socket.socket, byte_count: int) -> bytes:
    chunks: list[bytes] = []
    remaining = byte_count
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise RconError("connection closed while reading RCON packet")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class RconClient:
    def __init__(
        self,
        host: str,
        port: int,
        password: str,
        timeout: float = 10.0,
        response_idle_timeout: float = 0.1,
    ):
        self.host = host
        self.port = port
        self.password = password
        self.timeout = timeout
        self.response_idle_timeout = response_idle_timeout
        self._next_request_id = 1
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()

    def execute(self, command: str) -> str:
        with self._lock:
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    sock = self._connected_socket()
                    request_id = self._request_id()
                    sock.sendall(
                        encode_packet(
                            RconPacket(
                                request_id,
                                SERVERDATA_EXECCOMMAND,
                                command,
                            )
                        )
                    )
                    return self._read_response(sock, request_id)
                except (OSError, RconError, socket.timeout) as exc:
                    last_error = exc
                    self._disconnect()
                    if attempt < 2:
                        time.sleep(0.05 * (attempt + 1))
            assert last_error is not None
            raise last_error

    def close(self) -> None:
        with self._lock:
            self._disconnect()

    def __enter__(self) -> "RconClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        self._disconnect()

    def _connected_socket(self) -> socket.socket:
        if self._socket is not None:
            self._socket.settimeout(self.timeout)
            return self._socket
        sock = socket.create_connection(
            (self.host, self.port),
            timeout=self.timeout,
        )
        try:
            sock.settimeout(self.timeout)
            self._authenticate(sock)
        except Exception:
            sock.close()
            raise
        self._socket = sock
        return sock

    def _disconnect(self) -> None:
        sock = self._socket
        self._socket = None
        if sock is None:
            return
        close = getattr(sock, "close", None)
        if callable(close):
            close()

    def _read_response(
        self,
        sock: socket.socket,
        request_id: int,
    ) -> str:
        bodies: list[str] = []
        received = False
        sock.settimeout(self.timeout)
        while True:
            try:
                response = decode_packet(sock)
            except (socket.timeout, TimeoutError):
                if received:
                    break
                raise
            except RconError as exc:
                if received and "connection closed while reading" in str(exc):
                    self._disconnect()
                    break
                raise
            if response.request_id in {request_id, 0}:
                bodies.append(response.body)
                received = True
                sock.settimeout(self.response_idle_timeout)
                continue
            if response.request_id < request_id:
                continue
            raise RconError(
                f"unexpected response id {response.request_id} "
                f"for command id {request_id}"
            )
        return "".join(bodies)

    def _authenticate(self, sock: socket.socket) -> None:
        request_id = self._request_id()
        sock.sendall(encode_packet(RconPacket(request_id, SERVERDATA_AUTH, self.password)))
        for _ in range(2):
            packet = decode_packet(sock)
            if packet.packet_type == SERVERDATA_AUTH_RESPONSE:
                if packet.request_id == -1:
                    raise RconError("RCON authentication failed")
                if packet.request_id == request_id:
                    return
        raise RconError("RCON authentication response was not received")

    def _request_id(self) -> int:
        request_id = self._next_request_id
        self._next_request_id += 1
        return request_id
