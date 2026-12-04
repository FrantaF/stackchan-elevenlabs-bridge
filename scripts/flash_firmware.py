#!/usr/bin/env python3
"""
Validate and flash a patched OTA partition image (or restore a full 16 MB backup)
to an M5Stack StackChan (ESP32-S3).
"""
from __future__ import annotations

import argparse
import glob
import subprocess
import sys
from pathlib import Path

SLOT_OFFSETS = {
    "ota_0": 0x20000,
    "ota_1": 0x510000,
}
APP_PARTITION_SIZE = 0x4F0000  # 5,177,344 bytes
FULL_FLASH_SIZE = 0x1000000    # 16,777,216 bytes


def detect_serial_port() -> str | None:
    patterns = [
        "/dev/cu.usbmodem*",
        "/dev/cu.usbserial*",
        "/dev/ttyACM*",
        "/dev/ttyUSB*",
    ]
    for pattern in patterns:
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[0]
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate and flash StackChan firmware image")
    parser.add_argument("--image", required=True, type=Path, help="Path to patched_ota.bin (or full backup with --restore)")
    parser.add_argument("--slot", choices=["ota_0", "ota_1"], help="Target OTA slot printed by patch_firmware.py")
    parser.add_argument("--offset", help="Explicit hex flash offset (e.g. 0x510000); overrides --slot")
    parser.add_argument("--restore", action="store_true", help="Restore a full 16 MB factory backup at 0x0")
    parser.add_argument("--port", help="Serial port (auto-detected on macOS/Linux if omitted)")
    parser.add_argument("--baud", type=int, default=921600, help="Flash write baud rate (default: 921600)")
    args = parser.parse_args()

    if not args.image.exists():
        print(f"Image not found: {args.image}", file=sys.stderr)
        sys.exit(1)

    img_size = args.image.stat().st_size

    if args.restore:
        if img_size != FULL_FLASH_SIZE:
            print(
                f"--restore requires a full 16 MB backup ({FULL_FLASH_SIZE} bytes), got {img_size}",
                file=sys.stderr,
            )
            sys.exit(1)
        flash_offset = "0x0"
    else:
        if img_size != APP_PARTITION_SIZE:
            print(
                f"Expected an OTA app partition image ({APP_PARTITION_SIZE} bytes), got {img_size}. "
                "Use --restore for full 16 MB backups.",
                file=sys.stderr,
            )
            sys.exit(1)
        if args.offset:
            flash_offset = args.offset
        elif args.slot:
            flash_offset = hex(SLOT_OFFSETS[args.slot])
        else:
            print("Specify either --slot (ota_0 or ota_1) or --offset (e.g. 0x510000)", file=sys.stderr)
            sys.exit(1)

        # Verify ESP32-S3 XOR checksum & SHA-256 digest before touching hardware
        verify_cmd = [sys.executable, "-m", "esptool", "--chip", "esp32s3", "image_info", str(args.image)]
        print(f"Verifying image checksum & SHA-256 for {args.image} ...")
        res = subprocess.run(verify_cmd, capture_output=True, text=True)
        if res.returncode != 0 or "(invalid)" in res.stdout.lower():
            print(res.stdout, file=sys.stderr)
            print(res.stderr, file=sys.stderr)
            print("Aborting flash: image checksum or SHA-256 validation failed.", file=sys.stderr)
            sys.exit(1)
        print("Image checksum and SHA-256 verified (valid).")

    port = args.port or detect_serial_port()
    if not port:
        print("Could not auto-detect ESP32-S3 USB serial port. Pass --port /dev/...", file=sys.stderr)
        sys.exit(1)

    write_cmd = [
        sys.executable,
        "-m",
        "esptool",
        "--chip",
        "esp32s3",
        "--port",
        port,
        "--baud",
        str(args.baud),
        "write_flash",
        flash_offset,
        str(args.image),
    ]
    print(f"Flashing {args.image} to {flash_offset} on {port} ...")
    subprocess.run(write_cmd, check=True)
    print("\nFlash complete! Disconnect the CoreS3 USB-C cable so the head servos move freely.")


if __name__ == "__main__":
    main()
