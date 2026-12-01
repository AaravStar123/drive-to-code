"""Command line helpers for the hub (used by the scripts/*.bat files).

    python -m app.hub_tools scan
    python -m app.hub_tools upload  [--hub ADDRESS|COMx] [--slot N]
    python -m app.hub_tools start   [--hub ADDRESS|COMx] [--slot N]
    python -m app.hub_tools stop    [--hub ADDRESS|COMx] [--slot N]

Close the FLL Drive Recorder app and the LEGO SPIKE App first: only one
program can be connected to the hub at a time.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.robot_connection import BleTransport, HubConnection, SerialTransport, receiver_source  # noqa
from app.settings import Settings  # noqa


async def pick_hub(address: str | None) -> str:
    if address:
        return address
    print("Scanning for SPIKE hubs for 5 seconds (press the hub's Bluetooth button)...")
    hubs = await BleTransport.scan(5.0)
    if not hubs:
        raise SystemExit("No SPIKE hub found. Is it on, with the Bluetooth light blinking?")
    for i, h in enumerate(hubs):
        print(f"  [{i}] {h['name']}  {h['address']}  signal {h['rssi']}")
    if len(hubs) == 1:
        return hubs[0]["address"]
    choice = input("Which hub? number: ").strip()
    return hubs[int(choice)]["address"]


async def main(argv=None):
    ap = argparse.ArgumentParser(prog="hub_tools")
    ap.add_argument("action", choices=["scan", "upload", "start", "stop"])
    ap.add_argument("--hub", help="BLE address, or COM port for USB (experimental)")
    ap.add_argument("--slot", type=int, help="program slot 0-19 (default: receiver slot in config.json)")
    a = ap.parse_args(argv)
    settings = Settings()
    if a.action == "scan":
        for h in await BleTransport.scan(5.0):
            print(f"{h['name']}  {h['address']}  signal {h['rssi']}")
        return
    slot = a.slot if a.slot is not None else int(settings.section("hub")["receiver_slot"])
    address = await pick_hub(a.hub)
    transport = SerialTransport(address) if re.match(r"^(COM\d+|/dev/)", address, re.I) else BleTransport(address)
    hub = HubConnection(transport)
    print(f"Connecting to {address}...")
    await hub.connect(battery_interval_ms=0)
    print(f"Connected: {hub.hub_name}, firmware {hub.info.firmware}, "
          f"max packet {hub.info.max_packet_size}, max chunk {hub.info.max_chunk_size}")
    hub.on_console = lambda s: print("hub:", s.strip())
    try:
        if a.action == "upload":
            src = receiver_source(settings)
            await hub.stop_program(slot)
            await hub.upload(src, slot, progress=lambda f: print(f"\r  uploading {f * 100:5.1f}%", end=""))
            print(f"\nReceiver uploaded to slot {slot} ({len(src)} bytes). Not started.")
        elif a.action == "start":
            await hub.start_program(slot)
            print(f"Started slot {slot}. The hub shows an arrow when the receiver runs.")
            await asyncio.sleep(1.0)
        elif a.action == "stop":
            await hub.stop_program(slot)
            print(f"Stopped slot {slot}.")
    finally:
        await hub.close()


if __name__ == "__main__":
    asyncio.run(main())
