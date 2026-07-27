import struct
import socket
import unittest
from unittest.mock import patch

from factorio_companion.rcon import (
    RconClient,
    RconPacket,
    SERVERDATA_AUTH_RESPONSE,
    SERVERDATA_RESPONSE_VALUE,
    decode_packet,
    encode_packet,
)


class FakeSocket:
    def __init__(self, data: bytes):
        self.data = bytearray(data)

    def recv(self, byte_count: int) -> bytes:
        chunk = bytes(self.data[:byte_count])
        del self.data[:byte_count]
        return chunk


class ConnectionSocket(FakeSocket):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.sent = []
        self.timeout = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, byte_count):
        if not self.data:
            raise socket.timeout()
        return super().recv(byte_count)


class RconTests(unittest.TestCase):
    def test_packet_encoding_uses_source_rcon_wire_format(self):
        packet = RconPacket(5, 2, "/fcbridge {}")
        encoded = encode_packet(packet)
        length = struct.unpack("<i", encoded[:4])[0]
        self.assertEqual(length, len(encoded) - 4)
        self.assertTrue(encoded.endswith(b"\x00\x00"))

    def test_packet_round_trip_decode(self):
        packet = RconPacket(9, 0, '{"ok":true}')
        decoded = decode_packet(FakeSocket(encode_packet(packet)))
        self.assertEqual(decoded, packet)

    def test_client_joins_fragmented_multi_packet_response(self):
        wire = b"".join(
            [
                encode_packet(RconPacket(1, SERVERDATA_AUTH_RESPONSE, "")),
                encode_packet(RconPacket(2, SERVERDATA_RESPONSE_VALUE, '{"ok":')),
                encode_packet(RconPacket(2, SERVERDATA_RESPONSE_VALUE, "true}")),
            ]
        )
        connection = ConnectionSocket(wire)
        with patch("factorio_companion.rcon.socket.create_connection", return_value=connection):
            result = RconClient("localhost", 27015, "pw", response_idle_timeout=0.001).execute("/fcbridge {}")
        self.assertEqual(result, '{"ok":true}')
        self.assertEqual(len(connection.sent), 2)


if __name__ == "__main__":
    unittest.main()
