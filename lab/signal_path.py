"""Limited static analysis of two SHARC+ VISA snippets. No general SHARC emulator."""

import struct
from dataclasses import dataclass

from control import check, digest


def segments(img):
    """Walk ADI loader records, distinguishing zero-fill records from literal data."""
    offset = 0x4ACFC0
    while offset + 16 <= len(img):
        flags, addr, n, _ = struct.unpack_from("<4I", img, offset)
        check(flags >> 24 in (0xAB, 0xAC), "Unrecognized loader record")
        if flags & 0x5000 == 0x5000:
            yield "start", addr, offset, 0
        offset += 16
        if not (flags & 0x100):
            check(offset + n <= len(img), "Loader size")
            if n:
                yield "block", addr, offset, n
            offset += n
    check(offset == len(img), "Unparsed loader trailer")


def parcel(img, off):
    """VISA code stores each successive 16-bit parcel little-endian."""
    return struct.unpack_from("<H", img, off)[0]


def wide(img, off):
    return (parcel(img, off) << 16) | parcel(img, off + 2)


def enc32(n):
    return struct.pack("<HH", n >> 16, n & 65535)


def places(img, lo, hi, needle):
    start = lo
    while True:
        off = img.find(needle, start, hi)
        if off < 0:
            break
        if not off % 2:
            yield off
        start = off + 1


def locate(img):
    tables = list(segments(img))
    roots = [o for what, _, o, n in tables if what == "start"]
    check(len(roots) == 3 and roots[0] == 0x4ACFC0, "Loader layout")
    cores = []
    for num, addr in enumerate((0x80A00000, 0x80D00000), start=1):
        [(offset, size)] = [
            (o, n) for what, a, o, n in tables if what == "block" and a == addr
        ]
        # One 16-bit immediate load to R2 followed by a compare(R4,R2) and conditional jump.
        [at] = list(
            places(
                img,
                offset,
                offset + size,
                struct.pack("<6H", 0x727F, 0x0100, 0xA042, 0x0700, 0xFF, 0xFFD3),
            )
        )
        at -= 4
        check(
            parcel(img, at) == 0xF82 and parcel(img, at + 2) == 6,
            "Expected stock branch",
        )
        base = wide(img, at + 28)
        check(base == (0x2C5B88, 0x2C2A08)[num - 1], "Slot buffer base")
        refs = {}
        for slot, count in ((5, 4), (6, 2), (11, 2)):
            # Only the immediate MOVE to a DAG index register in this executable block.
            refs[slot] = tuple(
                x
                for x in places(img, offset, offset + size, enc32(base + slot * 256))
                if 0x0F10 <= parcel(img, x - 2) <= 0x0F17
            )
            check(len(refs[slot]) == count, "Unexpected buffer reference count")
        core = Fragment(num, at, base, refs)
        core.validate(img)
        cores.append(core)
    return roots, cores


