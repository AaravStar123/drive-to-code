# Agent 06 — LEGO And Receiver Protocol Audit

## Scope And Verification

- Baseline: `3212f9679e306aa49c028e47756f2276e54f0122`.
- Primary files: `app/lego_protocol.py` and `hub/protocol.py`; callers, receiver, and tests inspected to establish compatibility and impact.
- No production/test source changes, subagents, physical hardware, BLE connections, or serial connections. Reproductions used pure Python and an inert `SimpleNamespace` transport.
- **Five confirmed findings: four Medium, one Low.** No demonstrated normal-input encoding/layout incompatibility with the pinned LEGO specification.
- Existing focused tests: **23 passed in 0.07 s** (`tests/test_lego_protocol.py`, `tests/test_receiver.py`). System `python3 -m pytest` initially failed because pytest was absent; successful execution used already-cached pytest 9.2.0 and pytest-asyncio via `sys.path`, with plugin autoload/cache/bytecode writes disabled. This was not the repository-pinned pytest version.
- Additional offline checks passed: five independent spec-derived framing vectors; 21 long non-delimiter/block-boundary round trips; nested high-priority resynchronization; every documented device-record layout in one payload; every two-packet split of a normal ASCII telemetry line.

Severity assumes a malformed/noisy peer or future protocol incompatibility unless a normal-input trigger is stated. These findings do not establish a remote attack path or physical motor behavior.

## P06-01 — Receive Frame Buffers Have No Size Bound

**Severity:** Medium — unbounded memory growth / receive-loop denial of service.

**Exact locations:** `app/lego_protocol.py:133–135, 138–158`, especially the unconditional append at line 158. `InfoResponse.max_message_size` exists at line 225, but the assembler accepts no limit.

**Trigger:** A stream of ordinary bytes without an end delimiter. A pending low-priority frame remains allocated while an independently unbounded high-priority frame accumulates.

**Offline reproduction** (run from repository root with `python3 -B`):

```python
from app import lego_protocol as L

a = L.FrameAssembler()
for _ in range(100):
    assert a.feed(b"\x04" * 10000) == []
a.feed(b"\x01")
for _ in range(100):
    assert a.feed(b"\x04" * 10000) == []
print(len(a.low), len(a.high), a.sync_errors)
# 1000000 1000000 0
```

**Impact:** Neither buffer has a ceiling, timeout, or overflow diagnostic. Memory grows with all received bytes until a delimiter/reset or connection disposal. A later delimiter also causes extra full-size copies and decoding work at line 150. A single legal-sized BLE notification cannot cause the whole growth; the trigger is repeated unterminated input.

**Fix direction:** Give the assembler an explicit encoded-frame ceiling, using a conservative pre-handshake default and a negotiated ceiling where appropriate. Account for COBS overhead. On overflow, discard the affected frame through its next valid boundary; do not decode a retained suffix. Define how overflow interacts with paused low-priority frames and increment an error counter.

**Missing tests:** Low/high overflow separately, low retained while high overflows, recovery at delimiters, and boundary-sized valid frames.

## P06-02 — Invalid COBS Frames Can Become Successful Responses

**Severity:** Medium — malformed input is silently promoted to a valid application message.

**Exact locations:** `app/lego_protocol.py:82–105` (no code-word/literal/final-block validation), `117–122` (optional terminator), `147–152` (only exceptions count as decode errors), and `239–241` (accepted status result).

**Offline reproduction:**

```python
from app import lego_protocol as L

a = L.FrameAssembler()
messages = a.feed(bytes.fromhex("07 0e fc 02"))
print([m.hex() for m in messages], L.parse_status(messages[0]), a.sync_errors)
# ['0d00'] True 0

print(L.FrameAssembler().feed(bytes.fromhex("06 42 03 02")))
# [b'A\x00'] -- prohibited wire byte 0x03 accepted as literal zero

print(L.unpack(L.pack(b"hello")[:-1]))
# b'hello' -- public unpack() also accepts a missing end delimiter
```

For the first frame, undoing XOR yields `04 0d ff`. The last `ff` code word promises 84 literal bytes, but **none follow it**. The decoder nevertheless returns `0d 00`, a successful `StartFileUploadResponse`. LEGO's encoding table defines this block length, and its framing rules always require the final `0x02`. The second example demonstrates acceptance of a byte expressly excluded from encoded frame bodies.

