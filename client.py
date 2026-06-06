# client.py - interactive BFTP file transfer client

import json
import os
import socket
import struct
import time
import binascii
import argparse

# ---- Protocol constants (same as server) ----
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

HEADER_SIZE = 12
CHUNK_SIZE = 4096
VERSION = "BFTP/1.0"

DOWNLOAD_DIR = "./downloads"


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


# ---- Helper ----

def format_size(nbytes):
    if nbytes < 1024:
        return f"{nbytes} B"
    elif nbytes < 1024 * 1024:
        return f"{nbytes/1024:.1f} KB"
    elif nbytes < 1024 * 1024 * 1024:
        return f"{nbytes/(1024*1024):.1f} MB"
    else:
        return f"{nbytes/(1024*1024*1024):.1f} GB"


# ---- Client commands ----

def list_dir(sock, path):
    """ask server to list a directory and print results"""
    send_packet(sock, Packet(MSG_LIST_REQ, payload=path.encode("utf-8")))
    response = recv_packet(sock)

    if response.type == MSG_ERROR:
        print(f"Error: {response.payload.decode()}")
        return

    entries = json.loads(response.payload.decode("utf-8"))
    dirs = [e for e in entries if e["type"] == "dir"]
    files = [e for e in entries if e["type"] == "file"]

    for d in sorted(dirs, key=lambda x: x["name"]):
        print(f"  [DIR]  {d['name']}/")
    for f in sorted(files, key=lambda x: x["name"]):
        print(f"  [FILE] {f['name']}  ({f['size']} bytes)")


def download_file(sock, remote_path, cwd):
    """download a single file from server"""
    if remote_path.startswith("/"):
        full_path = remote_path
    else:
        full_path = cwd.rstrip("/") + "/" + remote_path

    send_packet(sock, Packet(MSG_DOWNLOAD_REQ, payload=full_path.encode("utf-8")))

    start_time = time.time()

    # expect METADATA packet first
    pkt = recv_packet(sock)
    if pkt.type == MSG_ERROR:
        print(f"Error: {pkt.payload.decode()}")
        return
    if pkt.type != MSG_METADATA:
        print("Unexpected response from server")
        return

    meta = json.loads(pkt.payload.decode("utf-8"))
    filename = meta["name"]
    filesize = meta["size"]
    expected_crc = int(meta["checksum"], 16)

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    save_path = os.path.join(DOWNLOAD_DIR, filename)

    # receive data chunks
    received = 0
    crc = 0
    with open(save_path, "wb") as f:
        while received < filesize:
            dpkt = recv_packet(sock)
            if dpkt.type != MSG_DATA:
                print(f"Error: expected DATA packet, got {dpkt.type}")
                return
            f.write(dpkt.payload)
            crc = binascii.crc32(dpkt.payload, crc) & 0xFFFFFFFF
            received += len(dpkt.payload)
            # send ACK
            send_packet(sock, Packet(MSG_DATA_ACK, seq_num=dpkt.seq_num,
                                     payload=struct.pack(">H", dpkt.seq_num)))

    if crc == expected_crc:
        print(f"  [OK] {filename} - checksum verified")
    else:
        print(f"  [WARN] {filename} - checksum MISMATCH!")

    # expect DONE
    done_pkt = recv_packet(sock)
    if done_pkt.type == MSG_ERROR:
        print(f"Error: {done_pkt.payload.decode()}")
        return

    elapsed = time.time() - start_time
    speed = filesize / elapsed if elapsed > 0 else 0
    print(f"  Downloaded {format_size(filesize)} in {elapsed:.2f}s ({format_size(int(speed))}/s)")


