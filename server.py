"""Multi-threaded TCP file transfer server."""

import argparse
import json
import os
import socket
import threading

from protocol import (
    CHUNK_SIZE, FLAG_IS_FOLDER, FLAG_MORE_FILES, MSG_BYE, MSG_DATA,
    MSG_DATA_ACK, MSG_DONE, MSG_DOWNLOAD_REQ, MSG_ERROR, MSG_HELLO,
    MSG_HELLO_ACK, MSG_LIST_REQ, MSG_LIST_RES, MSG_METADATA, VERSION,
    ChecksumError, Packet, recv_packet, send_packet,
)
from utils import crc32_file, sanitize_path

_log_lock = threading.Lock()
_conn_count = 0
_conn_lock = threading.Lock()


def log(thread_id: int, msg: str) -> None:
    """Thread-safe logging."""
    with _log_lock:
        print(f"[THREAD-{thread_id}] {msg}")


def handle_list(sock: socket.socket, root: str, payload: bytes, tid: int) -> None:
    """Handle a directory listing request."""
    path = payload.decode("utf-8") if payload else "/"
    abs_path = sanitize_path(root, path)
    entries = []
    for entry in os.scandir(abs_path):
        if entry.is_file():
            entries.append({"name": entry.name, "type": "file", "size": entry.stat().st_size})
        elif entry.is_dir():
            entries.append({"name": entry.name, "type": "dir", "size": 0})
    send_packet(sock, Packet(type=MSG_LIST_RES, payload=json.dumps(entries).encode("utf-8")))


def handle_file(sock: socket.socket, abs_path: str, seq_start: int, more: bool, tid: int) -> int:
    """Send a single file with chunked DATA and per-chunk ACK."""
    size = os.path.getsize(abs_path)
    checksum = crc32_file(abs_path)
    name = os.path.basename(abs_path)
    meta = json.dumps({"name": name, "size": size, "checksum": f"{checksum:08x}"}).encode("utf-8")
    flags = FLAG_MORE_FILES if more else 0
    send_packet(sock, Packet(type=MSG_METADATA, flags=flags, payload=meta))
    log(tid, f"Sending {name} ({size} bytes)")

    seq = seq_start
    with open(abs_path, "rb") as f:
        while chunk := f.read(CHUNK_SIZE):
            send_packet(sock, Packet(type=MSG_DATA, seq_num=seq, payload=chunk))
            ack = recv_packet(sock)
            if ack.type != MSG_DATA_ACK:
                raise ConnectionError("Expected DATA_ACK")
            seq = (seq + 1) & 0xFFFF
    return seq


def handle_folder(sock: socket.socket, abs_path: str, tid: int) -> None:
    """Walk folder tree and send each file."""
    files: list[str] = []
    for dirpath, _, filenames in os.walk(abs_path):
        for fname in filenames:
            files.append(os.path.join(dirpath, fname))
    seq = 0
    for i, fpath in enumerate(files):
        more = i < len(files) - 1
        seq = handle_file(sock, fpath, seq, more, tid)
    send_packet(sock, Packet(type=MSG_DONE))


def handle_client(sock: socket.socket, addr: tuple, root: str, tid: int) -> None:
    """Handle a single client connection."""
    log(tid, f"{addr[0]}:{addr[1]} connected")
    try:
        pkt = recv_packet(sock)
        if pkt.type != MSG_HELLO:
            send_packet(sock, Packet(type=MSG_ERROR, payload=b"Expected HELLO"))
            return
        send_packet(sock, Packet(type=MSG_HELLO_ACK, payload=VERSION.encode("utf-8")))

        while True:
            try:
                pkt = recv_packet(sock)
            except ConnectionError:
                break

            if pkt.type == MSG_BYE:
                send_packet(sock, Packet(type=MSG_BYE))
                break
            elif pkt.type == MSG_LIST_REQ:
                handle_list(sock, root, pkt.payload, tid)
            elif pkt.type == MSG_DOWNLOAD_REQ:
                path = pkt.payload.decode("utf-8")
                try:
                    abs_path = sanitize_path(root, path)
                except ValueError as e:
                    send_packet(sock, Packet(type=MSG_ERROR, payload=str(e).encode("utf-8")))
                    continue
                if pkt.flags & FLAG_IS_FOLDER:
                    if not os.path.isdir(abs_path):
                        send_packet(sock, Packet(type=MSG_ERROR, payload=b"Not a directory"))
                        continue
                    handle_folder(sock, abs_path, tid)
                else:
                    if not os.path.isfile(abs_path):
                        send_packet(sock, Packet(type=MSG_ERROR, payload=b"File not found"))
                        continue
                    handle_file(sock, abs_path, 0, False, tid)
                    send_packet(sock, Packet(type=MSG_DONE))
            else:
                send_packet(sock, Packet(type=MSG_ERROR, payload=b"Unknown request"))
    except (ConnectionError, ChecksumError, OSError) as e:
        log(tid, f"Error: {e}")
        try:
            send_packet(sock, Packet(type=MSG_ERROR, payload=str(e).encode("utf-8")))
        except OSError:
            pass
    finally:
        sock.close()
        log(tid, f"{addr[0]}:{addr[1]} disconnected")


def main() -> None:
    """Start the file transfer server."""
    parser = argparse.ArgumentParser(description="File Transfer Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--root", default="./server_files")
    args = parser.parse_args()

    root = os.path.realpath(args.root)
    if not os.path.isdir(root):
        print(f"Error: root directory '{args.root}' does not exist")
        return

    global _conn_count
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.host, args.port))
    srv.listen(5)
    print(f"Server listening on {args.host}:{args.port}, root={root}")

    try:
        while True:
            client_sock, addr = srv.accept()
            with _conn_lock:
                _conn_count += 1
                tid = _conn_count
            t = threading.Thread(target=handle_client, args=(client_sock, addr, root, tid), daemon=True)
            t.start()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        srv.close()


if __name__ == "__main__":
    main()
