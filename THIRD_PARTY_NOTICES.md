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

## FLL field reference images

The selectable field images in `app/web/mats/` were retrieved from the public
[RoboVibe mission planner](https://robovibe.afarago.hu/mission) on 2026-12-08:

| Local file | Source |
|---|---|
| `fll2025.png` | https://robovibe.afarago.hu/config-runtime/fll2025/map.png |
| `fll2026founders.png` | https://robovibe.afarago.hu/config-runtime/fll2026founders/map.png |
| `fll2026future.webp` | https://robovibe.afarago.hu/config-runtime/fll2026future/map.png |

The Future Edition source is WebP despite its `.png` URL; the local extension
matches its actual format. These original images are bundled unchanged for offline display.
The catalog and centimeter dimensions follow RoboVibe's map selector and
millimeter SVG view boxes (2362 × 1143; Future Edition 1207 × 1143).
Future Edition is identified as a preview in the source planner.

Credit: RoboVibe / Attila Faragó for the published map assets; FIRST and the
LEGO Group retain rights in their field artwork, marks, and logos. These images
are third-party materials, not original artwork of this project. The field
selector and canvas integration are implemented independently.

### Full-color mats and mission photos

The full-color UNEARTHED and BIOGLOW Founders backgrounds come from page 8 of
FIRST's official Robot Game Rulebooks. The printed mat is perspective-corrected
to 2000 × 1143 pixels, then placed between 181-pixel home strips in a
2362 × 1143 reference image. Source corner coordinates (upper-left, lower-left,
lower-right, upper-right) in the extracted images are `(175,60), (175,525),
(990,531), (991,67)` for UNEARTHED and `(247,74), (247,1011), (1885,1011),
(1885,74)` for BIOGLOW. Backgrounds are encoded as WebP for local/offline use.

- https://firstinspires.blob.core.windows.net/fll/challenge/2025-26/fll-challenge-unearthed-rgr.pdf
- https://firstinspires.blob.core.windows.net/fll/challenge/2026-27/fll-challenge-bioglow-rgr.pdf
- Mission thumbnails: the corresponding official `fll-challenge-unearthed-field-setup-reference-guide.pdf`
  and `fll-challenge-bioglow-field-setup-reference-guide.pdf` in those season directories.
- Future Edition mission names, scoring, and thumbnails:
  https://firstinspires.blob.core.windows.net/fll/futureedition/3-8/fll-future-3-8-bioglow-game-missions.pdf
- Future Edition model positions:
  https://firstinspires.blob.core.windows.net/fll/futureedition/3-8/fll-future-3-8-bioglow-field-map.pdf

Copyright FIRST and the LEGO Group. These materials remain third-party artwork.

### 3D mission models and reference placement data

`app/web/mats/models/` contains 35 GLB assets served by RoboVibe from
`https://robovibe.afarago.hu/config-runtime/fll2025/` and
`https://robovibe.afarago.hu/config-runtime/fll2026founders/`.
`mission-data.json` records the public planner's model locations, rotations,
offsets and scoring descriptions, converted from millimeters to centimeters.
Assets/data were retrieved on 2026-12-08. Credit: RoboVibe / Attila Faragó and
the original mission-model designers. The source models are bundled unchanged.
The 2D/3D renderer, camera controls integration, hover UI and robot sizing are
independently implemented for this app.

### Three.js and Draco

- Three.js **0.182.0**, copyright 2010–2026 Three.js authors, MIT license:
  `app/web/vendor/three/LICENSE`. Files were obtained from the published npm
  package. Add-on import paths are adjusted for local static serving.
- Draco decoder, copyright Google Inc., Apache License 2.0:
  `app/web/vendor/three/draco/LICENSE`. Distributed with Three.js's GLTF decoder
  assets to load the Draco-compressed mission models entirely offline.

### Browser Python runtime

The hosted build loads **Pyodide 0.28.3** from its published jsDelivr distribution
(`https://cdn.jsdelivr.net/pyodide/v0.28.3/full/`). Pyodide is MPL-2.0; CPython
and its standard library retain their respective Python Software Foundation
licenses. Runtime project and notices: https://github.com/pyodide/pyodide.
The application's own Python source is bundled for execution in the browser.
