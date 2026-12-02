# STOP Protocol Check — AURA 1.8.149

Scope: static review of `app/lego_protocol.py` and `app/robot_connection.py`, official LEGO documentation, and offline mocked responses. No BLE scan, connection, upload, or live application API calls; no production edits.

## Findings

1. **STOP enum, slot, and response layout are correct.** LEGO specifies ProgramFlowRequest ID 30 (`0x1e`), followed by action and slot as uint8; Start=`0x00`, Stop=`0x01`. ProgramFlowResponse is ID 31 (`0x1f`) plus one status byte: Acknowledged=`0x00`, Not Acknowledged=`0x01`. Slots are explicitly indexed **0–19**, so receiver slot 19 is legal. The implementation at `lego_protocol.py:196–199` produces `1e 01 13` for STOP slot 19, matching LEGO's example serializer. `robot_connection.py:323–333` correctly distinguishes exact `1f 01` from malformed responses. There is no basis here for swapping action values, removing the slot field, or changing slot 19.

2. **Idle/slot-specific STOP semantics are undocumented in the reviewed sources.** The message reference, enums, glossary, and example serializer do not state whether STOP on an idle hub must ACK/NACK, whether the supplied slot must match the running program, or whether NACK establishes that motors/programs stopped. The comment at `robot_connection.py:579` is therefore a hypothesis, not a LEGO guarantee. AURA firmware 1.8.149's reported NACK does not establish its cause. Keep progress wording conditional; never interpret this NACK as confirmed idle or successful STOP. The reviewed material also does not establish compatibility for this particular firmware version.

3. **The typed exception is narrowly scoped as intended.** Only preparatory receiver upload (`robot_connection.py:576–583`) catches `ProgramStopRejected` and continues. Upload, START, READY, configuration ACK, and telemetry remain required. Other STOP failures continue to propagate; ordinary stop/run/restart paths do not contain that exception allowance. Offline verification passed six mocked responses: `1f 00` → success; `1f 01` → `ProgramStopRejected`; truncated `1f`, unknown status `1f 02`, trailing-byte `1f 01 00`, and wrong ID `20 01` → `HubError`. Also verified START/STOP slot-19 payloads, STOP framing round-trip, and 17-byte INFO layout. Hardware behavior was not tested.

## Official Evidence

All sources pinned to repository commit `446549146df626f5d7f332b0ea3cd0205ce23711`:

- [Message layouts](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/messages.rst)
- [Program Action / Response Status enums](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/enums.rst)
- [Program-slot definition](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/docs/source/glossary.rst)
- [Official Python serializers](https://github.com/LEGO/spike-prime-docs/blob/446549146df626f5d7f332b0ea3cd0205ce23711/examples/python/messages.py)
