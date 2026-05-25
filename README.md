# File Transfer Protocol — Custom Binary over TCP

A multi-threaded file transfer system using a hand-rolled binary protocol over raw TCP sockets.

## Quick Start

```bash
# Terminal 1: Start server
python server.py --host 0.0.0.0 --port 9000 --root ./server_files

# Terminal 2: Connect client
python client.py --host 127.0.0.1 --port 9000
```

Client commands:
```
ls [path]       — list directory
cd <path>       — change remote directory
get <file>      — download file to ./downloads/
getdir <dir>    — download directory recursively
help            — show commands
exit            — disconnect
```

---

## Protocol Specification

### Packet Format (Big-Endian)

Every packet has a fixed **12-byte header** followed by a variable-length payload:

```
 0                   1                   2                   3
 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|     TYPE      |     FLAGS     |          SEQ_NUM              |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                         PAYLOAD_LEN                           |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                          CHECKSUM                             |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                                                               |
|                     PAYLOAD (variable)                        |
|                                                               |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
```

| Field       | Size    | Description                          |
|-------------|---------|--------------------------------------|
| TYPE        | 1 byte  | Message type (see table below)       |
| FLAGS       | 1 byte  | Bitmask flags                        |
| SEQ_NUM     | 2 bytes | Sequence number (big-endian)         |
| PAYLOAD_LEN | 4 bytes | Length of payload in bytes            |
| CHECKSUM    | 4 bytes | CRC32 of payload (big-endian)        |
| PAYLOAD     | 0–65535 | Message-specific data                |

### Message Types

| Code | Name           | Direction      | Payload                              |
|------|----------------|----------------|--------------------------------------|
| 0x01 | MSG_HELLO      | Client→Server  | UTF-8 client version string          |
| 0x02 | MSG_HELLO_ACK  | Server→Client  | UTF-8 server version string          |
| 0x03 | MSG_LIST_REQ   | Client→Server  | UTF-8 path (e.g. "/docs")            |
| 0x04 | MSG_LIST_RES   | Server→Client  | JSON array of directory entries       |
| 0x05 | MSG_DOWNLOAD_REQ| Client→Server | UTF-8 file/folder path               |
| 0x06 | MSG_METADATA   | Server→Client  | JSON: {name, size, checksum}         |
| 0x07 | MSG_DATA       | Server→Client  | Raw file chunk (up to 4096 bytes)    |
| 0x08 | MSG_DATA_ACK   | Client→Server  | 2-byte SEQ_NUM echo                  |
| 0x09 | MSG_DONE       | Server→Client  | Empty                                |
| 0x0A | MSG_ERROR      | Either         | UTF-8 error description              |
| 0x0B | MSG_BYE        | Either         | Empty                                |

### Flags (Bitmask)

| Bit  | Name        | Meaning                                    |
|------|-------------|--------------------------------------------|
| 0x01 | IS_FOLDER   | DOWNLOAD_REQ targets a folder              |
| 0x02 | MORE_FILES  | METADATA: more files follow in transfer    |
| 0x04 | COMPRESSED  | Reserved (not implemented)                 |

---

## Protocol Flows

### Handshake

```
Client                          Server
  |                               |
  |--- MSG_HELLO (version) ------>|
  |                               |
  |<-- MSG_HELLO_ACK (version) ---|
  |                               |
```

### Directory Listing

```
Client                          Server
  |                               |
  |--- MSG_LIST_REQ (path) ------>|
  |                               |
  |<-- MSG_LIST_RES (JSON) -------|
  |                               |
```

### Single File Download

```
Client                          Server
  |                               |
  |--- MSG_DOWNLOAD_REQ (path) -->|
  |                               |
  |<-- MSG_METADATA (JSON) -------|
  |<-- MSG_DATA [seq=0] ----------|
  |--- MSG_DATA_ACK [seq=0] ----->|
  |<-- MSG_DATA [seq=1] ----------|
  |--- MSG_DATA_ACK [seq=1] ----->|
  |         ...                   |
  |<-- MSG_DONE ------------------|
  |                               |
```

### Folder Download

```
Client                          Server
  |                               |
  |--- MSG_DOWNLOAD_REQ --------->|
  |    (FLAGS=IS_FOLDER)          |
  |                               |
  |<-- MSG_METADATA (file1) ------|  FLAGS=MORE_FILES
  |<-- MSG_DATA × N -------------|
  |--- MSG_DATA_ACK × N -------->|
  |                               |
  |<-- MSG_METADATA (file2) ------|  FLAGS=0 (last file)
  |<-- MSG_DATA × M -------------|
  |--- MSG_DATA_ACK × M -------->|
  |                               |
  |<-- MSG_DONE ------------------|
  |                               |
```

### Disconnect

```
Client                          Server
  |                               |
  |--- MSG_BYE ------------------>|
  |<-- MSG_BYE -------------------|
  |                               |
```

---

## Wireshark Capture Instructions

### Setup

1. Start the server on one terminal:
   ```bash
   python server.py --port 9000 --root ./server_files
   ```

2. Start Wireshark on the loopback interface:
   ```bash
   # macOS
   wireshark -i lo0 -f "tcp port 9000"

   # Linux
   wireshark -i lo -f "tcp port 9000"
   ```

3. Connect the client from another terminal:
   ```bash
   python client.py --host 127.0.0.1 --port 9000
   ```

### Display Filters

```
tcp.port == 9000 && tcp.len > 0
```

### What to Look For

1. **Handshake packets**: First TCP data segment from client will contain:
   - Byte 0: `0x01` (MSG_HELLO)
   - Byte 1: `0x00` (no flags)
   - Bytes 2-3: `0x0000` (seq=0)
   - Bytes 4-7: payload length
   - Bytes 8-11: CRC32
   - Remaining: UTF-8 "FileTransfer/1.0"

2. **File metadata**: Look for `0x06` as first byte, payload contains JSON with filename.

3. **Data chunks**: Packets starting with `0x07`, payload is raw file bytes. SEQ_NUM increments per chunk.

4. **Hex dump analysis**: In Wireshark's hex pane, the 12-byte header is always:
   ```
   [TYPE][FLAGS][SEQ_HI][SEQ_LO][LEN_3][LEN_2][LEN_1][LEN_0][CRC_3][CRC_2][CRC_1][CRC_0]
   ```

### Example Capture Session

```bash
# Terminal 1
python server.py --root ./server_files

# Terminal 2 (start capture)
sudo tcpdump -i lo0 -w capture.pcap port 9000

# Terminal 3
python client.py
> ls
> get report.txt
> exit

# Open capture
wireshark capture.pcap
```

---

## Testing Concurrent Transfers

Open two client terminals simultaneously:

```bash
# Terminal A
python client.py --port 9000
> get largefile.bin

# Terminal B (at the same time)
python client.py --port 9000
> get largefile.bin
```

Both transfers complete independently — the server spawns a separate thread per connection.

---

## Error Handling

| Scenario              | Behavior                                    |
|-----------------------|---------------------------------------------|
| Path traversal (`..`) | Server sends MSG_ERROR, rejects request     |
| File not found        | Server sends MSG_ERROR                      |
| Connection reset      | Thread logs error, cleans up socket         |
| Checksum mismatch     | Receiver raises ChecksumError               |
| Permission denied     | Server sends MSG_ERROR with OS error        |

---

## Requirements

- Python 3.10+
- No third-party libraries required
