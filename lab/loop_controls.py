# SPDX-License-Identifier: GPL-3.0-only
"""FX Loop parameter descriptors on the two MP-300 research bases.

Offsets are for the unmodified 2.5.0 payload. The Dubshift 1.1 copy of
the ARM data moves by 0x580 but its runtime addresses are identical.
No persistent firmware, device or user bank I/O.
"""

import struct

from compatibility import monitor_preset
from control import (
    COMMAND,
    HEADER,
    PRESET,
    SCENE,
    SEND,
    STEP,
    Controller,
    check,
    word,
)
from signal_path import parcel, segments, wide
from unicorn.arm_const import UC_ARM_REG_S0

FX = 0x06000000
SCATTER = 0x4430C
RAM_DELTA = 0x80E00000 - SCATTER
NAMES = ("Type", "Send Level", "Return Level", "Mix", "SEND L/R", "Mon Bass")
# lower, upper, default, increment
RANGES = (
    (0, 2, 0, 1),
    (-61, 20, 0, 1),
    (-61, 20, 0, 1),
    (0, 100, 50, 1),
    (0, 1, 0, 1),
    (0, 100, 50, 1),
)
FX_POS = 3
GATE = 0x1A0
BASS = 0x1A4


def shift(img):
    s = HEADER + word(img, 4) + 0x198 - SCATTER
    check(s in (0, 0x580), "ARM scatter position")
    return s


def control_changes(img):
    """Grow only the descriptor for algorithm zero, group FX LOOP.

    Store six short arrays and the two labels in the zero tail of the
    group's name-pointer array (70 entries, only one algorithm).
    """
    offset = shift(img)

    def existing(pos, n):
        return img[pos + offset : pos + offset + n]

    edits = {}

    def put(pos, value, prior):
        check(
            len(value) == len(prior) and existing(pos, len(value)) == prior,
            f"Unexpected FX Loop table at {pos:#x}",
        )
        edits[pos + offset] = value

    def u32(v):
        return struct.pack("<I", v)

    def ptr(pos):
        return u32(pos + RAM_DELTA)

    check(existing(0xA8810, 8) == struct.pack("<II", 1, FX), "Unexpected FX Loop group")
    check(existing(0xA9094, 69 * 4) == bytes(69 * 4), "Occupied name table tail")
    check(existing(0xDF058, 4) == u32(FX), "Algorithm lookup")
    # Each of the seven routing effects also has a fixed row of 31 parameters.
    put(0xA8A8C, b"\x06\x00", b"\x04\x00")
    put(0xDF0AC, b"\x06\x00", b"\x04\x00")
    start = 0xA9100
    switch, level = start + 132, start + 144
    fields = (
        (0xA8974, 0xA91A8, struct.pack("<2h", 4, 5)),
        (0xA8C30, 0xA91B0, struct.pack("<2f", 1, 1)),
        (0xA8D48, 0xA91C0, struct.pack("<2f", 0, 0)),
        (0xA8E60, 0xA91D0, struct.pack("<2f", 1, 100)),
        (0xA8F78, 0xA91E0, struct.pack("<2f", 0, 50)),
        (0xA9090, 0xA91F0, ptr(switch) + ptr(level)),
    )
    arrays = bytearray()
    for pointer, prev, extra in fields:
        new = start + len(arrays)
        put(pointer, ptr(new), ptr(prev))
        arrays += existing(prev, 2 * len(extra)) + extra
        if pointer == 0xA9090:
            put(0xDF090, ptr(new), ptr(0xDFE4C))
    check(len(arrays) == 132, "Bad layout")
    for name in NAMES[4:]:
        arrays += name.encode("ascii").ljust(12, b"\x00")
    check(start + len(arrays) <= 0xA91A8, "FX Loop table overflow")
    put(start, bytes(arrays), bytes(len(arrays)))
    for pos, column in [(0xDF0BC, 0), (0xDF420, 1), (0xDF784, 2)]:
        put(pos + 16, struct.pack("<2f", *(p[column] for p in RANGES[4:])), bytes(8))
    # Reuse the pedal's own Off/On (Master Sum) and integer (Mix) formatters.
    put(0xDFAE8 + 16, existing(0xDFD6C, 4) + existing(0xDFAF4, 4), bytes(8))
    return edits


def ui_test(img):
    cpu = Controller(img)

    def get(addr, *args):
        return cpu.call(RAM_DELTA + addr, *args)[0]

    def val(addr, *args):
        get(addr, *args)
        return struct.unpack("<f", struct.pack("<I", cpu.u.reg_read(UC_ARM_REG_S0)))[0]

    def string(cpu, ptr):
        return bytes(cpu.u.mem_read(ptr, 32)).split(b"\0")[0].decode("ascii")

    check(
        get(0x666AC, 0, 0) == 6 and get(0x658B4, 0) == 1 and get(0x64A7C, 0, 0) == FX,
        "FX group lookup",
    )
    labels = []
    for i, (expected, bounds) in enumerate(zip(NAMES, RANGES)):
        label = string(cpu, get(0x65E48, 0, 0, i))
        check(label == expected, "FX label")
        check(get(0x69CC4, 0, 0, i) == i and get(0x68D0C, 0, 0, i) == i, "ID mapping")
        check(
            tuple(val(addr, 0, 0, i) for addr in (0x6ADE4, 0x6A5BC, 0x69568, 0x6B880))
            == bounds,
            "Group bounds",
        )
        check(
            tuple(val(addr, FX, i) for addr in (0x71A84, 0x719D8, 0x7186C))
            == bounds[:3],
            "Algorithm bounds",
        )
        labels.append(label)
    fmt = Controller(img, ui_float64=True)
    for i, values in [(4, ["Off", "On"]), (5, [str(x) for x in range(101)])]:
        for value, expected in enumerate(values):
            fmt.u.reg_write(
                UC_ARM_REG_S0, struct.unpack("<I", struct.pack("<f", value))[0]
            )
            ptr = fmt.call(RAM_DELTA + 0x6C4BC, 0, 0, i)[0]
            check(string(fmt, ptr) == expected, f"Formatter {i}/{value}")
    return {
        "names": labels,
        "switch": ["Off", "On"],
        "default": ["Off", 50],
        "formatted_values": 103,
        "formatter_only": "Thumb/VFP-DP model (A15)",
        "display_tested": False,
    }


