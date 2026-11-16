#!/usr/bin/env python3
"""QLIE FilePackVer3.0 flavor-2 reader/rewriter.

This deliberately implements the small subset needed for a safe round-trip of
the supplied game: HashVer1.3, external key.fkey, and uncompressed output
entries.  The original hash trailer and encrypted file names are preserved;
file data is rewritten with the QLIE flavor-2 stream transform.

The format implementation follows the open-source arc_unpacker QLIE decoder
and the original exfp3/QLIE reference implementations.
"""

from __future__ import annotations

import argparse
import json
import struct
from dataclasses import dataclass
from pathlib import Path

U32 = 0xFFFFFFFF
U64 = 0xFFFFFFFFFFFFFFFF
MAGIC = b"FilePackVer3.0\0\0"
HASH_MAGIC = b"HashVer1.3"
HASH_DATA_KEY = 0x428
BPE_MAGIC = b"1PC\xff"


def _paddw(a: int, b: int) -> int:
    out = 0
    for i in range(4):
        av = (a >> (16 * i)) & 0xFFFF
        bv = (b >> (16 * i)) & 0xFFFF
        out |= ((av + bv) & 0xFFFF) << (16 * i)
    return out & U64


def _padb(a: int, b: int) -> int:
    out = 0
    for i in range(8):
        av = (a >> (8 * i)) & 0xFF
        bv = (b >> (8 * i)) & 0xFF
        out |= ((av + bv) & 0xFF) << (8 * i)
    return out & U64


def _paddd(a: int, b: int) -> int:
    """Packed unsigned 32-bit addition (MMX PADDd semantics)."""
    low = (((a & U32) + (b & U32)) & U32)
    high = (((a >> 32) + (b >> 32)) & U32)
    return low | (high << 32)


def qlie_hash(data: bytes) -> int:
    """QLIE's 64-bit-lane/16-bit-lane checksum, returned as a DWORD.

    Entry checksums are computed over the bytes stored in the pack (after
    compression and encryption), not over the clear file contents.
    """
    key = 0
    result = 0
    for pos in range(0, len(data) - 7, 8):
        key = _paddw(key, 0x0307030703070307)
        lane = int.from_bytes(data[pos : pos + 8], "little")
        result = _paddw(result, lane ^ key)
    result ^= result >> 32
    return result & U32


def qlie_name_hash(name: bytes) -> int:
    """Name hash stored in HashVer1.3 lookup records."""
    value = 0
    for index, byte in enumerate(name, 1):
        value = (value + (byte << (index & 0xF))) & 0x3FFFFFFF
    return value


def qlie_name_bucket(name: bytes) -> int:
    """HashVer1.3 bucket (of 256) for a CP932 entry name."""
    return sum(index * byte for index, byte in enumerate(name, 1)) & 0xFF


