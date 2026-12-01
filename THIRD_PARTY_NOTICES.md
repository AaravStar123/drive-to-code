# Third-party notices

## LEGO SPIKE Prime protocol documentation and examples

`app/lego_protocol.py` adapts the COBS encoding/decoding, framing, CRC and
message layouts from the official LEGO documentation and example code:

- Repository: https://github.com/LEGO/spike-prime-docs
- Commit used: `446549146df626f5d7f332b0ea3cd0205ce23711` (2024-03-04)
- Files: `examples/python/cobs.py`, `crc.py`, `messages.py`, `docs/source/*.rst`
- Copyright 2024 The LEGO Group
- License: Apache License 2.0, with section 6 (Trademarks) replaced by LEGO's
  wording. The license does not grant permission to use the LEGO Group's
  trademarks except for reasonable and customary use in describing the origin
  of the work. Full text: https://github.com/LEGO/spike-prime-docs/blob/main/LICENSE

LEGO, SPIKE and the LEGO logo are trademarks of the LEGO Group. This project
is not made, endorsed or supported by the LEGO Group.

## Python packages (installed by pip, not bundled)

| Package | Version | License |
|---|---|---|
| aiohttp | 3.14.5 | Apache-2.0 |
| bleak | 3.1.0 | MIT |
| pyserial | 3.5 | BSD-3-Clause |
| pytest | 9.1.1 (tests only) | MIT |
| pytest-asyncio | 1.5.0 (tests only) | Apache-2.0 |

## Community references (no code copied)

The hub-side call `hub.config['module_tunnel']` (with `.send()` and
`.callback()`) is not documented by LEGO. Its use was learned from these
open-source projects, which drive stock HubOS 3 hubs the same way:

- MilanLempera/spike-web-app (Web Bluetooth proof of concept)
- Zylex2902/RemoteHub (browser remote; notes the call is undocumented)
- DinoLL288/spike-keyboard-controller-app (WASD controller)

OranPie/spike3 (MIT) was inspected while researching but none of its code is used.
