"""Custom binary protocol for file transfer over TCP."""

import binascii
import struct
import socket
from dataclasses import dataclass, field

# Message types
MSG_HELLO = 0x01
MSG_HELLO_ACK = 0x02
MSG_LIST_REQ = 0x03
MSG_LIST_RES = 0x04
MSG_DOWNLOAD_REQ = 0x05
MSG_METADATA = 0x06
MSG_DATA = 0x07
MSG_DATA_ACK = 0x08
MSG_DONE = 0x09
MSG_ERROR = 0x0A
MSG_BYE = 0x0B

# Flags
FLAG_IS_FOLDER = 0x01
FLAG_MORE_FILES = 0x02
FLAG_COMPRESSED = 0x04

# Constants
HEADER_SIZE = 12
CHUNK_SIZE = 4096
MAX_PAYLOAD = 65535

VERSION = "FileTransfer/1.0"


class ChecksumError(Exception):
    """Raised when CRC32 checksum validation fails."""
    pass


@dataclass
class Packet:
    """Represents a single protocol packet."""

    type: int
    flags: int = 0
    seq_num: int = 0
    payload: bytes = field(default_factory=bytes)

    def serialize(self) -> bytes:
        """Serialize packet to bytes with header and payload."""
        checksum = binascii.crc32(self.payload) & 0xFFFFFFFF
        header = struct.pack(">BBHI", self.type, self.flags, self.seq_num, len(self.payload))
        return header + struct.pack(">I", checksum) + self.payload

    @staticmethod
    def from_bytes(data: bytes) -> "Packet":
        """Parse raw bytes into a Packet, validating checksum."""
        if len(data) < HEADER_SIZE:
            raise ValueError("Data too short for header")
        msg_type, flags, seq_num, payload_len = struct.unpack(">BBHI", data[:8])
        checksum = struct.unpack(">I", data[8:12])[0]
        payload = data[12:12 + payload_len]
        if len(payload) != payload_len:
            raise ValueError("Incomplete payload")
        actual = binascii.crc32(payload) & 0xFFFFFFFF
        if actual != checksum:
            raise ChecksumError(f"CRC32 mismatch: expected {checksum:#010x}, got {actual:#010x}")
        return Packet(type=msg_type, flags=flags, seq_num=seq_num, payload=payload)


def send_packet(sock: socket.socket, packet: Packet) -> None:
    """Serialize and send a packet over the socket."""
    sock.sendall(packet.serialize())


def recv_packet(sock: socket.socket) -> Packet:
    """Receive exactly one packet from the socket."""
    header = _recv_exact(sock, HEADER_SIZE)
    _type, _flags, _seq, payload_len = struct.unpack(">BBHI", header[:8])
    checksum = struct.unpack(">I", header[8:12])[0]
    payload = _recv_exact(sock, payload_len) if payload_len > 0 else b""
    actual = binascii.crc32(payload) & 0xFFFFFFFF
    if actual != checksum:
        raise ChecksumError(f"CRC32 mismatch: expected {checksum:#010x}, got {actual:#010x}")
    return Packet(type=_type, flags=_flags, seq_num=_seq, payload=payload)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """Read exactly n bytes from socket, blocking until complete."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Connection closed while reading")
        buf.extend(chunk)
    return bytes(buf)
