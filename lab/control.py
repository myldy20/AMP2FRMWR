"""In-memory MP-300 controller experiments. No USB, updater or output image."""

import struct
import zipfile
from hashlib import sha256
from pathlib import Path

import lzokay
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_A15,
    UC_CPU_ARM_CORTEX_M7,
)

VERSIONS = {
    "stock": (
        "dfcab131ad0336a5a61f20a4add21ae7615dde5535e6400df5c466764d4877e5",
        "3cbc6839ae70e084789162dd4a3aa3d32d9dfcea16c14e7b469e02c4fc795f25",
    ),
    "dub11": (
        "11b40ea6da64a98008cf6144daa4744207a5dbf905455ae520f2920fc6bfac51",
        "93ec7dd79ab09d7c0a913750de84adbf810542bff711cd455e0b402883d086eb",
    ),
}
PRESET, COST, COMMAND = 0x20006880, 0x200067CC, 0x2000945C
SCENE, EXIT, HEADER = 0x200102F1, 0x70000, 0x1C
SEND = 0x3A64 - HEADER
STEP = 124


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def word(data, i):
    return struct.unpack_from("<I", data, i)[0]


def short(data, i):
    return struct.unpack_from("<h", data, i)[0]


def load(path, version):
    p = Path(path)
    check(p.stat().st_size < 32_000_000, "Input too large")
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            entries = [
                e
                for e in z.infolist()
                if e.filename.lower().endswith(".bin")
                and 10_000_000 <= e.file_size < 13_000_000
            ]
            check(len(entries) == 1, "Expected one MP-300 .bin file")
            data = z.read(entries[0])
    else:
        data = p.read_bytes()
    check(
        digest(data) == VERSIONS[version][0],
        f"Unknown {version} file. No emulation performed",
    )
    image = lzokay.decompress(data[0x7C:], word(data, 0x24))
    check(digest(image) == VERSIONS[version][1], "Unexpected image")
    first, length = struct.unpack_from("<II", data, 0x60)
    check((first, length) == (0x4943C0, 99 * 1024), "Wrong factory bank")
    patches = []
    for off in range(first, first + length, 1024):
        n = word(image, off + 4)
        check(0 < n <= 1004, "Invalid preset size")
        p = lzokay.decompress(image[off + 20 : off + 20 + n], 8700)
        check(
            len(p) == 8700 and sorted(p[0x83:0x8F]) == list(range(12)), "Unknown preset"
        )
        patches.append(p)
    return image, patches


def arm_changes(image, width, *, ordinal=True):
    """Retain the special token 6 for end-of-A. Change physical indices, not tokens."""
    check(width in (6, 7, 8, 9), "Unsupported width")
    edits = {}
    for group, reg, start, dest in [
        (
            (0x43CB0, 0x43CBA, 0x43D28, 0x43D8C, 0x43DE8, 0x43E12),
            5,
            0x36C,
            0x84 + STEP * width,
        ),
        ((0x43D02, 0x43DEC, 0x43E16), 6, 0x2F2, 0x86 + STEP * (width - 1)),
    ]:
        for off in group:
            check(
                struct.unpack_from("<HH", image, off) == (0xF8A3, (reg << 12) | start),
                "STRH mismatch",
            )
            edits[off + 2] = struct.pack("<H", (reg << 12) | dest)
    if ordinal:
        for off, upper in (
            (0x43E20, 0x21),
            (0x43E4C, 0x29),
            (0x43E64, 0x21),
            (0x43E7C, 0x2A),
            (0x43E92, 0x2A),
        ):
            check(image[off : off + 2] == bytes([6, upper]), "Ordinal opcode mismatch")
            edits[off] = bytes([width])
    return edits


def in_memory(image, edits):
    result = bytearray(image)
    for pos, payload in edits.items():
        check(0 < pos < len(result) - len(payload), "Range")
        result[pos : pos + len(payload)] = payload
    return bytes(result)


