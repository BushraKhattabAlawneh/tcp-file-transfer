"""Interactive CLI client for file transfer."""

import argparse
import json
import os
import socket
import struct
import time

from protocol import (
    CHUNK_SIZE, FLAG_IS_FOLDER, FLAG_MORE_FILES, MSG_BYE, MSG_DATA,
    MSG_DATA_ACK, MSG_DONE, MSG_DOWNLOAD_REQ, MSG_ERROR, MSG_HELLO,
    MSG_HELLO_ACK, MSG_LIST_REQ, MSG_LIST_RES, MSG_METADATA, VERSION,
    ChecksumError, Packet, recv_packet, send_packet,
)
from utils import format_size

DOWNLOAD_DIR = "./downloads"


def do_ls(sock: socket.socket, path: str) -> None:
    """List remote directory contents."""
    send_packet(sock, Packet(type=MSG_LIST_REQ, payload=path.encode("utf-8")))
    pkt = recv_packet(sock)
    if pkt.type == MSG_ERROR:
        print(f"Error: {pkt.payload.decode('utf-8')}")
        return
    entries = json.loads(pkt.payload.decode("utf-8"))
    for e in sorted(entries, key=lambda x: (x["type"] != "dir", x["name"])):
        if e["type"] == "dir":
            print(f"  [DIR]  {e['name'] + '/':<20} -")
        else:
            print(f"  [FILE] {e['name']:<20} {e['size']} bytes")


def recv_file(sock: socket.socket, base_dir: str, rel_prefix: str = "") -> tuple[str, int]:
    """Receive a single file (METADATA + DATA chunks), return (name, size)."""
    pkt = recv_packet(sock)
    if pkt.type == MSG_ERROR:
        raise RuntimeError(pkt.payload.decode("utf-8"))
    if pkt.type == MSG_DONE:
        return ("", 0)
    if pkt.type != MSG_METADATA:
        raise RuntimeError(f"Expected METADATA, got {pkt.type:#x}")

    meta = json.loads(pkt.payload.decode("utf-8"))
    name, size, expected_crc = meta["name"], meta["size"], int(meta["checksum"], 16)
    has_more = bool(pkt.flags & FLAG_MORE_FILES)

    dest_dir = os.path.join(base_dir, rel_prefix)
    os.makedirs(dest_dir, exist_ok=True)
    dest_path = os.path.join(dest_dir, name)

    received = 0
    import binascii
    crc = 0
    with open(dest_path, "wb") as f:
        while received < size:
            dpkt = recv_packet(sock)
            if dpkt.type == MSG_ERROR:
                raise RuntimeError(dpkt.payload.decode("utf-8"))
            if dpkt.type != MSG_DATA:
                raise RuntimeError(f"Expected DATA, got {dpkt.type:#x}")
            f.write(dpkt.payload)
            crc = binascii.crc32(dpkt.payload, crc) & 0xFFFFFFFF
            received += len(dpkt.payload)
            send_packet(sock, Packet(type=MSG_DATA_ACK, seq_num=dpkt.seq_num,
                                     payload=struct.pack(">H", dpkt.seq_num)))

    if crc == expected_crc:
        print(f"  ✓ Verified: {os.path.join(rel_prefix, name)}")
    else:
        print(f"  ✗ Checksum mismatch: {os.path.join(rel_prefix, name)}")

    return (name, size)


def do_get(sock: socket.socket, remote_path: str, cwd: str) -> None:
    """Download a single file."""
    full = remote_path if remote_path.startswith("/") else cwd.rstrip("/") + "/" + remote_path
    send_packet(sock, Packet(type=MSG_DOWNLOAD_REQ, payload=full.encode("utf-8")))

    start = time.time()
    name, size = recv_file(sock, DOWNLOAD_DIR)
    if not name:
        return

    # Wait for DONE
    pkt = recv_packet(sock)
    if pkt.type == MSG_ERROR:
        print(f"Error: {pkt.payload.decode('utf-8')}")
        return

    elapsed = time.time() - start
    speed = size / elapsed if elapsed > 0 else 0
    print(f"  Received {format_size(size)} in {elapsed:.1f}s ({format_size(int(speed))}/s)")