@dataclass(frozen=True)
class Fragment:
    number: int
    at: int
    base: int
    ref: dict

    def validate(self, img):
        a = self.at
        checks = {
            -0x62: (0x6CBF, 0xF128, 0x8240, 0x6CBF, 0xE380, 0x2222, 0x072E, 0, 0x2B),
            -0x50: (0x23E, 0, 0x322, 0x703F, 0x0A3F),
            -0x3C: (0x160C,),
            0: (0xF82,),
            4: (
                0x727F,
                0x100,
                0xA042,
                0x700,
                0xFF,
                0xFFD3,
                0x23E,
                0,
                0x824,
                0x703F,
                0xA3F,
                0x1604,
            ),
            32: (0x1402, 0x20, 0, 0x1604, 0xFFFF, 0xFF00, 0xC00, 0x2080, 6),
        }
        for off, v in checks.items():
            check(
                struct.unpack_from("<" + "H" * len(v), img, a + off) == v,
                f"DSP{self.number} opcode mismatch",
            )
        check(wide(img, a + 28) == self.base, "Buffer base")
        inputs = wide(img, a - 0x3A)
        check(inputs == (0x25CC84, 0x2C19E0)[self.number - 1], "I/O descriptors")
        check(a + 10 + 2 * (wide(img, a + 12) - (1 << 24)) == a - 0x50, "Branch target")

    def edits(self, img, width):
        """Fixed width hypothesis. Only the comparison and direct A-end/B-start operands."""
        self.validate(img)
        check(
            width in (6, 7, 8, 9) and parcel(img, self.at + 2) == 6,
            "Expected stock operand",
        )
        edits = {self.at + 2: struct.pack("<H", width)}
        for old, new in ((5, width - 1), (6, width)):
            for at in self.ref[old]:
                check(wide(img, at) == self.base + old * 256, "Invalid pointer")
                edits[at] = enc32(self.base + new * 256)
        return edits

    def infer(self, img):
        """Evaluate the direct branch and pointer operands. No audio, interrupts, DMA or core bridge."""
        self.validate(img)
        a = self.at
        test = parcel(img, a + 2)
        stride = 1 << ((parcel(img, a + 20) >> 8) & 31)
        previous = wide(img, a + 40) - (1 << 32)
        inputs = wide(img, a - 0x3A)
        io_stride = 1 << (parcel(img, a - 0x4C) >> 8)
        check((stride, previous, io_stride) == (256, -256, 8), "Slot and input strides")
        source, history = [], []
        for slot in range(12):
            # R4 is the physical slot number. At zero the dispatch uses input descriptor A.
            # For the other slots compare to R2, then use input B or the preceding buffer.
            if slot == 0 or slot == test:
                io = inputs + io_stride * int(slot != 0)
                source.append("input_A" if io == inputs else "input_B")
                history.append([slot])
            else:
                ptr = wide(img, a + 28) + slot * stride + previous
                prev = (ptr - self.base) // stride
                check(0 <= prev < slot, "Invalid predecessor")
                source.append(prev + 1)
                history.append(history[prev] + [slot])
        indices = {}
        for role, positions in self.ref.items():
            addresses = {wide(img, o) for o in positions}
            check(len(addresses) == 1, "Mismatched buffer constants")
            delta = addresses.pop() - self.base
            check(delta % stride == 0 and 0 <= delta < 12 * stride, "Buffer address")
            indices[role] = delta // stride
        paths = [[y + 1 for y in history[indices[k]]] for k in (5, 11)]
        return {
            "core": self.number,
            "compare_offset": hex(a),
            "slot_array": hex(self.base),
            "first_B_one_based": test + 1,
            "direct_A_end": indices[5] + 1,
            "direct_B_start": indices[6] + 1,
            "direct_B_end": indices[11] + 1,
            "source_for_slots_1_to_12": source,
            "inferred_parallel_paths": paths,
            "coherent": indices[5] + 1 == indices[6] == test
            and paths[0] + paths[1] == list(range(1, 13)),
        }


def comparison(stock, other):
    a, _ = locate(stock)
    b, _ = locate(other)
    spans = {
        "controller_route_builder": (0x40D0, 0x4318),
        "controller_markers": (0x43C28, 0x43EA8),
        "resource_planner": (0x4209C, 0x42AE0),
        "IR_request": (0x209D0, 0x20B70),
        "IR_data": (0x3974, 0x39C4),
        "resources_and_factory_bank": (0x458000, 0x4ACFC0),
    }
    status = {k: stock[lo:hi] == other[lo:hi] for k, (lo, hi) in spans.items()}
    status["core2_aligned"] = stock[a[2] :] == other[b[2] :]
    status["core1_differs"] = stock[a[1] : a[2]] != other[b[1] : b[2]]
    status["core1_size_delta"] = (b[2] - b[1]) - (a[2] - a[1])
    status["core2_sha256"] = digest(stock[a[2] :])
    return status