def verify_update_path(img):
    """Trace the DSP handler for the 124-byte single-slot update (static)."""

    def immediate(at, opcode):
        check(parcel(img, at) == opcode, "Handler instruction")
        return wide(img, at + 2)

    request = 0x3001000A
    base = immediate(0xA80DA8, 0xF02)
    check(
        base == 0x30010002 and immediate(0xA80DB8, 0xF02) == (-base & 0xFFFFFFFF),
        "DSP message range",
    )
    table = immediate(0xA80DD6, 0xF14)
    entry = table + 4 * (request - base)
    [at] = [
        pos + entry - addr
        for kind, addr, pos, n in segments(img)
        if kind == "block" and addr <= entry and entry + 4 <= addr + n
    ]
    handler = 0x897128 + 2 * (word(img, at) - 0x800000)
    check(
        handler == 0xA81986
        and immediate(handler, 0xF08) == 0x2C4AFC
        and wide(img, handler + 6) == 0x0F8C007C,
        "DSP FX update dispatcher",
    )
    check(
        wide(img, 0xA819A8) == 0x0F82007C
        and immediate(0xA819AC, 0xF13) == 0x2C4B0C
        and immediate(0xA819B2, 0x1A51) == 0x2C4AFC
        and wide(img, 0xA819B8) == 0x01970212,
        "Slot * 124",
    )
    active = immediate(0xA819C0, 0x160C) + immediate(0xA819C6, 0x163D)
    staged = immediate(0xA81A44, 0x1604) + immediate(0xA81A4A, 0x1604)
    check((active, staged) == (0x25C6A8 + 28, 0x25CDE4 + 28), "Parameter pointers")
    # 12 copies of two 32-bit floats, followed by one scalar.
    for begin, src, dst, tail, last in (
        (0xA819D8, 0x667E113F, 0x64FE113F, 0xA81A40, 0x979295B2),
        (0xA81A58, 0x6A7E113F, 0x68FE113F, 0xA81AC6, 0x9B9299B2),
    ):
        check(
            all(
                wide(img, begin + 8 * k) == src and wide(img, begin + 8 * k + 4) == dst
                for k in range(12)
            )
            and wide(img, tail) == last,
            "25 parameter copy",
        )
    check(
        active + FX_POS * STEP + 16 == 0x25C848
        and active + FX_POS * STEP + 20 == 0x25C84C,
        "FX controls",
    )
    return {
        "command": hex(request),
        "handler": hex(handler),
        "copied_values": 25,
        "active": [hex(active + FX_POS * STEP + j) for j in (16, 20)],
        "staging": [hex(staged + FX_POS * STEP + j) for j in (16, 20)],
        "handler_checked_statically": True,
    }


def control_packets(img, bank, *, dual=False):
    """Run stock ARM functions on a synthetic preset, including the update path."""
    cpu = Controller(img)
    p = monitor_preset(cpu, bank, dual=dual)
    template = cpu.packet(p)
    slot = p[0x83 + FX_POS]
    check(slot == 11 and p[0x91 + slot] == 14, "Expected remapped FX Loop")
    pos = 0xD8 + slot * 100 + 16
    current = bytearray(template)
    packets = []
    for on, bass in [(0, 50)] + [(1, x) for x in range(101)] + [(0, 100)]:
        struct.pack_into("<ff", p, pos, on, bass)
        full = cpu.packet(p)
        expected = bytearray(template)
        struct.pack_into("<ff", expected, GATE, on, bass)
        check(full == expected, "Other fields changed with monitor settings")
        # Deliberately leave the previous command in RAM to test the live edit.
        cpu.u.mem_write(COMMAND, bytes(current))
        cpu.u.mem_write(PRESET, bytes(p))
        cpu.u.mem_write(SCENE, bytes([0]))
        args = cpu.call(0x4318 - HEADER, PRESET, slot, stop=SEND)
        check(args[:3] == [0x3001000A, 0x2000CAA8, STEP], "Unexpected FX change")
        blob = cpu.u.mem_read(args[1], STEP)
        index = parcel(blob, 0)
        check(index == FX_POS, "Slot vs storage ID")
        offset = 28 + STEP * index
        current[offset : offset + 100] = blob[16:116]
        check(
            current == full == cpu.u.mem_read(COMMAND, len(full)),
            "Edit vs full preset mismatch",
        )
        packets.append(bytes(current))
    return packets
