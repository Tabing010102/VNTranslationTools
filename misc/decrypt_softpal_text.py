#!/usr/bin/env python3
"""Decrypt or encrypt a SoftPal TEXT.DAT extracted from a PAC archive.

SoftPal keeps the 0x10-byte TEXT_LIST__ header clear and encrypts the
remaining complete little-endian u32 words. VNTextPatch's SoftPal reader
expects the decrypted form (GARbro's SoftPal extractor produces that form),
while a raw PAC extractor returns the encrypted form.

Usage:
    python misc/decrypt_softpal_text.py input/TEXT.DAT output/TEXT.DAT
    python misc/decrypt_softpal_text.py --encrypt input/TEXT.DAT output/TEXT.DAT
"""

from __future__ import annotations

import argparse
from pathlib import Path


FIRST_KEY = 0x084DF873
SECOND_KEY = 0xFF987DEE
HEADER_SIZE = 0x10
MAGIC_SUFFIX = b"TEXT_LIST__"


def rotate_left_byte(value: int, shift: int) -> int:
    shift %= 8
    return ((value << shift) | (value >> (8 - shift))) & 0xFF


def rotate_right_byte(value: int, shift: int) -> int:
    shift %= 8
    return ((value >> shift) | (value << (8 - shift))) & 0xFF


def decrypt(data: bytes) -> bytes:
    if len(data) < HEADER_SIZE or data[0] not in (ord("$"), ord("_")) or data[1:12] != MAGIC_SUFFIX:
        raise ValueError("input is not a SoftPal TEXT.DAT (expected $TEXT_LIST__ or _TEXT_LIST__)")

    result = bytearray(data)
    payload_end = HEADER_SIZE + ((len(result) - HEADER_SIZE) // 4) * 4
    shift = 4

    for offset in range(HEADER_SIZE, payload_end, 4):
        result[offset] = rotate_left_byte(result[offset], shift)
        shift += 1
        word = int.from_bytes(result[offset : offset + 4], "little")
        word ^= FIRST_KEY
        word ^= SECOND_KEY
        result[offset : offset + 4] = word.to_bytes(4, "little")

    return bytes(result)


def encrypt(data: bytes) -> bytes:
    if len(data) < HEADER_SIZE or data[0] not in (ord("$"), ord("_")) or data[1:12] != MAGIC_SUFFIX:
        raise ValueError("input is not a SoftPal TEXT.DAT (expected $TEXT_LIST__ or _TEXT_LIST__)")

    result = bytearray(data)
    payload_end = HEADER_SIZE + ((len(result) - HEADER_SIZE) // 4) * 4
    shift = 4

    for offset in range(HEADER_SIZE, payload_end, 4):
        word = int.from_bytes(result[offset : offset + 4], "little")
        word ^= SECOND_KEY
        word ^= FIRST_KEY
        result[offset : offset + 4] = word.to_bytes(4, "little")
        result[offset] = rotate_right_byte(result[offset], shift)
        shift += 1

    # `$` marks an encrypted TEXT.DAT. VNTextPatch changes this marker to `_`
    # after loading a decrypted copy, so restore the runtime marker on output.
    result[0] = ord("$")

    return bytes(result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encrypt", action="store_true", help="encrypt a decrypted TEXT.DAT")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    action, transform = ("encrypted", encrypt) if args.encrypt else ("decrypted", decrypt)
    output = transform(args.input.read_bytes())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(output)
    print(f"{action} {len(output)} bytes: {args.output}")


if __name__ == "__main__":
    main()