def do_getdir(sock: socket.socket, remote_path: str, cwd: str) -> None:
    """Download an entire directory recursively."""
    full = remote_path if remote_path.startswith("/") else cwd.rstrip("/") + "/" + remote_path
    send_packet(sock, Packet(type=MSG_DOWNLOAD_REQ, flags=FLAG_IS_FOLDER, payload=full.encode("utf-8")))

    start = time.time()
    total_size = 0

    # First check for error
    pkt = recv_packet(sock)
    if pkt.type == MSG_ERROR:
        print(f"Error: {pkt.payload.decode('utf-8')}")
        return
    if pkt.type == MSG_DONE:
        print("  Empty directory.")
        return

    # We got a METADATA packet - process it
    # We need to handle the first file specially since we already consumed the METADATA
    import binascii

    while True:
        if pkt.type == MSG_DONE:
            break
        if pkt.type != MSG_METADATA:
            print(f"Unexpected packet type: {pkt.type:#x}")
            break

        meta = json.loads(pkt.payload.decode("utf-8"))
        name, size, expected_crc = meta["name"], meta["size"], int(meta["checksum"], 16)

        dest_dir = os.path.join(DOWNLOAD_DIR, os.path.basename(full))
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, name)

        received = 0
        crc = 0
        with open(dest_path, "wb") as f:
            while received < size:
                dpkt = recv_packet(sock)
                if dpkt.type != MSG_DATA:
                    raise RuntimeError(f"Expected DATA, got {dpkt.type:#x}")
                f.write(dpkt.payload)
                crc = binascii.crc32(dpkt.payload, crc) & 0xFFFFFFFF
                received += len(dpkt.payload)
                send_packet(sock, Packet(type=MSG_DATA_ACK, seq_num=dpkt.seq_num,
                                         payload=struct.pack(">H", dpkt.seq_num)))

        total_size += size
        if crc == expected_crc:
            print(f"  ✓ Verified: {name}")
        else:
            print(f"  ✗ Checksum mismatch: {name}")

        pkt = recv_packet(sock)

    elapsed = time.time() - start
    speed = total_size / elapsed if elapsed > 0 else 0
    print(f"  Received {format_size(total_size)} in {elapsed:.1f}s ({format_size(int(speed))}/s)")


def main() -> None:
    """Run the interactive client."""
    parser = argparse.ArgumentParser(description="File Transfer Client")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.connect((args.host, args.port))
    send_packet(sock, Packet(type=MSG_HELLO, payload=VERSION.encode("utf-8")))
    ack = recv_packet(sock)
    if ack.type != MSG_HELLO_ACK:
        print("Handshake failed")
        return
    print(f"Connected to server ({ack.payload.decode('utf-8')})")

    cwd = "/"
    try:
        while True:
            try:
                line = input(f"ftp:{cwd}> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not line:
                continue
            parts = line.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""

            if cmd == "exit":
                send_packet(sock, Packet(type=MSG_BYE))
                recv_packet(sock)
                break
            elif cmd == "help":
                print("  ls [path]       - list directory")
                print("  cd <path>       - change remote directory")
                print("  get <file>      - download file")
                print("  getdir <dir>    - download directory recursively")
                print("  help            - show this help")
                print("  exit            - disconnect")
            elif cmd == "ls":
                path = arg if arg else cwd
                if not path.startswith("/"):
                    path = cwd.rstrip("/") + "/" + path
                do_ls(sock, path)
            elif cmd == "cd":
                if not arg:
                    print("Usage: cd <path>")
                    continue
                if arg == "/":
                    cwd = "/"
                elif arg.startswith("/"):
                    cwd = arg
                else:
                    cwd = cwd.rstrip("/") + "/" + arg
            elif cmd == "get":
                if not arg:
                    print("Usage: get <filename>")
                    continue
                do_get(sock, arg, cwd)
            elif cmd == "getdir":
                if not arg:
                    print("Usage: getdir <dirname>")
                    continue
                do_getdir(sock, arg, cwd)
            else:
                print(f"Unknown command: {cmd}. Type 'help' for commands.")
    finally:
        sock.close()
        print("Disconnected.")


if __name__ == "__main__":
    main()