**Impact:** Truncated/invalid frames can satisfy response waiters or yield corrupted telemetry without increasing `sync_errors`. This is specifically structural validation, not an absent checksum: structurally valid but altered packets would remain undetectable without an integrity layer. Missing-terminator acceptance concerns direct `unpack()` callers; `FrameAssembler` itself waits for an end delimiter.

**Fix direction:** Validate code words and literal ranges, require each declared block's literal count to be present, and validate the final block. Return/raise an explicit decode failure and drop only that frame. Make the framed/unframed API contract explicit rather than silently allowing missing terminators. Preserve valid empty frames and the full 84-byte no-delimiter block case.

**Missing tests:** Invalid codes `0..2`, prohibited literal values, every truncation point, missing terminator, incomplete final `0xff` block, and a valid frame immediately following each bad frame. Random encode/decode round trips cannot exercise rejection behavior.

## P06-03 — Message Lengths Are Not Validated, And Short Headers Drop Following Frames

**Severity:** Medium — invalid telemetry/acknowledgements accepted; valid coalesced messages lost.

**Exact locations:** `app/lego_protocol.py:248–250` and `279–290`. Cross-file impact: `app/robot_connection.py:150–160` invokes these parsers without per-message error containment.

**Offline reproduction of accepted length mismatches:**

```python
from app import lego_protocol as L
from hub import protocol as P

payload = L.parse_tunnel(b"\x32\x64\x00A 7 S\n")
print(payload, P.parse_line(payload.decode()))
# b'A 7 S\n' Ack(seq=7, cmd='S')
# Declared payload: 100 bytes. Actual payload: 6 bytes.

print(L.parse_device_notification(b"\x3c\x64\x00\x00\x57"))
# DeviceState(battery=87, imu=None, motors={})
# Declared payload: 100 bytes. Actual payload: 2 bytes.

print(L.parse_device_notification(b"\x3c\x03\x00\x00\x57\x0a"))
# DeviceState(battery=87, imu=None, motors={})
# Outer length is correct, but the final motor record is truncated.
```

LEGO defines both payloads as `uint8[size]`. Slicing is not a length check: oversized declarations return short data; undersized declarations silently discard the surplus. A known truncated device record also silently returns a partially updated state.

**Offline reproduction of lost following frames:**

```python
from types import SimpleNamespace
from app import lego_protocol as L
from app.robot_connection import HubConnection

for bad in (b"\x32", b"\x3c"):
    c = HubConnection(SimpleNamespace(packet_size=20))
    received = []
    c.on_tunnel = received.append
    try:
        c._handle(L.pack(bad) + L.pack(L.tunnel_message(b"A 8 S\n")))
    except Exception as exc:
        print(bad.hex(), type(exc).__name__, str(exc), received,
              len(c.assembler.low))
# 32 error unpack requires a buffer of 2 bytes [] 0
# 3c error unpack requires a buffer of 2 bytes [] 0
```

`error` above is `struct.error`. The assembler has already consumed both frames and returned a list. The first parser exception exits the caller's loop, so the valid second acknowledgement is permanently lost, not retained for the next callback. The same applies to later telemetry, response, and stop-notification frames in that callback.

**Impact:** A corrupt tunnel can report an acknowledgement despite an impossible declared length. Short headers cause event-loop callback errors and loss of unrelated valid coalesced messages, potentially turning successful operations into timeouts. This does not demonstrate that a malformed packet directly changes motor output.

**Fix direction:** Require a complete header and exact payload length before exposing data. Distinguish malformed known device records from unknown future record kinds; preserve an explicit partial/unknown outcome only if that is the chosen forward-compatibility contract. Catch parse failures per frame in `HubConnection._handle` so subsequent frames still dispatch.

**Missing tests:** Headers of lengths 0/1/2; declared length smaller/larger than actual; truncated known device records; malformed-then-valid frames in the same callback; unknown record behavior and diagnostics.

## P06-04 — LineBuffer Truncation Loses Valid Lines And Invents New Line Boundaries

**Severity:** Medium — packetization-dependent data loss and false acknowledgement acceptance.

**Exact locations:** `hub/protocol.py:145–151`, especially trimming before splitting at lines 147–148.

The limit is applied to the **entire combined input**, including already-complete lines. It then retains an arbitrary suffix without preserving whether that suffix began at a newline.