def _crypt_hash_data(data: bytes, key: int, *, encrypt: bool) -> bytes:
    output = bytearray(data)
    state = 0xA73C5F9DA73C5F9D
    mutator = ((key + len(data)) ^ 0xFEC9753E) & U32
    mutator |= mutator << 32
    for pos in range(0, len(data) // 8 * 8, 8):
        state = _paddd(state, 0xCE24F523CE24F523) ^ mutator
        lane = int.from_bytes(output[pos : pos + 8], "little")
        output[pos : pos + 8] = (lane ^ state).to_bytes(8, "little")
        mutator = lane if encrypt else lane ^ state
    return bytes(output)


def _bpe_store(data: bytes, block_size: int = 0x1000) -> bytes:
    """Wrap data in a valid QLIE BPE stream made of identity-table blocks."""
    output = bytearray(BPE_MAGIC + struct.pack("<II", 1, len(data)))
    for pos in range(0, len(data), block_size):
        chunk = data[pos : pos + block_size]
        output += b"\xff\x80\xfe" + struct.pack("<H", len(chunk)) + chunk
    return bytes(output)


def build_hash_trailer(names: list[bytes], template_trailer: bytes) -> bytes:
    """Rebuild the HashVer1.3 name lookup table for entries in TOC order.

    The trailing 1060-byte key block is kept so the archive seed does not
    change; only its hash_size field is updated to locate the new table.
    """
    old_length = struct.unpack_from("<I", template_trailer, 28)[0]
    key_block = bytearray(template_trailer[32 + old_length :])
    buckets: list[list[tuple[int, bytes]]] = [[] for _ in range(256)]
    for index, name in enumerate(names):
        buckets[qlie_name_bucket(name)].append((index, name))

    table = bytearray()
    for bucket in buckets:
        table += struct.pack("<H", len(bucket))
        for index, name in bucket:
            table += struct.pack("<H", len(name)) + name
            table += struct.pack("<QI", index * 2, qlie_name_hash(name))
    for index in range(len(names)):
        table += struct.pack("<H", index)

    payload = _crypt_hash_data(_bpe_store(bytes(table)), HASH_DATA_KEY, encrypt=True)
    header = template_trailer[:16] + struct.pack(
        "<IIII", 256, len(names), len(names) * 2, len(payload)
    )
    struct.pack_into("<I", key_block, 32, len(header) + len(payload))
    return header + payload + bytes(key_block)


class CustomMt19937:
    """The non-standard 64-word MT used by QLIE FilePackVer3.0."""

    N = 64
    M = 39
    MATRIX_A = 0x9908B0DF
    UPPER_MASK = 0x80000000
    LOWER_MASK = 0x7FFFFFFF

    def __init__(self, seed: int):
        self.mt = [0] * self.N
        self.mti = self.N + 1
        self.init_genrand(seed)

    def init_genrand(self, seed: int) -> None:
        self.mt[0] = seed & U32
        for i in range(1, self.N):
            self.mt[i] = (
                1712438297 * (self.mt[i - 1] ^ (self.mt[i - 1] >> 30)) + i
            ) & U32
        self.mti = self.N

    def get_next_integer(self) -> int:
        if self.mti >= self.N:
            if self.mti == self.N + 1:
                self.init_genrand(5489)

            for k in range(self.N - self.M):
                y = (self.mt[k] & self.UPPER_MASK) | (
                    (self.mt[k + 1] & self.LOWER_MASK) >> 1
                )
                self.mt[k] = (
                    self.mt[k + self.M]
                    ^ y
                    ^ (self.MATRIX_A if (self.mt[k + 1] & 1) else 0)
                ) & U32

            for k in range(self.N - self.M, self.N - 1):
                y = (self.mt[k] & self.UPPER_MASK) | (
                    (self.mt[k + 1] & self.LOWER_MASK) >> 1
                )
                self.mt[k] = (
                    self.mt[k + (self.M - self.N)]
                    ^ y
                    ^ (self.MATRIX_A if (self.mt[k + 1] & 1) else 0)
                ) & U32

            k = self.N - 1
            y = (self.mt[k] & self.UPPER_MASK) | (
                (self.mt[0] & self.LOWER_MASK) >> 1
            )
            self.mt[k] = (
                self.mt[self.M - 1]
                ^ y
                # The QLIE implementation uses the pre-update last word's
                # low bit here (see arc_unpacker's mt.cc), rather than the
                # first word used by the stock MT19937 variant.
                ^ (self.MATRIX_A if (self.mt[k] & 1) else 0)
            ) & U32
            self.mti = 0

        y = self.mt[self.mti]
        self.mti += 1
        y ^= y >> 11
        y ^= (y << 7) & 0x9C4F88E3
        y ^= (y << 15) & 0xE7F70000
        y ^= y >> 18
        return y & U32

    def xor_state(self, data: bytearray) -> None:
        for i in range(min(len(data) // 4, self.N)):
            value = int.from_bytes(data[i * 4 : i * 4 + 4], "little")
            self.mt[i] = (self.mt[i] ^ value) & U32


def _crypt_flavor2(
    data: bytes,
    seed: int,
    file_name: bytes,
    key1: bytearray,
    key2: bytearray,
    *,
    encrypt: bool,
) -> bytes:
    """Encrypt or decrypt one QLIE flavor-2 data stream.

    The transform only touches complete 8-byte lanes, matching the original
    implementation.  The caller updates key1 after the pack's key-file entry;
    each entry otherwise starts with a fresh MT state.
    """
    length = len(data)
    mt_mutator = 0x85F532
    mt_seed = 0x33F641
    for index, value in enumerate(file_name):
        mt_mutator = (mt_mutator + (index & 0xFF) * (value & 0xFF)) & U32
        mt_seed = (mt_seed ^ mt_mutator) & U32

    mt_seed = (
        mt_seed
        + (
            seed
            ^ (
                7 * (length & 0xFFFFFF)
                + length
                + mt_mutator
                + (mt_mutator ^ length ^ 0x8F32DC)
            )
        )
    ) & U32
    mt_seed = (9 * (mt_seed & 0xFFFFFF)) & U32
    # Flavor 2 has no compiled key2, so it does not apply the 0x453A tweak.

    mt = CustomMt19937(mt_seed)
    mt.xor_state(key1)
    mt.xor_state(key2)

    table = []
    for _ in range(16):
        low = mt.get_next_integer()
        high = mt.get_next_integer()
        table.append(low | (high << 32))
    for _ in range(9):
        mt.get_next_integer()

    mutator = mt.get_next_integer() | (mt.get_next_integer() << 32)
    table_index = mt.get_next_integer() % len(table)
    output = bytearray(data)

    for pos in range(0, (length // 8) * 8, 8):
        mutator ^= table[table_index]
        mutator = _paddd(mutator, table[table_index])

        lane = int.from_bytes(output[pos : pos + 8], "little")
        if encrypt:
            plain = lane
            cipher = plain ^ mutator
            output[pos : pos + 8] = cipher.to_bytes(8, "little")
        else:
            plain = lane ^ mutator
            output[pos : pos + 8] = plain.to_bytes(8, "little")

        # The feedback is based on the clear data for both directions.
        mutator = _padb(mutator, plain)
        mutator ^= plain
        mutator = (mutator << 1) & 0xFFFFFFFEFFFFFFFE
        mutator = _paddw(mutator, plain)
        table_index = (table_index + 1) % len(table)

    return bytes(output)


def _decrypt_name(encoded: bytes, seed: int) -> bytes:
    key = ((seed ^ 0x3E) + len(encoded)) & 0xFF
    return bytes(
        value ^ ((((index ^ key) & 0xFF) + index) & 0xFF)
        for index, value in enumerate(encoded, 1)
    )


def _encrypt_name(clear: bytes, seed: int) -> bytes:
    # XOR is its own inverse.
    return _decrypt_name(clear, seed)


@dataclass
class Entry:
    name_encoded: bytes
    name_bytes: bytes
    name: str
    offset: int
    packed_size: int
    original_size: int
    compressed: int
    encrypted: int
    checksum: int


@dataclass
class PackInfo:
    data: bytes
    entries: list[Entry]
    trailer: bytes
    seed: int
    footer_signature: bytes


def parse_pack(path: Path) -> PackInfo:
    data = path.read_bytes()
    if len(data) < 28 or data[-28:-12] != MAGIC:
        raise ValueError(f"not FilePackVer3.0: {path}")

    count, table_offset = struct.unpack_from("<IQ", data, len(data) - 12)
    table = data[table_offset : len(data) - 28]
    pos = 0
    entries: list[Entry] = []
    for _ in range(count):
        name_size = struct.unpack_from("<H", table, pos)[0]
        pos += 2
        encoded = table[pos : pos + name_size]
        pos += name_size
        offset, packed, original, compressed, encrypted, checksum = struct.unpack_from(
            "<QIIIII", table, pos
        )
        pos += 28
        clear = _decrypt_name(encoded, 0)  # replaced after seed is known
        entries.append(
            Entry(
                encoded,
                clear,
                "",
                offset,
                packed,
                original,
                compressed,
                encrypted,
                checksum,
            )
        )

    trailer = table[pos:]
    if len(trailer) < 32 or not trailer.startswith(HASH_MAGIC):
        raise ValueError("missing HashVer1.3 trailer")
    trailer_length = struct.unpack_from("<I", trailer, 28)[0]
    hash_start = pos + 32 + trailer_length + 36
    seed = qlie_hash(table[hash_start : hash_start + 256]) & 0x0FFFFFFF

    for entry in entries:
        entry.name_bytes = _decrypt_name(entry.name_encoded, seed)
        entry.name = entry.name_bytes.decode("cp932", "replace").replace("/", "\\")

    return PackInfo(data, entries, trailer, seed, data[-28:-12])


def _source_map(root: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for path in root.rglob("*"):
        if path.is_file():
            rel = str(path.relative_to(root)).replace("/", "\\").casefold()
            result[rel] = path
    return result


def repack(original: Path, source_root: Path, fkey_path: Path, output: Path) -> dict:
    info = parse_pack(original)
    source = _source_map(source_root)
    initial_key = bytearray(fkey_path.read_bytes())
    key1 = bytearray(initial_key)
    key2 = bytearray()
    output_data = bytearray()
    new_entries: list[bytes] = []
    preserved = 0
    rewritten = 0

    for entry in info.entries:
        source_path = source.get(entry.name.casefold())
        if source_path is None:
            # arc_unpacker recursively expands .b entries.  In that case the
            # extracted directory has the children but not the original top-
            # level .b stream.  Preserve such untouched streams verbatim.
            if "pack_keyfile" in entry.name.casefold():
                raise FileNotFoundError(
                    "the pack key-file entry is missing from source: " + entry.name
                )
            raw = info.data[entry.offset : entry.offset + entry.packed_size]
            new_offset = len(output_data)
            output_data.extend(raw)
            new_entries.append(
                struct.pack("<H", len(entry.name_encoded))
                + entry.name_encoded
                + struct.pack(
                    "<QIIIII",
                    new_offset,
                    len(raw),
                    entry.original_size,
                    entry.compressed,
                    entry.encrypted,
                    entry.checksum,
                )
            )
            preserved += 1
            continue

        clear = source_path.read_bytes()
        if entry.encrypted:
            encrypted = _crypt_flavor2(
                clear,
                info.seed,
                entry.name_bytes,
                key1,
                key2,
                encrypt=True,
            )
            # Keep the original method id (3 for this game); the engine
            # selects the decryption routine from this value.
            encrypted_flag = entry.encrypted
        else:
            encrypted = clear
            encrypted_flag = 0
        new_offset = len(output_data)
        output_data.extend(encrypted)
        rewritten += 1
        new_entries.append(
            struct.pack(
                "<H",
                len(entry.name_encoded),
            )
            + entry.name_encoded
            + struct.pack(
                "<QIIIII",
                new_offset,
                len(encrypted),
                len(clear),
                0,  # write raw clear data; no BPE needed for a valid pack
                encrypted_flag,
                qlie_hash(encrypted),  # the engine verifies the stored bytes
            )
        )

        # The key entry is decrypted first using the external fkey; subsequent
        # entries use the clear key-file payload, exactly as arc_unpacker does.
        if "pack_keyfile" in entry.name.casefold():
            key1 = bytearray(clear)

    table = b"".join(new_entries) + info.trailer
    table_offset = len(output_data)
    footer = struct.pack("<16sIQ", info.footer_signature, len(info.entries), table_offset)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(bytes(output_data) + table + footer)
    return {
        "original": str(original),
        "output": str(output),
        "entries": len(info.entries),
        "seed": f"0x{info.seed:08x}",
        "table_offset": table_offset,
        "output_size": output.stat().st_size,
        "rewritten_entries": rewritten,
        "preserved_entries": preserved,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("repack")
    p.add_argument("original", type=Path)
    p.add_argument("source_root", type=Path)
    p.add_argument("fkey", type=Path)
    p.add_argument("output", type=Path)
    p = sub.add_parser("list")
    p.add_argument("pack", type=Path)
    args = parser.parse_args()

    if args.command == "list":
        info = parse_pack(args.pack)
        print(json.dumps({
            "entries": len(info.entries),
            "seed": f"0x{info.seed:08x}",
            "files": [e.name for e in info.entries],
        }, ensure_ascii=False, indent=2))
        return 0

    result = repack(args.original, args.source_root, args.fkey, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