def topology(p, split, mix):
    q = bytearray(p)
    struct.pack_into("<bb", q, 0x1E58, split, mix)
    struct.pack_into(
        "<4h",
        q,
        0x1C90,
        0,
        5 if split == 6 else (6 if split >= 0 else 0),
        2 if split == 6 else 0,
        3 if mix >= 0 else 0,
    )
    return bytes(q)


def markers(packet):
    return [
        (short(packet, 0x84 + STEP * i), short(packet, 0x86 + STEP * i))
        for i in range(12)
    ]


def order(packet):
    return [short(packet, 0x80 + STEP * i) for i in range(12)]


def strip_routing(packet):
    out = bytearray(packet)
    for i in range(12):
        out[0x80 + STEP * i : 0x88 + STEP * i] = bytes(8)
    # Scheduler metadata for the complete packet, split, and mixer.
    for lo, hi in ((0x8, 0xC), (0x606, 0x60C), (0x622, 0x628)):
        out[lo:hi] = bytes(hi - lo)
    return out


def trace_ir(u, io):
    """Use real slot lookup, table access, IR copy and command dispatch. Mock RAM allocation + storage."""
    block = 0x20030000
    records = io["events"]

    def service(uc, pc, _n, _data):
        args = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]
        if pc == 0x718 - HEADER:
            records.append(("allocation", args[0]))
            result = block
        elif pc == 0xBAAC - HEADER:
            records.append(("storage", *args))
            uc.mem_write(block + 32, io["impulse"])
            result = 1
        else:
            raise RuntimeError("Unexpected mock")
        uc.reg_write(UC_ARM_REG_R0, result)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    hooks = [
        u.hook_add(UC_HOOK_CODE, service, begin=a - HEADER, end=a - HEADER)
        for a in (0x718, 0xBAAC)
    ]
    return hooks, records, block


