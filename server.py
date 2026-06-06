# server.py - multi-threaded BFTP file transfer server

import json
import os
import socket
import struct
import threading
import binascii
import argparse

# ---- Protocol constants ----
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

FLAG_IS_FOLDER = 0x01
FLAG_MORE_FILES = 0x02

HEADER_SIZE = 12  # type(1) + flags(1) + seq(2) + length(4) + crc(4)
CHUNK_SIZE = 4096
VERSION = "BFTP/1.0"


# ---- Packet class ----
class Packet:
    """
    Packet format:
    [TYPE 1B][FLAGS 1B][SEQ_NUM 2B][PAYLOAD_LEN 4B][CRC32 4B][PAYLOAD...]
    """
    def __init__(self, msg_type, flags=0, seq_num=0, payload=b""):
        self.type = msg_type
        self.flags = flags
        self.seq_num = seq_num
        self.payload = payload

    def to_bytes(self):
        crc = binascii.crc32(self.payload) & 0xFFFFFFFF
        header = struct.pack(">BBHI", self.type, self.flags, self.seq_num, len(self.payload))
        header += struct.pack(">I", crc)
        return header + self.payload


def send_packet(sock, pkt):
    sock.sendall(pkt.to_bytes())


def recv_packet(sock):
    header = _recv_all(sock, HEADER_SIZE)
    msg_type, flags, seq_num, payload_len = struct.unpack(">BBHI", header[:8])
    crc_expected = struct.unpack(">I", header[8:12])[0]

    payload = _recv_all(sock, payload_len) if payload_len > 0 else b""

    crc_actual = binascii.crc32(payload) & 0xFFFFFFFF
    if crc_actual != crc_expected:
        raise Exception(f"Checksum failed! expected={crc_expected:#x} got={crc_actual:#x}")

    return Packet(msg_type, flags, seq_num, payload)


