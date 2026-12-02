# Receiver Upload Protocol Review

Static review plus two tiny offline probes. No hardware, live application API, production edits, or child agents. References below use LEGO’s documented commit `446549146df626f5d7f332b0ea3cd0205ce23711`.

## Three Conditional Compatibility Blockers

1. **BLE writes use the hub limit without the local transport limit.** `app/robot_connection.py:286` assigns `max(20, info.max_packet_size)`; `send():224–234` splits solely by that value, and `BleTransport.write():72` performs write-without-response. A hub advertising 509 bytes does not establish that the local GATT characteristic permits 509-byte write-without-response packets. A smaller negotiated/local limit can reject the first sufficiently large upload frame after small handshake messages succeed. Inspect the RX characteristic’s `max_write_without_response_size` and bound packetization by both limits. This is a static finding; the current machine’s negotiated limit was not accessed.

2. **Non-four-byte chunk maxima break whole-file/running CRC consistency.** `_upload():308–312` uses the advertised maximum verbatim; `lego_protocol.crc():162–167` pads every call to four bytes. With multiple nonaligned chunks, padding is inserted inside the running CRC stream, whereas the initial file CRC pads only its end. Offline probe with `b"abcdefghij"`, chunk maximum 5: running CRC `0x63a6f628`, declared file CRC `0x3475843b`; chunk size 4 produces matching CRCs. Round nonfinal chunk sizes down to a positive multiple of four or reject incompatible capabilities before clearing the slot. This does not establish a fault for normal aligned maxima such as 448.

3. **Negotiated maximum message size is ignored during upload.** `InfoResponse` parses it, but `_upload():308–314` never accounts for the seven-byte transfer header. Offline stub advertising `max_message_size=128`, `max_chunk_size=448` emitted message lengths `[2, 17, 455, 8]`: the 455-byte transfer exceeds the advertised message limit. Packet splitting cannot repair an oversized logical message. Bound chunk payload by `min(max_chunk_size, max_message_size - 7)`, preserving CRC alignment; validate before CLEAR. Applicability depends on actual advertised capabilities; the probe deliberately uses restrictive values.

## Checks Without a Blocker

COBS escaping, XOR, terminator and high-priority deframing match the official algorithm by inspection. CRC implementation matches LEGO’s sample. CLEAR (`0x46`), upload-start (`0x0C`), transfer (`0x10`) and program-flow (`0x1E`) field order match the message definitions. CLEAR and upload-start responses are awaited before continuing. No demonstrated universal upload blocker was found.

Sources: [message layouts](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/messages.rst), [framing](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/encoding.rst), [CRC sample](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/examples/python/crc.py). Existing fake-hub CRC checks reuse production CRC, so they are not an independent CRC oracle.