def download_folder(sock, remote_path, cwd):
    """download an entire folder recursively"""
    if remote_path.startswith("/"):
        full_path = remote_path
    else:
        full_path = cwd.rstrip("/") + "/" + remote_path

    send_packet(sock, Packet(MSG_DOWNLOAD_REQ, flags=FLAG_IS_FOLDER,
                             payload=full_path.encode("utf-8")))

    start_time = time.time()
    total_size = 0
    file_count = 0

    # first response could be error, done (empty), or metadata
    pkt = recv_packet(sock)
    if pkt.type == MSG_ERROR:
        print(f"Error: {pkt.payload.decode()}")
        return
    if pkt.type == MSG_DONE:
        print("  Folder is empty.")
        return

    # loop through all files
    while pkt.type != MSG_DONE:
        if pkt.type != MSG_METADATA:
            print(f"Unexpected packet: {pkt.type}")
            break

        meta = json.loads(pkt.payload.decode("utf-8"))
        filename = meta["name"]
        filesize = meta["size"]
        expected_crc = int(meta["checksum"], 16)

        # recreate folder structure
        folder_name = os.path.basename(full_path)
        save_dir = os.path.join(DOWNLOAD_DIR, folder_name, os.path.dirname(filename))
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir, os.path.basename(filename))

        # receive chunks
        received = 0
        crc = 0
        with open(save_path, "wb") as f:
            while received < filesize:
                dpkt = recv_packet(sock)
                if dpkt.type != MSG_DATA:
                    print(f"Error receiving {filename}")
                    return
                f.write(dpkt.payload)
                crc = binascii.crc32(dpkt.payload, crc) & 0xFFFFFFFF
                received += len(dpkt.payload)
                send_packet(sock, Packet(MSG_DATA_ACK, seq_num=dpkt.seq_num,
                                         payload=struct.pack(">H", dpkt.seq_num)))

        total_size += filesize
        file_count += 1

        if crc == expected_crc:
            print(f"  [OK] {filename}")
        else:
            print(f"  [WARN] {filename} - checksum mismatch!")

        pkt = recv_packet(sock)

    elapsed = time.time() - start_time
    speed = total_size / elapsed if elapsed > 0 else 0
    print(f"  Done! {file_count} files, {format_size(total_size)} in {elapsed:.2f}s ({format_size(int(speed))}/s)")


# ---- Main ----

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.connect((args.host, args.port))
    except ConnectionRefusedError:
        print("Could not connect to server. Is it running?")
        return

    # handshake
    send_packet(sock, Packet(MSG_HELLO, payload=VERSION.encode("utf-8")))
    response = recv_packet(sock)
    if response.type != MSG_HELLO_ACK:
        print("Handshake failed!")
        sock.close()
        return
    print(f"Connected to server ({response.payload.decode()})")
    print("Type 'help' for available commands\n")

    cwd = "/"

    try:
        while True:
            try:
                user_input = input(f"bftp:{cwd}> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break

            if not user_input:
                continue

            parts = user_input.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""

            if cmd == "help":
                print("Commands:")
                print("  ls [path]     - list directory contents")
                print("  cd <path>     - change directory")
                print("  get <file>    - download a file")
                print("  getdir <dir>  - download a folder")
                print("  exit          - quit")

            elif cmd == "ls":
                path = arg if arg else cwd
                if not path.startswith("/"):
                    path = cwd.rstrip("/") + "/" + path
                list_dir(sock, path)

            elif cmd == "cd":
                if not arg:
                    print("Usage: cd <path>")
                elif arg == "/":
                    cwd = "/"
                elif arg.startswith("/"):
                    cwd = arg
                else:
                    cwd = cwd.rstrip("/") + "/" + arg

            elif cmd == "get":
                if not arg:
                    print("Usage: get <filename>")
                else:
                    download_file(sock, arg, cwd)

            elif cmd == "getdir":
                if not arg:
                    print("Usage: getdir <foldername>")
                else:
                    download_folder(sock, arg, cwd)

            elif cmd == "exit" or cmd == "quit":
                send_packet(sock, Packet(MSG_BYE))
                recv_packet(sock)
                break

            else:
                print(f"Unknown command '{cmd}'. Type 'help' for help.")

    finally:
        sock.close()
        print("Disconnected.")


if __name__ == "__main__":
    main()
