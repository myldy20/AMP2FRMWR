# SPDX-License-Identifier: GPL-3.0-only
"""Experimental SHARC+ code for the Stomp packer, host test only.

Route two mono sources on SEND, keep stereo guitar in the local
monitor. Assumes the exact Serial preset and 64-word input block in ports.py.
No firmware file writer, settings menu, gain compensation or ramp.
"""

import struct

from control import check
from signal_path import enc32

ENTRY, STOP, RETURN = 0xA7EAEC, 0xA7EC72, 0xA7EA66


def op(*words):
    return struct.pack(f"<{len(words)}H", *words)


def imm(number, value):
    return op(0xF00 | number) + enc32(value)


def load(index, reg):
    return op(0x9190 | index << 9 | reg)  # Rn = DM(Ix,M6)


def store(reg):
    return op(0x95B0 | reg)  # DM(I2,M6) = Rn


def add(dst, x, y):
    return op(0x188, 0x1000 | dst << 8 | x << 4 | y)


def mul(dst, y):
    return op(0xCF00 | dst << 4 | y)


def clip(reg, limit):
    return op(0x18E, 0x3000 | reg * 0x110 | limit)


def convert(reg):
    return op(0x18C, 0xD000 | reg * 0x110)


def loop(count, block, final_size=2):
    # DO offset targets the first parcel of the last instruction.
    check(len(block) % 2 == 0, "Odd loop size")
    return op(0xC00, count << 8 | 0x80, 3 + (len(block) - final_size) // 2) + block


def stereo_loop():
    """SIMD reads L,R for two pairs. Transpose to A_L,B_L,A_R,B_R."""
    block = op(0x607E, 0x103F)  # R0,S0 = DM(I0,2)
    block += op(0x627E, 0x108E, 0x300B)  # load R1,S1 while clipping F0
    block += clip(1, 11) + mul(0, 13) + mul(1, 13) + convert(0) + convert(1)
    block += op(0x783E, 0x00BF)  # R1 <-> S0
    block += op(0x64FE, 0x103F, 0x64FE, 0x10BF)  # two dual stores at I2
    return loop(32, block, 4) + op(0x83F, 0x283F)  # jump (M13,I12)


def matches():
    """OR the differences. Only the exact selector tuple yields zero."""
    mask = op(0x1000) + enc32(0x25C838)  # Mono L (float bits zero)
    for address, expected in (
        (0x25C828, 0x00010003),  # position 3, enabled
        (0x25C82C, 14),  # FX Loop
        (0x25CC8C, 5),  # B receives chain A
        (0x25C844, 0x42C80000),  # Mix 100
        (0x25CC94, 2),  # A -> B
        (0x25CCA0, 0),  # B -> output
    ):
        mask += op(0x1002) + enc32(address)
        if expected:
            mask += (
                op(0xF81, expected) if expected < 32768 else imm(1, expected)
            ) + op(0xC121)  # R2 -= R1
        mask += op(0xCD02)  # R0 |= R2
    return mask + op(0xC200)  # PASS R0, test AZ


def monitor_loop():
    block = load(0, 0) + load(0, 1)
    block += op(0x53BE, 0x0108, 0x1401)  # F4 = G_L + G_R, R2 = bass
    block += op(0x53BE, 0x0408, 0x1002)  # F0 = G_L + bass, consume unused SEND R
    block += add(1, 1, 2)
    for r in (0, 2, 1, 4):
        block += clip(r, 11 if r == 2 else 14)
    for r in (0, 2, 1, 4):
        block += mul(r, 13 if r == 2 else 12)
    # DM writes use the previous contents, in parallel with TRUNC.
    block += convert(0)
    for out, following in ((0, 2), (2, 1), (1, 4)):
        block += op(0x55BE, 0x800C | out << 7, 0xD000 | following * 0x110)
    block += store(4)
    return loop(32, block)


def program():
    code = bytearray()
    labels, refs = {}, []

    def branch(label, instruction=0x73E):
        refs.append((len(code), label, instruction))
        code.extend(bytes(6))

    # Clip and scale on both elements. For a sum, double the clip
    # and halve the multiplier to reserve equal headroom for both parts.
    simd_on = op(0x1402, 0x20, 0, 1)
    simd_off = op(0x1422, 0x20, 0, 1)
    code += simd_on + imm(11, 0x40A0FEEF) + imm(13, 0x4DCB887E) + simd_off
    code += imm(16, 0x2C5288) + imm(17, 0x2C5488) + imm(18, 0x25BEA8)
    code += matches()
    branch("normal", 0x720)  # IF NE
    code += imm(14, 0x4120FEEF) + imm(12, 0x4D4B887E) + monitor_loop()
    code += simd_on
    branch("first")
    labels["normal"] = len(code)
    code += simd_on
    branch("first", 0xF1C)  # I12 = return PC
    branch("pack")
    # I2 advances exactly 512 bytes per call, including TX0 on either path.
    for label, src, alt, continuation in (
        ("first", 0x2C5788, 0x2C5888, "second"),
        ("second", 0x2C5988, 0x2C5A88, "mirror"),
        ("mirror", 0x2C5388, 0x2C5388, "done"),
    ):
        labels[label] = len(code)
        code += imm(16, src) + imm(17, alt)
        branch(continuation, 0xF1C)
        if label != "mirror":
            branch("pack")
    labels["pack"] = len(code)
    code += stereo_loop()
    labels["done"] = len(code)
    code += simd_off
    labels["return"] = RETURN - ENTRY
    branch("return")
    for at, label, ins in refs:
        target = labels[label]
        if ins == 0xF1C:
            arg = 0x800000 + (ENTRY + target - 0x897128) // 2
        else:
            arg = ((target - at) // 2) & 0xFFFFFF
        code[at : at + 6] = op(ins) + enc32(arg)
    check(0 < len(code) <= STOP - ENTRY, f"Packer does not fit: {len(code)}")
    return bytes(code)
