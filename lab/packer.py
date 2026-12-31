# SPDX-License-Identifier: GPL-3.0-only
"""Run just the MP-300/380 output packer on the host. No device I/O.

SHARC+ VISA subset for this straight-line block, one non-nested DO loop at
a time. Not an emulator for arbitrary code. DM and PM see the same on-chip
SRAM. M6 and M14 advance one 32-bit word. Float operations approximate
single precision, with no denormal, timing or exception modelling.
"""

from struct import pack, unpack

from control import check
from signal_path import parcel, wide


def f32(value):
    return unpack("<f", pack("<f", value))[0]


def as_float(bits):
    return unpack("<f", pack("<I", bits))[0]


def unpack_code(image, start, stop):
    """Decode the original word order once. Keys are byte offsets."""
    ops = {}
    pc = start
    while pc < stop:
        head = parcel(image, pc)
        if head in (1, 0xABE) or head >> 12 in (9, 12):
            size, ins = 2, head
        elif (
            head in (0x083F, 0x0F81)
            or 0x180 <= head <= 0x19F
            or (head >> 11 in (12, 13, 14, 15) and parcel(image, pc + 2) & 127 == 63)
        ):
            size, ins = 4, wide(image, pc)
        else:
            size, ins = 6, head << 32 | wide(image, pc + 2)
        ops[pc] = (head, ins, pc + size)
        pc += size
    check(pc == stop, "Unaligned end of block")
    return ops


