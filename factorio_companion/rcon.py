from __future__ import annotations

import socket
import struct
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

    def execute(self, command: str) -> str:
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
            sock.settimeout(self.timeout)
            self._authenticate(sock)
            request_id = self._request_id()
            sock.sendall(encode_packet(RconPacket(request_id, SERVERDATA_EXECCOMMAND, command)))
            packets = [decode_packet(sock)]
            sock.settimeout(self.response_idle_timeout)
            while True:
                try:
                    packets.append(decode_packet(sock))
                except (socket.timeout, TimeoutError):
                    break
                except RconError as exc:
                    if "connection closed while reading" in str(exc):
                        break
                    raise
            bodies: list[str] = []
            for response in packets:
                if response.request_id not in {request_id, 0}:
                    raise RconError(f"unexpected response id {response.request_id} for command id {request_id}")
                bodies.append(response.body)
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
