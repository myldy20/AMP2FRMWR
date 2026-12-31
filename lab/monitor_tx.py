# SPDX-License-Identifier: GPL-3.0-only
"""Experimental SHARC+ code for the Stomp packer, host test only.

Route two mono sources on SEND, keep stereo guitar in the local
monitor. Assumes the Serial (v2) or two-input A/B-Y (v3) routing and a
64-word input block. Only one of those routes is compiled at a time.
Parameter 5 enables SEND L/R, parameter 6 is the percentage of bass.
No firmware file writer, gain compensation or ramp.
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
    return loop(32, block, 4)


def read_loop(dual=False):
    """R0 accumulates mismatches. R9 is an unsigned float bit pattern."""
    mask = imm(20, 0x25C828) + imm(1, 0x10003)
    # v3 skips two unused fields with one post-modify instead of loading
    # them. The four bytes saved pay for the two 32-bit topology constants.
    advance = op(0x687E, 0x193F) if dual else load(4, 2)
    following = b"" if dual else load(4, 2) * 2
    mask += load(4, 0) + advance  # A4 enabled and module ID
    mask += op(0xC101, 0xF81, 14, 0xC121, 0xCD02)
    mask += following + advance + op(0xCD02)  # Mono L == 0
    mask += following + load(4, 2)  # skip Send and Return levels, read Mix
    mask += load(4, 3) + load(4, 9)  # SEND L/R and Mon Bass
    mask += imm(1, 0x42C80000) + op(0xC121, 0xCD02)  # Mix == 100
    # COMPU(R9,R1) rejects negatives, >100, infinities and NaNs.
    return mask + op(0x180, 0xB091)


def guard(dual=False):
    # Exact +1.0f opts in. Keep the same 1.0 in F10 for the complement.
    mask = imm(10, 0x3F800000) + op(0xC13A, 0xCD03)
    # v3: A4 ends the first mixer leg, no split, A goes to Output.
    # Physical input assignments stay editable (e.g. bass on Input R).
    fields = (
        ((0x25C8A0, 4 << 16), (0x25CCAC, 0xFFFF), (0x25CC94, 0))
        if dual
        else ((0x25CC8C, 5), (0x25CC94, 2), (0x25CCA0, 0))
    )
    for address, expected in fields:
        mask += op(0x1002) + enc32(address)
        if expected > 0x7FFF:
            mask += imm(1, expected) + op(0xC121)
        elif expected:
            mask += op(0xF81, expected, 0xC121)
        mask += op(0xCD02)  # OR updates AZ
    return mask


def monitor_loop():
    block = load(0, 0) + load(0, 1)
    # Preserve L+R for the desk BEFORE scaling either channel.
    block += op(0x53BE, 0x0108, 0x1401)  # F4 = GL + GR, R2 = B
    block += op(0x53BE, 0x0413, 0x0329)  # F3 = B * w, discard SEND R in R8
    block += mul(0, 10) + mul(1, 10)  # scale L and R by 1-w
    block += op(0xC803, 0xC813)  # add F3 to both
    for r in (0, 2, 1, 4):
        block += clip(r, 14 if r == 4 else 11)
    for r in (0, 2, 1, 4):
        block += mul(r, 12 if r == 4 else 13)
    # DM writes take their inputs before the parallel TRUNC executes.
    block += convert(0)
    for out, following in ((0, 2), (2, 1), (1, 4)):
        block += op(0x55BE, 0x800C | out << 7, 0xD000 | following * 0x110)
    block += store(4)
    return loop(32, block)


def program(dual=False):
    code = bytearray()
    labels, refs = {}, []

    def branch(label, instruction=0x73E):
        refs.append((len(code), label, instruction))
        code.extend(bytes(6))

    # One local CALL at a time, balanced with RTS. Process TX1-3 first.
    # The shared packer leaves F11/F13 (clip/scale) ready for TX0.
    code += imm(18, 0x25C0A8) + imm(16, 0x2C5788) + imm(17, 0x2C5888)
    branch("pack", 0x7BE)
    code += op(0x713E, 0x883F) + imm(17, 0x2C5A88)  # I0 = I1 after 64 words
    branch("pack", 0x7BE)
    code += imm(16, 0x2C5388) + op(0x713E, 0x08BF)  # I1 = I0
    branch("pack", 0x7BE)

    code += imm(16, 0x2C5288) + imm(17, 0x2C5488) + imm(18, 0x25BEA8)
    code += read_loop(dual)
    branch("normal", 0x724)  # IF GT (raw value outside [0,100])
    code += guard(dual)
    branch("normal", 0x720)  # IF NE
    # F9 = Mon Bass * 0.01f. F10 = 1.0f - F9.
    code += imm(15, 0x3C23D70A) + op(0xCF9F, 0xC9A9)
    # The unweighted guitar sum needs twice the limit and half the scale.
    code += imm(14, 0x4120FEEF) + imm(12, 0x4D4B887E) + monitor_loop()
    branch("return")
    # Separate adjacent branches with two 16-bit parcels.
    code += op(1, 1)
    labels["normal"] = len(code)
    branch("pack", 0x7BE)
    code += op(1, 1)
    branch("return")
    labels["pack"] = len(code)
    code += op(0x1402, 0x20, 0, 1)  # enable SIMD, NOP
    code += imm(11, 0x40A0FEEF) + imm(13, 0x4DCB887E) + stereo_loop()
    code += op(0x1422, 0x20, 0, 1, 0xABE)  # disable SIMD, NOP, RTS
    labels["return"] = RETURN - ENTRY
    for at, label, ins in refs:
        arg = ((labels[label] - at) // 2) & 0xFFFFFF
        code[at : at + 6] = op(ins) + enc32(arg)
    check(len(code) == STOP - ENTRY, f"Packer size mismatch: {len(code)}")
    return bytes(code)
