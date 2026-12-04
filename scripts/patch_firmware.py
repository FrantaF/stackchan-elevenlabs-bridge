#!/usr/bin/env python3
"""
Inspect an M5Stack StackChan 16MB full-flash backup, detect the active OTA slot
(ota_0 vs ota_1), redirect the XiaoZhi OTA discovery endpoint to a local bridge,
and recalculate the ESP32-S3 XOR checksum and SHA-256 validation digest.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import zlib
from pathlib import Path

OTA_URL_PREFIX = b"https://" + b"api.tenclass.net/xiaozhi/ota/"
EZDATA_PREFIX = b"https://ezdata2"
TELEMETRY_WS_PREFIX = b"ws://" + b"47.113.125.164:12800"


def parse_partitions(flash: bytes) -> dict[str, tuple[int, int]]:
    parts: dict[str, tuple[int, int]] = {}
    for off in range(0x8000, 0x8C00, 32):
        entry = flash[off : off + 32]
        if entry[:2] != b"\xaa\x50":
            break
        _, _, offset, size, raw_name = struct.unpack("<BBII16s", entry[2:28])
        name = raw_name.split(b"\x00")[0].decode("utf-8", errors="replace")
        parts[name] = (offset, size)
    return parts


def detect_active_ota_slot(flash: bytes, otadata_offset: int) -> str:
    """ESP-IDF otadata selection: highest valid CRC32 sequence number -> (seq - 1) % 2."""
    valid_seqs: list[int] = []
    for sector in (0, 1):
        sec_off = otadata_offset + sector * 0x1000
        seq = struct.unpack_from("<I", flash, sec_off)[0]
        stored_crc = struct.unpack_from("<I", flash, sec_off + 28)[0]
        calc_crc = zlib.crc32(flash[sec_off : sec_off + 4], 0xFFFFFFFF)
        if seq != 0xFFFFFFFF and stored_crc == calc_crc:
            valid_seqs.append(seq)
    if not valid_seqs:
        return "ota_0"
    active_idx = (max(valid_seqs) - 1) % 2
    return f"ota_{active_idx}"


def patch_app_image(app_bytes: bytes, target_ota_url: bytes, block_m5_cloud: bool) -> bytearray:
    data = bytearray(app_bytes)
    replacements: list[tuple[bytes, bytes]] = [(OTA_URL_PREFIX, target_ota_url)]
    if block_m5_cloud:
        replacements.extend([
            (EZDATA_PREFIX, b"http://" + b"127.0.0.1/"),
            (TELEMETRY_WS_PREFIX, b"ws://" + b"127.0.0.1:1/"),
        ])

    for prefix, new_val in replacements:
        idx = data.find(prefix)
        if idx == -1:
            raise ValueError(f"Could not locate string starting with {prefix!r}")
        end = data.find(b"\x00", idx)
        orig_len = end - idx
        if len(new_val) >= orig_len:
            raise ValueError(
                f"Replacement URL {new_val.decode()!r} ({len(new_val)}B) must be shorter "
                f"than original ({orig_len}B) to preserve null termination."
            )
        old_str = data[idx:end].decode("utf-8", errors="replace")
        data[idx:end] = new_val + b"\x00" * (orig_len - len(new_val))
        print(f"Patched {idx:#08x}: {old_str} -> {new_val.decode()}")

    magic, seg_count, _, _, _ = struct.unpack_from("<BBBBI", data, 0)
    if magic != 0xE9 or data[23] != 1:
        raise ValueError("Invalid ESP32-S3 image header or missing appended SHA-256 flag")

    pos = 24
    checksum = 0xEF
    for _ in range(seg_count):
        _, seg_len = struct.unpack_from("<II", data, pos)
        pos += 8
        for b in data[pos : pos + seg_len]:
            checksum ^= b
        pos += seg_len

    pos += (16 - ((pos + 1) % 16)) % 16
    data[pos] = checksum
    checksum_end = pos + 1
    data[checksum_end : checksum_end + 32] = hashlib.sha256(data[:checksum_end]).digest()
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description="Patch StackChan OTA endpoint for local bridge")
    parser.add_argument("--backup", required=True, type=Path, help="Path to 16MB full flash backup")
    parser.add_argument("--ip", required=True, help="Local IP address of the host running bridge.py")
    parser.add_argument("--port", type=int, default=8000, help="Bridge HTTP/WS port (default: 8000)")
    parser.add_argument("--slot", choices=["auto", "ota_0", "ota_1"], default="auto")
    parser.add_argument("--keep-m5-cloud", action="store_true", help="Keep M5Stack EzData mobile app endpoints")
    parser.add_argument("--out", type=Path, default=Path("patched_ota.bin"), help="Output patched binary")
    args = parser.parse_args()

    flash = args.backup.read_bytes()
    parts = parse_partitions(flash)
    slot = detect_active_ota_slot(flash, parts["otadata"][0]) if args.slot == "auto" else args.slot
    offset, size = parts[slot]
    print(f"Detected active OTA partition: {slot} (offset={offset:#x}, size={size:#x})")

    target_url = f"http://{args.ip}:{args.port}/ota/".encode("ascii")
    patched = patch_app_image(flash[offset : offset + size], target_url, block_m5_cloud=not args.keep_m5_cloud)
    args.out.write_bytes(patched)
    print(f"\nWrote {args.out} ({len(patched)} bytes).")
    print(f"Flash with:\n  python3 scripts/flash_firmware.py --image {args.out} --slot {slot}")
    print(f"Verify after boot that bridge.py logs: running_slot={slot}")


if __name__ == "__main__":
    main()
