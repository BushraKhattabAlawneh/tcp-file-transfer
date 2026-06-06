# BFTP - Bushra File Transfer Protocol

A multi-threaded file transfer system using a custom binary protocol over raw TCP sockets.

## Quick Start

```bash
# Terminal 1: Start server
python3 server.py --host 0.0.0.0 --port 9000 --root ./server_files

# Terminal 2: Connect client
python3 client.py --host 127.0.0.1 --port 9000
```

Client commands:
```
ls [path]       - list directory
cd <path>       - change remote directory
get <file>      - download file to ./downloads/
getdir <dir>    - download directory recursively
help            - show commands
exit            - disconnect
```

---

## Protocol Specification

### Packet Format (Big-Endian)

Every packet has a fixed **12-byte header** followed by a variable-length payload:

```
[TYPE 1B][FLAGS 1B][SEQ_NUM 2B][PAYLOAD_LEN 4B][CRC32 4B][PAYLOAD...]
```

| Field       | Size    | Description                          |
|-------------|---------|--------------------------------------|
| TYPE        | 1 byte  | Message type (see table below)       |
| FLAGS       | 1 byte  | Bitmask flags                        |
| SEQ_NUM     | 2 bytes | Sequence number (big-endian)         |
| PAYLOAD_LEN | 4 bytes | Length of payload in bytes            |
| CHECKSUM    | 4 bytes | CRC32 of payload (big-endian)        |
| PAYLOAD     | 0-65535 | Message-specific data                |

### Message Types

| Code | Name           | Direction      | Payload                              |
|------|----------------|----------------|--------------------------------------|
| 0x01 | MSG_HELLO      | Client -> Server | UTF-8 version string ("BFTP/1.0") |
| 0x02 | MSG_HELLO_ACK  | Server -> Client | UTF-8 version string ("BFTP/1.0") |
| 0x03 | MSG_LIST_REQ   | Client -> Server | UTF-8 path (e.g. "/docs")         |
| 0x04 | MSG_LIST_RES   | Server -> Client | JSON array of directory entries    |
| 0x05 | MSG_DOWNLOAD_REQ| Client -> Server | UTF-8 file/folder path            |
| 0x06 | MSG_METADATA   | Server -> Client | JSON: {name, size, checksum}      |
| 0x07 | MSG_DATA       | Server -> Client | Raw file chunk (up to 4096 bytes) |
| 0x08 | MSG_DATA_ACK   | Client -> Server | 2-byte SEQ_NUM echo               |
| 0x09 | MSG_DONE       | Server -> Client | Empty                             |
| 0x0A | MSG_ERROR      | Either          | UTF-8 error description            |
| 0x0B | MSG_BYE        | Either          | Empty                             |

### Flags (Bitmask)

| Bit  | Name        | Meaning                                    |
|------|-------------|--------------------------------------------|
| 0x01 | IS_FOLDER   | DOWNLOAD_REQ targets a folder              |
| 0x02 | MORE_FILES  | METADATA: more files follow in transfer    |

---

## Protocol Flows

### Handshake

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    C->>S: MSG_HELLO (version="BFTP/1.0")
    S->>C: MSG_HELLO_ACK (version="BFTP/1.0")
```

### Directory Listing

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    C->>S: MSG_LIST_REQ (path="/docs")
    S->>C: MSG_LIST_RES (JSON entries)
```

### Single File Download

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    C->>S: MSG_DOWNLOAD_REQ (path="/report.txt")
    S->>C: MSG_METADATA (name, size, checksum)
    S->>C: MSG_DATA [seq=0]
    C->>S: MSG_DATA_ACK [seq=0]
    S->>C: MSG_DATA [seq=1]
    C->>S: MSG_DATA_ACK [seq=1]
    Note over C,S: ...repeats until all chunks sent...
    S->>C: MSG_DONE
```

### Folder Download

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    C->>S: MSG_DOWNLOAD_REQ (FLAGS=IS_FOLDER)
    S->>C: MSG_METADATA (file1, FLAGS=MORE_FILES)
    S->>C: MSG_DATA x N chunks
    C->>S: MSG_DATA_ACK x N
    S->>C: MSG_METADATA (file2, FLAGS=0)
    S->>C: MSG_DATA x M chunks
    C->>S: MSG_DATA_ACK x M
    S->>C: MSG_DONE
```

### Disconnect

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    C->>S: MSG_BYE
    S->>C: MSG_BYE
```

---

## Testing Concurrent Transfers

Open two client terminals simultaneously:

```bash
# Terminal A
python3 client.py --port 9000
> get largefile.bin

# Terminal B (at the same time)
python3 client.py --port 9000
> get largefile.bin
```

Both transfers complete independently - the server spawns a separate thread per connection.

---

## Requirements

- Python 3.8+
- No third-party libraries required