**Offline reproduction:**

```python
from hub import protocol as P

wire = b"A 1 S\n" * 1000
one = P.LineBuffer().feed(wire)
buf = P.LineBuffer()
split = []
for i in range(0, len(wire), 60):
    split += buf.feed(wire[i:i + 60])
print(len(one), repr(one[0]), len(split))
# 683 '1 S' 1000

buf = P.LineBuffer()
wire = b"x" * 4096 + b"A 7 S" + b" " * (4096 - 5 - 1) + b"\n"
lines = buf.feed(wire)
print(lines, [P.parse_line(line) for line in lines])
# ['A 7 S'] [Ack(seq=7, cmd='S')]
```

**Impact:** The first example consists entirely of valid short ASCII lines, yet one feed loses 317 complete acknowledgements and emits a partial line; splitting the identical bytes delivers all 1,000. The second input is **one invalid oversized line**, with no newline before `A 7 S`, but trimming converts its suffix into a valid acknowledgement. `ReceiverClient.feed` accepts that `Ack` at `app/robot_connection.py:291–294`. These payload sizes fit the 16,000-byte message capability used in the existing InfoResponse fixture; the production receiver usually sends individual short lines, so batching/oversized input is the prerequisite.

**Fix direction:** Split/drain complete lines before bounding the incomplete remainder. Enforce a maximum per line in bytes. When an individual line overflows, enter a discard-through-newline state rather than retaining its tail as a fresh line. Validate that configured limits are positive.

**Missing tests:** No direct `LineBuffer` test currently exists. Add identical-stream/different-chunking equivalence, many short lines exceeding the aggregate limit, one oversized line followed by a valid line, and overflow immediately before newline.

## P06-05 — Embedded NUL In Upload Filename Shifts Slot And CRC Fields

**Severity:** Low — malformed request construction; current application passes a constant safe filename.

**Exact locations:** `app/lego_protocol.py:184–189`.

**Offline reproduction:**

```python
import struct
from app import lego_protocol as L

message = L.start_file_upload_request("a\x00\x01", 2, 0x12345678)
name_end = message.index(b"\x00", 1)
print(struct.unpack("<BI", message[name_end + 1:name_end + 6]))
# (1, 1450705408), rather than (2, 305419896)
print(message.hex())
# 0c610001000278563412
```

**Impact:** The length guard permits embedded NUL, even though LEGO strings are NUL-terminated. A spec-conforming parser treats the first NUL as the filename end and interprets bytes inside the supplied filename as the slot/CRC fields. The local fake hub uses the same first-NUL interpretation at `tests/fake_hub.py:71–73`. A physical hub might reject the trailing/malformed bytes; an actual wrong-slot write was not established. The current `HubConnection.upload` call at `app/robot_connection.py:208` uses fixed `"program.py"`, so this is a public builder contract defect rather than a current normal UI path.

**Fix direction:** Reject embedded NUL before serialization, retaining the existing UTF-8 encoded-byte length check.

**Missing tests:** Embedded NUL, exactly 31 encoded bytes, 32 encoded bytes, and multibyte UTF-8 names at the byte-length boundary.

## Compatibility And Limits Assessment

### Confirmed Compatible On Valid Inputs

- Service/RX/TX UUIDs and message IDs agree with the pinned official documentation.
- COBS escaping of `0/1/2`, XOR `3`, end delimiter, low/high priority interruption, and duplicate-high-start queue reset agree with the documented framing rules on valid inputs.
- Independent wire vectors passed: empty payload → `00 02`; `00 01 02` → `00 54 a8 00 02`; runs of 83, 84, and 85 `A` bytes match the documented block code arithmetic.
- `InfoResponse` is correctly **17 bytes**, with little-endian 16-bit RPC/firmware builds and capabilities. Its field order is correct.
- All eight documented device-record layouts, signed fields, and IMU yaw/pitch/roll tuple indices are correct. Unsupported-but-known sensor layouts are skipped at the correct size.
- Start-file-upload filenames are **variable-length NUL-terminated**, maximum 31 UTF-8 bytes plus terminator. The absence of fixed 32-byte padding is **not a bug**: it matches LEGO's serializer.
- CRC padding and seed handling match LEGO's `crc.py` for the defaults used here.
- Current receiver commands match their builders. `T` has eight required numeric fields plus optional two attachment fields; both old/new forms parse correctly. The receiver's `A <seq> Y` works with the parser, although the protocol docstring at `hub/protocol.py:19` omits `Y` from its acknowledgement list.
- Ordinary ASCII lines survive fragmentation. The per-chunk UTF-8 decoder can replace a split multibyte character, but the command/telemetry contract explicitly specifies ASCII, so this was not counted as a contract bug.