def execute(
    ops, start, epilogue, count_address, inputs, outputs, initial, command=None
):
    """Execute one 32-frame block. Each input is 64 successive L,R words."""
    side = [None] * 64
    simd = False
    regs = [None] * 64
    regs[18], regs[31] = initial  # I2 and I15 at the dispatch site
    ram = {count_address: 64}
    if command is not None:
        check(len(command) == 1608, "Bad active command")
        for i in range(0, len(command), 4):
            ram[0x25C6A8 + i] = int.from_bytes(command[i : i + 4], "little")
    allowed = {p + 4 * k for p in outputs for k in range(128)}
    for addr, values in inputs.items():
        check(len(values) == 64, "Bad input size")
        for k, value in enumerate(values):
            ram[addr + 4 * k] = f32(value)
    check(not allowed.intersection(ram), "Aliased test buffers")
    pc = start
    loop_end = None
    zero = False
    steps = 0
    pending = None
    return_pc = None
    above = False

    def transfer(index, reg, write):
        pointer = 16 + index
        addr = regs[pointer]
        regs[pointer] += 4
        if write:
            check(addr in allowed and addr not in ram, f"Unexpected store {addr:#x}")
            ram[addr] = regs[reg]
        else:
            check(addr in ram and addr not in allowed, f"Unexpected load {addr:#x}")
            regs[reg] = ram[addr]

    def alu(code, regs):
        # Compute sources and the value written by a parallel move both use
        # the old register file. Commit the compute result after the moves.
        dst, x, y = code >> 8 & 15, code >> 4 & 15, code & 15
        kind = code >> 12
        if kind == 0xE3:
            value = min(regs[y], max(-regs[y], regs[x]))  # CLIP
        elif kind == 0x130:
            value = f32(regs[x] * regs[y])
        elif kind == 0x81:
            value = f32(regs[x] + regs[y])
        elif kind == 0xCD:
            value = int(regs[x])  # TRUNC, all test values in signed range
        elif kind == 0x2A:
            value = regs[x] - 1
        else:
            raise ValueError(f"Unhandled compute {code:#x} at {pc:#x}")
        return dst, value

    def alu_dual(code):
        d, x = alu(code, regs)
        _, y = alu(code, side)
        regs[d], side[d] = x, y

    while pc != epilogue:
        steps += 1
        check(steps <= 8000 and pc in ops, f"Invalid packer PC {pc:#x}")
        h, ins, after = ops[pc]
        size = after - pc
        nxt = after
        calc = None
        if h == 1:
            pass
        elif 0xF00 <= h < 0xF20:
            reg = h & 31
            val = ins & 0xFFFFFFFF
            regs[reg] = as_float(val) if 11 <= reg < 16 else val
            if simd and reg < 16:
                side[reg] = regs[reg]
        elif ins in (0x140200200000, 0x142200200000):
            check(ops[after][0] == 1, "Missing mode latency NOP")
            simd = h == 0x1402
        elif h == 0xABE:
            check(
                return_pc is not None and not simd and loop_end is None,
                "Bad local return",
            )
            nxt, return_pc = return_pc, None
        elif h in (0x0710, 0x0700, 0x0720, 0x0724, 0x073E, 0x07BE):
            disp = ins & 0xFFFFFF
            if disp & 0x800000:
                disp -= 0x1000000
            if h == 0x07BE:
                check(return_pc is None and not simd and pending is None, "Nested CALL")
                return_pc = after
            if h in (0x073E, 0x7BE) or (
                above if h == 0x724 else (not zero if h == 0x0720 else zero)
            ):
                dest = pc + 2 * disp
                if ins & 0x4000000:
                    check(pending is None, "Nested delay slots")
                    pending = (3, dest)
                else:
                    nxt = dest
        elif simd:
            if h == 0x0C00:
                check(loop_end is None, "Nested loop")
                left = ins >> 24 & 255
                loop_end, loop_start = pc + 2 * (ins & 0x7FFFFF), after
                check(loop_end in ops and left == 32, "SIMD loop bounds")
            elif ins in (0x607E103F, 0x627E108E300B, 0x64FE103F, 0x64FE10BF):
                if size == 6:
                    alu_dual(ins & 0x7FFFFF)
                idx = h >> 9 & 7
                d = (ins >> (23 if size == 6 else 7)) & 15
                if h & 0x80:
                    for bank in (regs, side):
                        address = regs[16 + idx]
                        check(
                            address in allowed and address not in ram,
                            "Unexpected dual store",
                        )
                        ram[address] = bank[d]
                        regs[16 + idx] += 4
                else:
                    address = regs[16 + idx]
                    regs[d], side[d] = ram[address], ram[address + 4]
                    regs[16 + idx] += 8
            elif h >> 8 == 0xCF:
                d = h >> 4 & 15
                for bank in (regs, side):
                    bank[d] = f32(bank[d] * bank[h & 15])
            elif h in (0x18C, 0x18E):
                alu_dual(ins & 0x1FFFFF)
            elif ins == 0x783E00BF:
                regs[1], side[0] = side[0], regs[1]
            else:
                raise ValueError(f"Unhandled SIMD operation {ins:#x} at {pc:#x}")
        elif ins == 0x687E193F:  # R2 = DM(I4,3), word-scaled post-update
            transfer(4, 2, False)
            regs[20] += 8
        elif h in (0x1000, 0x1002):
            regs[h & 15] = ram[ins & 0xFFFFFFFF]
        elif h == 0xF81:
            regs[1] = ins & 65535
        elif h in (0xC101, 0xC121, 0xC13A):
            d = h >> 4 & 15
            regs[d] = (regs[d] - regs[h & 15]) & 0xFFFFFFFF
            zero = regs[d] == 0
        elif h in (0xCD02, 0xCD03):
            regs[0] |= regs[h & 15]
            zero = regs[0] == 0
        elif ins == 0x0180B091:
            above = regs[9] > regs[1]  # COMPU on bit patterns
            zero = regs[9] == regs[1]
        elif h in (0xC803, 0xC813):
            d = h >> 4 & 15
            regs[d] = f32(regs[d] + regs[3])
        elif h == 0xC9A9:
            regs[10] = f32(as_float(regs[10]) - regs[9])
        elif h == 0xCF9F:
            regs[9] = f32(as_float(regs[9]) * regs[15])
        elif h in (0xC00, 0xD0E):
            check(loop_end is None, "Nested loop")
            left = regs[14] if h == 0xD0E else (ins >> 24) & 255
            loop_end, loop_start = pc + 2 * (ins & 0x7FFFFF), after
            check(loop_end in ops and 0 < left <= 64, "Loop bounds")
        elif h >> 8 in (0xC5, 0xC6):
            d, x = h >> 4 & 15, h & 15
            regs[d] = regs[x] + (1 if h >> 8 == 0xC5 else -1)
            zero = regs[d] == 0
        elif h >> 8 == 0xCF:
            d = h >> 4 & 15
            regs[d] = f32(regs[d] * regs[h & 15])
        elif h >> 12 == 9 and h & 0x1D0 == 0x190:
            transfer(h >> 9 & 7, h & 15, bool(h & 32))
        elif ins == 0x8FBF06000122:
            regs[2] <<= 1
            zero = regs[2] == 0
            transfer(15, 12, False)
        elif ins == 0x81BE7900FFE2:
            regs[14] = regs[2] >> 1
            transfer(0, 2, False)
        elif h >> 11 == 14:  # unconditional universal register move
            full = ins << 16 if size == 4 else ins
            source = (full >> 38 & 31) * 4 + (full >> 31 & 3)
            if size == 6:
                calc = alu(full & 0x7FFFFF, regs)
            regs[full >> 23 & 127] = regs[source]
        elif h == 0x13E or 0x180 <= h <= 0x19F:
            calc = alu(ins & (0x7FFFFF if size == 6 else 0x1FFFFF), regs)
        elif h >> 12 == 5 and h & 0x1FF == 0x1BE:
            calc = alu(ins & 0x7FFFFF, regs)
            transfer(h >> 9 & 7, ins >> 23 & 15, bool(ins & 0x80000000))
        elif h >> 12 == 3 and ins >> 27 & 7 == 6 and ins >> 38 & 7 == 6:
            calc = alu(ins & 0x7FFFFF, regs)
            transfer(ins >> 41 & 7, ins >> 33 & 15, True)
            transfer(8 + (ins >> 30 & 7), ins >> 23 & 15, False)
        else:
            raise ValueError(f"Unhandled opcode {ins:#x} at {pc:#x}")
        if calc is not None:
            d, value = calc
            regs[d] = value
        if pc == loop_end:
            left -= 1
            if left:
                nxt = loop_start
            else:
                loop_end = None
        if pending:
            delay, dest = pending
            pending = (delay - 1, dest) if delay > 1 else None
            if pending is None:
                nxt = dest
        pc = nxt
    check(
        not simd
        and loop_end is None
        and not pending
        and return_pc is None
        and allowed <= ram.keys(),
        "Incomplete TX",
    )
    return [[ram[p + k * 4] for k in range(128)] for p in outputs], steps