def _recv_all(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("Connection closed unexpectedly")
        data += chunk
    return data


# ---- Helpers ----

def sanitize_path(root, path):
    """make sure client cant escape server root with ../"""
    if ".." in path:
        raise ValueError("Invalid path")
    full = os.path.join(root, path.lstrip("/"))
    real = os.path.realpath(full)
    if not real.startswith(os.path.realpath(root)):
        raise ValueError("Invalid path")
    return real


def crc32_file(filepath):
    crc = 0
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            crc = binascii.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


# ---- Server logic ----

print_lock = threading.Lock()
connection_counter = 0
counter_lock = threading.Lock()


def log(tid, msg):
    with print_lock:
        print(f"[Thread-{tid}] {msg}")


def handle_list(sock, root, path_bytes, tid):
    """send directory listing back to client as JSON"""
    path = path_bytes.decode("utf-8") if path_bytes else "/"
    try:
        abs_path = sanitize_path(root, path)
    except ValueError:
        send_packet(sock, Packet(MSG_ERROR, payload=b"Invalid path"))
        return

    if not os.path.isdir(abs_path):
        send_packet(sock, Packet(MSG_ERROR, payload=b"Not a directory"))
        return

    entries = []
    for item in os.scandir(abs_path):
        if item.is_file():
            entries.append({"name": item.name, "type": "file", "size": item.stat().st_size})
        elif item.is_dir():
            entries.append({"name": item.name, "type": "dir", "size": 0})

    response = json.dumps(entries).encode("utf-8")
    send_packet(sock, Packet(MSG_LIST_RES, payload=response))


def send_file(sock, filepath, seq_start, has_more, tid, name_override=None):
    """send one file: METADATA then DATA chunks with ACKs"""
    filesize = os.path.getsize(filepath)
    checksum = crc32_file(filepath)
    filename = name_override if name_override else os.path.basename(filepath)

    meta = {
        "name": filename,
        "size": filesize,
        "checksum": f"{checksum:08x}"
    }
    flags = FLAG_MORE_FILES if has_more else 0
    send_packet(sock, Packet(MSG_METADATA, flags=flags, payload=json.dumps(meta).encode("utf-8")))
    log(tid, f"Sending: {filename} ({filesize} bytes)")

    seq = seq_start
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            send_packet(sock, Packet(MSG_DATA, seq_num=seq, payload=chunk))
            ack = recv_packet(sock)
            if ack.type != MSG_DATA_ACK:
                raise ConnectionError("Did not get DATA_ACK from client")
            seq = (seq + 1) & 0xFFFF

    return seq


def send_folder(sock, folder_path, tid):
    """walk the folder and send all files inside it"""
    all_files = []
    for dirpath, dirs, filenames in os.walk(folder_path):
        for fname in filenames:
            full_path = os.path.join(dirpath, fname)
            rel_path = os.path.relpath(full_path, folder_path)
            all_files.append((full_path, rel_path))

    if len(all_files) == 0:
        send_packet(sock, Packet(MSG_DONE))
        return

    seq = 0
    for i, (fpath, rel_name) in enumerate(all_files):
        has_more = (i < len(all_files) - 1)
        seq = send_file(sock, fpath, seq, has_more, tid, name_override=rel_name)

    send_packet(sock, Packet(MSG_DONE))


def handle_client(client_sock, addr, root, tid):
    """main loop for one client connection"""
    log(tid, f"New connection from {addr[0]}:{addr[1]}")

    try:
        # expect HELLO first
        pkt = recv_packet(client_sock)
        if pkt.type != MSG_HELLO:
            send_packet(client_sock, Packet(MSG_ERROR, payload=b"Expected HELLO"))
            return
        send_packet(client_sock, Packet(MSG_HELLO_ACK, payload=VERSION.encode("utf-8")))
        log(tid, "Handshake done")

        # handle requests in a loop
        while True:
            try:
                pkt = recv_packet(client_sock)
            except ConnectionError:
                break

            if pkt.type == MSG_BYE:
                send_packet(client_sock, Packet(MSG_BYE))
                break

            elif pkt.type == MSG_LIST_REQ:
                handle_list(client_sock, root, pkt.payload, tid)

            elif pkt.type == MSG_DOWNLOAD_REQ:
                path = pkt.payload.decode("utf-8")
                try:
                    abs_path = sanitize_path(root, path)
                except ValueError:
                    send_packet(client_sock, Packet(MSG_ERROR, payload=b"Invalid path"))
                    continue

                if pkt.flags & FLAG_IS_FOLDER:
                    if not os.path.isdir(abs_path):
                        send_packet(client_sock, Packet(MSG_ERROR, payload=b"Not a directory"))
                        continue
                    send_folder(client_sock, abs_path, tid)
                else:
                    if not os.path.isfile(abs_path):
                        send_packet(client_sock, Packet(MSG_ERROR, payload=b"File not found"))
                        continue
                    send_file(client_sock, abs_path, 0, False, tid)
                    send_packet(client_sock, Packet(MSG_DONE))
            else:
                send_packet(client_sock, Packet(MSG_ERROR, payload=b"Unknown command"))

    except Exception as e:
        log(tid, f"Error: {e}")
    finally:
        client_sock.close()
        log(tid, f"Connection closed for {addr[0]}:{addr[1]}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--root", default="./server_files")
    args = parser.parse_args()

    root = os.path.realpath(args.root)
    if not os.path.isdir(root):
        print(f"Error: directory '{args.root}' does not exist")
        return

    global connection_counter

    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind((args.host, args.port))
    server_sock.listen(5)
    print(f"BFTP Server started on {args.host}:{args.port}")
    print(f"Serving files from: {root}")

    try:
        while True:
            client_sock, addr = server_sock.accept()
            with counter_lock:
                connection_counter += 1
                tid = connection_counter
            t = threading.Thread(target=handle_client, args=(client_sock, addr, root, tid))
            t.daemon = True
            t.start()
    except KeyboardInterrupt:
        print("\nServer shutting down.")
    finally:
        server_sock.close()


if __name__ == "__main__":
    main()
