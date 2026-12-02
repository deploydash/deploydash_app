"""Minimal ELF fixtures for release-contract runpath tests."""

from __future__ import annotations

import struct
from pathlib import Path


def write_minimal_elf64(
    path: Path,
    *,
    runpath: str | None = None,
    rpath: str | None = None,
    dynamic: bool = True,
    elf_class: int = 2,
    byte_order: int = 1,
    omit: tuple = (),
    corrupt: dict | None = None,
) -> None:
    """Craft a minimal sectionless 64-bit ELF; its dynamic table lives in PT_DYNAMIC.

    omit drops dynamic tags and corrupt replaces their values, for malformed
    fixtures that must still fail closed.
    """
    dynstr = b"\x00"
    runpath_off = rpath_off = 0
    if runpath is not None:
        runpath_off = len(dynstr)
        dynstr += runpath.encode() + b"\x00"
    if rpath is not None:
        rpath_off = len(dynstr)
        dynstr += rpath.encode() + b"\x00"
    entries = []
    if dynamic:
        entries = [(5, None), (6, None)]
        if runpath is not None:
            entries.append((29, runpath_off))
        if rpath is not None:
            entries.append((15, rpath_off))
        entries.append((0, 0))
    entries = [
        (tag, corrupt[tag] if corrupt and tag in corrupt else value)
        for tag, value in entries
        if tag not in omit
    ]
    ehsize, phsize = 64, 56
    phnum = 2 if dynamic else 1
    dynamic_off = ehsize + phnum * phsize
    dynstr_off = dynamic_off + len(entries) * 16
    base = 0x400000
    total = dynstr_off + len(dynstr)
    blob = bytearray()
    blob += struct.pack(
        "<16sHHIQQQIHHHHHH",
        b"\x7fELF" + bytes([elf_class, byte_order, 1]) + bytes(9),
        2,
        62,
        1,
        0,
        ehsize,
        0,
        0,
        ehsize,
        phsize,
        phnum,
        64,
        0,
        0,
    )
    blob += struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, total, total, 0x1000)
    if dynamic:
        blob += struct.pack(
            "<IIQQQQQQ",
            2,
            4,
            dynamic_off,
            base + dynamic_off,
            base + dynamic_off,
            len(entries) * 16,
            len(entries) * 16,
            8,
        )
    for tag, value in entries:
        if corrupt and tag in corrupt:
            pass
        elif tag == 5:
            value = base + dynstr_off
        elif tag == 6:
            value = len(dynstr)
        blob += struct.pack("<qQ", tag, value)
    blob += dynstr
    path.write_bytes(bytes(blob))
