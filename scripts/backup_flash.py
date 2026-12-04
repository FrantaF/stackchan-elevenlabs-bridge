#!/usr/bin/env python3
"""
Create a verified 16 MB full-flash backup of an M5Stack StackChan (ESP32-S3)
over USB-C before applying any OTA endpoint redirect.
"""
from __future__ import annotations

import argparse
import glob
import subprocess
import sys
from pathlib import Path

FLASH_SIZE_16MB = 0x1000000  # 16,777,216 bytes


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
    parser = argparse.ArgumentParser(description="Back up StackChan 16MB ESP32-S3 flash")
    parser.add_argument("--port", help="Serial port (auto-detected on macOS/Linux if omitted)")
    parser.add_argument("--baud", type=int, default=921600, help="Flash read baud rate (default: 921600)")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("stackchan_full_backup.bin"),
        help="Output backup path (default: stackchan_full_backup.bin)",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite existing backup file")
    args = parser.parse_args()

    if args.out.exists() and not args.force:
        print(f"Refusing to overwrite existing backup: {args.out} (pass --force to overwrite)", file=sys.stderr)
        sys.exit(1)

    port = args.port or detect_serial_port()
    if not port:
        print(
            "Could not auto-detect ESP32-S3 USB serial port. Connect a data USB-C cable to the "
            "CoreS3 head unit port and pass --port /dev/...",
            file=sys.stderr,
        )
        sys.exit(1)

    cmd = [
        sys.executable,
        "-m",
        "esptool",
        "--chip",
        "esp32s3",
        "--port",
        port,
        "--baud",
        str(args.baud),
        "read_flash",
        "0x0",
        hex(FLASH_SIZE_16MB),
        str(args.out),
    ]
    print(f"Reading 16 MB flash from {port} -> {args.out} ...")
    subprocess.run(cmd, check=True)

    actual_size = args.out.stat().st_size
    if actual_size != FLASH_SIZE_16MB:
        print(f"Backup size mismatch: expected {FLASH_SIZE_16MB} bytes, got {actual_size}", file=sys.stderr)
        sys.exit(1)

    print(f"\nVerified 16 MB backup saved to {args.out} ({actual_size:,} bytes).")
    print("Keep this file safe outside Git so you can restore factory firmware anytime.")


if __name__ == "__main__":
    main()