class Controller:
    def __init__(self, image, *, ui_float64=False):
        self.image = image
        # Unicorn's M7 rejects the UI formatter's VCVT.F64.F32. Only the
        # isolated string-formatting test opts into a Thumb + VFP-DP model.
        mode = UC_MODE_THUMB if ui_float64 else UC_MODE_THUMB | UC_MODE_MCLASS
        u = self.u = Uc(UC_ARCH_ARM, mode)
        u.ctl_set_cpu_model(
            UC_CPU_ARM_CORTEX_A15 if ui_float64 else UC_CPU_ARM_CORTEX_M7
        )
        for addr, length in (
            (0, 0x80000),
            (0x20000000, 0x80000),
            (0x20200000, 0x80000),
            (0x80000000, 0x1300000),
        ):
            u.mem_map(addr, length)
        ram = HEADER + word(image, 4)
        u.mem_write(0, image[HEADER:ram])
        u.mem_write(0x80000000, image[ram:0x458000])
        u.reg_write(UC_ARM_REG_C1_C0_2, 0xF00000)
        u.reg_write(UC_ARM_REG_FPEXC, 1 << 30)
        # First scatter-load record is a direct copy. Execute the remaining three initializers.
        records = ram + 0x128
        src, dst, n, func = struct.unpack_from("<4I", image, records)
        check(
            (src, dst, n, func) == (0x80000198, 0x80E00000, 0x4109D4, 0x800000BC),
            "RAM map",
        )
        u.mem_write(dst, image[ram + 0x198 : ram + 0x198 + n])
        for j in range(1, 4):
            src, dst, n, func = struct.unpack_from("<4I", image, records + 16 * j)
            check(func == 0x80000060, "Startup routine")
            self.call(func, src, dst, n)
        u.mem_write(0x20004111, b"\x01")  # the send channel is considered ready
        self.ram = bytes(u.mem_read(0x20004000, 0x20000))
        self.io = {"events": [], "impulse": None}
        self.hooks, self.events, self.block = trace_ir(u, self.io)
        check(self.name_at(0x81210DF8) == "Black Twin", "AMP table")
        for k in range(50):
            check(
                self.name_at(0x81211400 + 4 * k) == f"User IR {k + 1}", "User IR table"
            )

    def name_at(self, ptraddr):
        addr = word(self.u.mem_read(ptraddr, 4), 0)
        return bytes(self.u.mem_read(addr, 40)).split(b"\x00")[0].decode("utf8")

    def call(self, addr, *args, stop=EXIT):
        u = self.u
        u.reg_write(UC_ARM_REG_SP, 0x2003FFF0)
        u.reg_write(UC_ARM_REG_LR, EXIT | 1)
        for i, arg in enumerate(args):
            u.reg_write(UC_ARM_REG_R0 + i, arg & 0xFFFFFFFF)
        u.emu_start(addr | 1, stop, count=400000)
        check(u.reg_read(UC_ARM_REG_PC) == stop, f"Stop expected at {stop:#x}")
        return [u.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]

    def code(self, kind, index):
        return self.call(0x28F8 - HEADER, kind, index)[0]

    def packet(self, preset, scene=0):
        u = self.u
        u.mem_write(0x20004000, self.ram)
        u.mem_write(PRESET, bytes(preset))
        u.mem_write(SCENE, bytes([scene]))
        # Run the complete factory cost calculation before scheduling.
        self.call(0x2B50 - HEADER, 0)
        args = self.call(0x40D0 - HEADER, PRESET, COST, stop=SEND)
        check(args[:3] == [0x30010002, COMMAND, 0x648], "Unexpected route command")
        return bytes(u.mem_read(COMMAND, 0x648))

    def ir(self, user_index, position, impulse):
        check(len(impulse) == 8192, "Expected test buffer")
        u = self.u
        self.io["impulse"] = impulse
        events, block = self.events, self.block
        events.clear()
        args = self.call(0x209D0 - HEADER, stop=SEND)
        self.io["impulse"] = None
        check(
            events
            == [("allocation", 0x2020), ("storage", 2, user_index, block, 0x2020)],
            "IR read",
        )
        check(args[:3] == [0x30010013, 0x20009AA4, 0x3004], "IR transport")
        payload = bytes(u.mem_read(args[1], args[2]))
        check(
            short(payload, 0) == position and payload[4:0x2004] == impulse,
            "IR index or data mismatch",
        )
        return payload


def fixture(cpu, presets, user_index=0, ir_pos=7):
    # A stress fixture, deliberately reordered so that the amp and IR straddle the old boundary.
    p = bytearray(presets[17])
    check(
        p[4:18] == b"Lush Blackface" and word(p, 0xA8) == cpu.code(4, 4) == 0x07000004,
        "Twin fixture",
    )
    check(presets[84][4:14] == b"Basic Bass", "Bass fixture")
    for to, src, slot in [(3, 29, 7), (8, 84, 1), (9, 84, 3), (10, 84, 4), (11, 84, 5)]:
        original = presets[src]
        p[0x91 + to] = original[0x91 + slot]
        struct.pack_into("<I", p, 0xA0 + 4 * to, word(original, 0xA0 + 4 * slot))
        start = 0xD8 + slot * 100
        p[0xD8 + 100 * to : 0xD8 + 100 * (to + 1)] = original[start : start + 100]
    struct.pack_into("<I", p, 0xAC, cpu.code(7, 30 + user_index))
    p[0x83:0x8F] = bytes([0, 1, 4, 5, 6, 7, 2, 3, 8, 9, 10, 11])
    p[0x83 + ir_pos], p[0x83 + 7] = p[0x83 + 7], p[0x83 + ir_pos]
    p[0x1C30 : 0x1C30 + 12] = b"\x01" * 12
    struct.pack_into("<f", p, 0x1C98 + 112, 1.0)
    struct.pack_into("<f", p, 0x1D78 + 4, -50.0)
    struct.pack_into("<f", p, 0x1D78 + 112 + 4, 50.0)
    return topology(p, -1, -1)