### Cross-Scope Integration Observations / Hardening Gaps

These are supplied to the connection/receiver reviewers rather than counted again as primary findings:

1. **Version compatibility is not enforced.** `parse_line` accepts `READY` at `hub/protocol.py:127–128`, and `ReceiverClient.feed` marks it ready at `app/robot_connection.py:288–290` without comparing `P.PROTOCOL_VERSION`. Offline `ReceiverClient().feed(b"READY 99 -1 999999\n")` sets its `ready` event. Parsing a future version into a `Ready` object is reasonable; deciding to operate that version belongs to the caller. Negative/nonsensical advertised limits are also accepted.
2. **Builders enforce wire integer widths, not negotiated limits.** `transfer_chunk_request` (`app/lego_protocol.py:192–193`) and `tunnel_message` (`206–207`) allow 65,535 payload bytes; 65,536 raises `struct.error`. Resulting unframed message lengths are 65,542 and 65,538 respectively. Upload uses `max_chunk_size` in `app/robot_connection.py:211–216`, but `max_message_size` is not checked by `send`/`send_tunnel` (`172–178`, `232–233`). The protocol helpers do not receive negotiation state, so enforcement should be added at the connection boundary rather than guessed in a generic serializer.
3. **Scalar parser validation is deliberately thin.** `parse_info_response` (`234–236`) ignores trailing bytes and does not validate the ID/capabilities; `parse_status` (`239–241`) accepts any message with second byte zero; `parse_program_flow_notification` (`253–255`) interprets invalid action values as “not stopped.” Actual dispatch checks IDs, reducing the type-confusion impact. Add explicit contracts/tests for malformed fixed-size messages rather than assuming every helper must independently dispatch.
4. **Text-domain validation is absent.** `parse_line` checks tags/counts and integer syntax but not state enums, practical integer ranges, protocol versions, or acknowledgement command membership (`hub/protocol.py:118–135`). The normal receiver emits bounded known values. Robustness tests should define and enforce the intended accepted domain without breaking intentionally supported legacy telemetry.

## Existing Test Gaps

- `tests/test_lego_protocol.py:15–24` uses delimiter-heavy random data and self-round-trips through the same encoder/decoder. Despite lengths near 84, it does not explicitly guarantee a full 84-byte non-delimiter run or independence from decoder assumptions. Add hard-coded official/spec-derived vectors.
- Existing framing tests (`27–41`) cover ordinary splitting/joining and one high-priority interruption; no invalid COBS, overflow, truncation, or resynchronization rejection assertions.
- Message tests (`44–81`) cover a normal filename, one invalid slot, basic CRC, one InfoResponse, and battery+motor records. No malformed envelopes, UTF-8 filename boundaries/NUL, capability boundaries, all device kinds, or known truncated records.
- `tests/test_receiver.py:136–140` covers the two telemetry widths, but there are no direct text parser malformed-input or LineBuffer overflow tests.
- `tests/fake_hub.py:11,25,49,101` reuses the implementation's assembler/encoder/tunnel parser. End-to-end success therefore cannot independently prove those shared components conform to the wire specification. Its acknowledged 2,048-byte message limit (`61–62`) is not enforced on receipt.

## Authoritative References

All references are pinned to the same LEGO commit named by `app/lego_protocol.py`, `446549146df626f5d7f332b0ea3cd0205ce23711`, and were read during this audit:

- [Encoding, COBS block table, mandatory end delimiter, and priority-state table](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/encoding.rst)
- [Message field types, NUL-terminated strings, and device layouts](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/messages.rst)
- [GATT UUIDs and packet/chunk negotiation](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/connect.rst)
- [Reference COBS implementation](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/examples/python/cobs.py) — explicitly prioritizes simplicity over performance; it is not evidence of strict malformed-input validation.
- [Reference message serialization](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/examples/python/messages.py)
- [Reference CRC implementation](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/examples/python/crc.py)
