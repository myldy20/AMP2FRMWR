# SPDX-License-Identifier: GPL-3.0-only
"""Trace SHARC+ output staging to SPORT descriptors in known MP-300/380 builds."""

import argparse
import json
import struct
import zipfile
from ctypes import c_float
from dataclasses import dataclass
from pathlib import Path

import lzokay
from compatibility import monitor_packet
from control import HEADER, SEND, Controller, check, digest, in_memory, load, word
from loop_controls import (
    BASS,
    GATE,
    control_changes,
    control_packets,
    ui_test,
    verify_update_path,
)
from monitor_tx import ENTRY, RETURN, STOP, program
from packer import execute, unpack_code
from signal_path import enc32, parcel, places, segments, wide

STAGE_BIN = "ff2cc6c82631f031240f4aeb363e544220272e209b35cfe74db293e2bf68b256"
STAGE_IMG = "0d64fdb9859ec9f7c548d0a21edee41c20549ea1f3ffbb8cca7b76a5eb18938c"
ALT_BIN = "259051c075464ebe1d5e33fa7986a603a7cd63aafb947c45e11917383bf48957"
ALT_IMG = "ebae751f1ba16c69f24fc08beb0a38122ef3f9124b3ec620d22f19264f33beab"


@dataclass(frozen=True)
class Map:
    code: int
    size: int
    dispatch: int
    table: int
    pack: int
    epilogue: int
    main_load: int
    fourth_usb_load: int
    count_init: int
    copy: int
    setup: int
    selector: int
    ports: int
    audio: int
    tx: int
    pointers: int

    def offset(self, pc):
        return self.code + (pc - 0x800000) * 2


STOMP = Map(
    0x897128,
    0x1FB968,
    0xA7E5A4,
    0x4B01E0,
    ENTRY,
    RETURN,
    0xA7E560,
    0xA7E0E4,
    0xA7F1FE,
    0xA77568,
    0xA7F348,
    0xA7F2C6,
    3,
    0x2C5288,
    0x25BEA8,
    0x2C47D4,
)
STAGE = Map(
    0x8FB8AC,
    0x1FBB8C,
    0xAE2F10,
    0x5149CC,
    0xAE343A,
    0xAE33AE,
    0xAE2ECC,
    0xAE29CC,
    0xAE3B70,
    0x59CAF8,
    0xAE3CBA,
    0xAE3C38,
    4,
    0x2C5298,
    0x25BF18,
    0x2C47E4,
)


def reference(path, stage):
    """Only accept the exact, separate comparison files. Never use as patch bases."""
    check(path.stat().st_size < 24_000_000, "Reference too large")
    if stage and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            [entry] = [
                e
                for e in z.infolist()
                if e.filename.lower().endswith(".bin") and e.file_size == 13652741
            ]
            data = z.read(entry)
    else:
        data = path.read_bytes()
    check(digest(data) == (STAGE_BIN if stage else ALT_BIN), "Unknown comparison BIN")
    image = lzokay.decompress(data[0x9C if stage else 0x7C :], word(data, 0x24))
    check(digest(image) == (STAGE_IMG if stage else ALT_IMG), "Comparison image")
    return image


def immediate(img, off, instruction):
    check(parcel(img, off) == instruction, f"Unexpected instruction at {off:#x}")
    return wide(img, off + 2)


def stores(img, info, addr):
    return [
        i - 2
        for i in places(img, info.code, info.code + info.size, enc32(addr))
        if parcel(img, i - 2) >> 8 == 0x11
    ]


def pin_map(img, info):
    # Seven bits per DAI0_PINn field. Each store here is preceded by an OR
    # and a load of that field's selector (short or long immediate).
    routes = {}
    for reg in range(5):
        for store in stores(img, info, 0x310C9180 + 4 * reg):
            r = parcel(img, store - 2) & 15
            check(parcel(img, store - 2) == 0xCD20 + r, "Expected SRU OR")
            if parcel(img, store - 6) == 0xF80 + r:
                val = parcel(img, store - 4)
            elif (
                parcel(img, store - 8) == 0xF80 + r and parcel(img, store - 4) == 0xCC28
            ):
                val = parcel(img, store - 6)
            else:
                val = immediate(img, store - 8, 0xF00 + r)
            [field] = [i for i in range(4) if val >> (i * 7) & 127]
            selector = val >> (field * 7)
            check(selector not in routes, "Repeated pin selector")
            routes[selector] = 1 + reg * 4 + field
    return routes


def trace(img, info):
    lo, hi = info.code, info.code + info.size
    check(
        word(img, lo - 12) == 0x80A00000 and word(img, lo - 8) == info.size,
        "Code segment",
    )
    routes = pin_map(img, info)
    expected = {0x14: 1, 0x15: 4, 0x18: 6, 0x19: 9, 0x1C: 5, 0x1D: 11}
    if info.ports == 4:
        expected.update({0x2C: 17, 0x2D: 15})
    check(routes == expected, "Pin selection differs")
    table = immediate(img, info.dispatch, 0xF14)
    check(
        word(img, info.table - 12) == 0x28000000 + table
        and word(img, info.table - 8) == 32,
        "Jump table address",
    )
    check(info.offset(word(img, info.table + 4)) == info.pack, "Mode 1 dispatch")
    check(
        parcel(img, info.count_init) == 0xF94
        and parcel(img, info.count_init + 2) == 64,
        "Block size",
    )
    count = immediate(img, info.count_init + 4, 0x1114)
    check(
        count == immediate(img, info.pack, 0x1002) == immediate(img, info.copy, 0x1002),
        "Block length address",
    )
    entries = []
    destinations = []
    for i in range(4):
        ptr = info.pointers + 4 * i
        # One of two output banks is selected at start and on subsequent interrupts.
        call = info.selector + 30 * i
        check(immediate(img, call, 0xF08) == ptr, "TX pointer")
        fn = info.offset(immediate(img, call + 16, 0x1804))
        banks = [immediate(img, fn + 52, 0xF1D), immediate(img, fn + 58, 0xF1F)]
        check(
            banks == [0x25A158 + 0x800 * i, 0x25A358 + 0x800 * i], "Alternating banks"
        )
        check(
            wide(img, fn + 64) == 0x71EF8EBF and wide(img, fn + 68) == 0x4B7E8EBF,
            "Bank select and store",
        )
        copy = info.copy + 6 + i * 30 + (6 if i else 0)
        check(immediate(img, copy, 0x1014) == ptr, "Copy destination pointer")
        dest = immediate(img, copy + (16 if not i else 6), 0xF08)
        check(dest == info.tx + 512 * i, "Staging address")
        destinations.append(dest)
        move = info.offset(immediate(img, copy + (22 if not i else 16), 0x1804))
        check(
            wide(img, move + 18) == 0x707E09BF and wide(img, move + 22) == 0x70BE0A3F,
            "Copy ABI",
        )
        port = 0x31002000 + 0x100 * i
        dma = 0x31022000 + 0x100 * i
        ctl = stores(img, info, port)
        cfg = stores(img, info, dma + 8)
        desc = stores(img, info, dma)
        record = {
            "buffer": hex(dest),
            "tx_pointer": hex(ptr),
            "banks": list(map(hex, banks)),
            "sport": None,
            "dai0_pins": [],
        }
        entries.append(record)
        if i >= info.ports:
            check(not (ctl or desc or cfg), "Unexpected extra port")
            for addr in banks:
                check(
                    len(list(places(img, lo, hi, enc32(addr)))) == 1,
                    "Other immediate bank use",
                )
            continue
        setup = info.offset(immediate(img, info.setup + 22 * i, 0x1804))
        if i == 2:
            setup += 10  # port number initialized before the common fields
        reg = 0x24 if i == 3 else 0x14
        check(immediate(img, setup, 0xF00 + reg) == 0x400002, "DMA block size")
        check(
            [immediate(img, setup + 12 + j * 12, 0xF00 + reg) for j in range(2)]
            == banks,
            "TX initialization",
        )
        check(immediate(img, setup + 60, 0xF00 + reg) == 0x20119F0, "SPORT TX mode")
        [dma_store] = desc
        root = immediate(img, dma_store - 6, 0x1002) - 0x20
        check(root == 0x25BD60 + 0x70 * i, "Descriptor root")
        for j, bank in enumerate(banks):
            [field] = stores(img, info, root + 4 + 8 * j)
            check(
                immediate(img, field - 10, 0xF02) == bank
                and wide(img, field - 4) == 0x01841212,
                "DMA address",
            )
            [link] = stores(img, info, root + 8 * j)
            check(
                immediate(img, link - 16 - 2 * j, 0xF02) == root + 8 * (1 - j),
                "Circular link",
            )
        check(
            immediate(img, dma_store + 62, 0xF14) == 0x114220 and dma_store + 68 in cfg,
            "DMA setup",
        )
        check(dma_store + 92 in ctl and len(ctl) == 3, "SPORT init and activation")
        sel = (0x14, 0x18, 0x1C, 0x2C)[i]
        record.update(
            sport=i,
            dai0_pins=[routes[sel], routes[sel + 1]],
            dma_init=hex(dma_store),
            sport_init=hex(dma_store + 92),
        )
    initial = (
        immediate(img, info.main_load, 0xF12),
        immediate(img, info.fourth_usb_load, 0xF1F),
    )
    check(initial == (info.audio, info.audio + 0x700), "Entry pointers")
    return entries, count, initial, destinations


def alternate(img):
    """Independent Dubshift 2.2.0: only compare pin selectors and SPORT enables."""
    pins = {}
    for idx, addr in enumerate([0x310C9180, 0x310C9184, 0x310C9188]):
        at = 0x4B0146 + 36 * idx
        check(immediate(img, at, 0x1100) == addr, "Alternate PIN register")
        fields = immediate(img, at - 12, 0xF01)
        for i in range(4):
            value = fields >> (7 * i) & 127
            if value:
                pins[value] = idx * 4 + i + 1
    check(
        pins == {0x14: 1, 0x15: 4, 0x18: 6, 0x19: 9, 0x1C: 5, 0x1D: 11}, "Alternate SRU"
    )
    for i in range(3):
        at = 0x4B0326 + i * 24
        en = 0x4B04EE - i * 72
        port = 0x31002000 + 256 * i
        check(
            immediate(img, at - 6, 0xF00) == 0x20119F0
            and immediate(img, at, 0x1100) == port,
            "Alternate CTL",
        )
        check(
            immediate(img, en - 12, 0xF01) == 0x1000001
            and immediate(img, en, 0x1100) == port,
            "Alternate SPEN",
        )
    check(
        all(
            not list(places(img, 0x4AF8E8, len(img), enc32(v)))
            for v in [0x31002300, 0x31022300, 0x310C918C, 0x310C9190]
        ),
        "Alternate extra register",
    )
    return {
        "dai0_pins": [[pins[n], pins[n + 1]] for n in (20, 24, 28)],
        "checked": "pin selectors and SPORT enables only",
    }


def pcm(sample):
    limit = 5.0311198234558105
    bounded = min(limit, max(-limit, sample))
    value = int(struct.unpack("<f", struct.pack("<f", bounded * 426840000))[0])
    check(-2147483648 <= value <= 2147483647, "PCM overflow")
    return value


def vectors():
    # All excitations are exact binary fractions. The last two blocks cover
    # cross-channel isolation, independent signs, clipping and cancellation.
    yield [[0] * 64 for _ in range(7)]
    for src in range(7):
        for sample in range(64):
            v = [[0] * 64 for _ in range(7)]
            v[src][sample] = 0.25 if sample % 2 == 0 else -0.25
            yield v
    yield [[(i * 64 + n + 1) / 1024 for n in range(64)] for i in range(7)]
    yield [
        [(0, 8, -8, 0.5, 0.25, -0.5, 1, -1)[(i + n) % 8] for n in range(64)]
        for i in range(7)
    ]


def test_vectors(img, info, bank=None, exhaustive=False, *, dual=False):
    candidate = bank is not None
    entries, count, initial, destinations = trace(img, info)
    begin = info.pack
    end = begin + STOP - ENTRY
    sources = [info.audio + 256 * i for i in (0, 1, 2, 5, 6, 7, 8)]
    for entry, (left, right) in zip(entries, [(0, 2), (3, 4), (5, 6), (1, 1)]):
        entry["source_lanes"] = [hex(sources[left]), hex(sources[right])]
    original_ops = unpack_code(img, begin, end)
    ops = original_ops
    if candidate:
        check(info == STOMP, "Wrong target")
        code = program(dual)
        img = in_memory(img, {**control_changes(img), ENTRY: code})
        ops = unpack_code(img, begin, end)
        cpu = Controller(img)
        ui = ui_test(img)
        update = verify_update_path(img)
        packets = control_packets(img, bank, dual=dual)
        disabled, levels, off_again = packets[0], packets[1:-1], packets[-1]
        check(len(levels) == 101, "Not all settings transmitted")
        command = levels[50]
        fallback = bytearray(command)
        struct.pack_into("<f", fallback, 0x19C, 99)
        sweep_blocks = 0

    # An independent reference uses one float32 rounding per arithmetic op.
    def scale(x, w):
        return c_float(x * w).value

    def mixed(g, b, w):
        return c_float(scale(g, c_float(1 - w).value) + scale(b, w)).value

    for i, block in enumerate(vectors(), 1):
        params = (
            begin,
            info.epilogue,
            count,
            dict(zip(sources, block)),
            destinations,
            initial,
        )
        unchanged, steps = execute(original_ops, *params)
        main, aux, send, u1, u2, u3, u4 = block
        for j, pair in enumerate([(main, send), (u1, u2), (u3, u4), (aux, aux)]):
            expected = [pcm(v) for row in zip(*pair) for v in row]
            check(unchanged[j] == expected, f"Stock vector {i} failed at TX{j}")
        if not candidate:
            continue
        for test in (disabled, fallback, off_again):
            actual, _ = execute(ops, *params, test)
            check(actual == unchanged, f"Fallback differs on vector {i}")
        foh = [
            pcm(x)
            for k in range(0, 64, 2)
            for x in (send[k], (main[k] + main[k + 1]) / 2)
        ]
        # The fast run sweeps all levels on three blocks and five on each
        # impulse. The publication run crosses all 451 blocks with 101 levels.
        for level in (
            range(101) if exhaustive or i in (1, 450, 451) else (0, 25, 50, 75, 100)
        ):
            w = scale(level, c_float(0.01).value)
            result, steps = execute(ops, *params, levels[level])
            monitor = [pcm(mixed(x, send[k & ~1], w)) for k, x in enumerate(main)]
            check(result[0][::2] == monitor, f"Monitor mismatch {i}/{level}")
            check(result[0][1::2] == foh, f"Desk mismatch {i}/{level}")
            check(result[1:] == unchanged[1:], f"Other TX mismatch {i}/{level}")
            sweep_blocks += 1
    report = {
        "single_impulses": 448,
        "blocks": i,
        "words_compared": i * 512,
        "instructions_per_block": steps,
    }
    if candidate:
        # Distinct values at every position reveal accidental downmix, swap,
        # crosstalk and early writes even if a pedal preset would be silent.
        tags = {
            p: [(i * 64 + n + 1) / 1024 for n in range(64)]
            for i, p in enumerate(sources)
        }
        params = (begin, info.epilogue, count, tags, destinations, initial)
        reference_words, _ = execute(original_ops, *params)
        edited_words, _ = execute(ops, *params, command)
        check(edited_words[0] != reference_words[0], "Positive control")
        for preset in bank:
            observed, normal_steps = execute(ops, *params, cpu.packet(preset))
            check(observed == reference_words, "Monitor triggered by factory preset")
        differences = [
            (0x180, 4),
            (0x182, 0),
            (0x184, 13),
            (0x190, 0x3F800000),
            (0x19C, 0x42C60000),
            (GATE, 0),
            (GATE, 0x3F000000),
            (GATE, 0x3F800001),
            (GATE, 0x7FC00000),
            (BASS, 0xBF800000),
            (BASS, 0x42C80001),
            (BASS, 0x7F800000),
            (BASS, 0x7FC00000),
        ]
        if dual:
            differences += [(0x1F8, 0), (0x1F8, 0x40001), (0x604, 0), (0x5EC, 1)]
        else:
            differences += [(0x5E4, 0), (0x5EC, 1), (0x5F8, 1)]
        for offset, other in differences:
            cmd = bytearray(command)
            struct.pack_into(
                "<H" if offset in (0x180, 0x182) else "<I", cmd, offset, other
            )
            observed, _ = execute(ops, *params, cmd)
            check(observed == reference_words, f"Unhandled change at {offset:#x}")
        report.update(
            ui=ui,
            update_path=update,
            full_vs_incremental=len(packets),
            levels_checked=len(levels),
            level_block_combinations=sweep_blocks,
            desk_words_checked=sweep_blocks * 64,
            monitor_words_checked=sweep_blocks * 64,
            exhaustive=exhaustive,
            fallback_blocks_compared=i,
            fallback_cases=["SEND L/R Off", "Mix 99", "Off after 100"],
            factory_output_matches=len(bank),
            negative_controls=len(differences),
            fallback_instructions=normal_steps,
            code_bytes=len(code),
            available_bytes=end - begin,
            code_sha256=digest(code),
            weight="w = Mon Bass / 100",
            tx0_frame=["G_L*(1-w)+B*w", "B", "G_R*(1-w)+B*w", "(G_L+G_R)/2"],
            tx1_to_tx3="unchanged against independent reference",
            hardware_tested=False,
        )
    else:
        report.update(
            output_path=entries,
            packer_sha256=digest(img[begin:end]),
            pack_offset=hex(begin),
        )
    return report


def dispatch(img, cpu):
    """Separate output-state selection from preset routing. MP-300 only."""
    state, pending = 0x25CD8C, 0x2C4C30
    # Exercise the two-byte sender on synthetic data. Its actual caller
    # and the timing of its messages are deliberately not assumed here.
    message = 0x30030002
    example = 0x20030000
    for index in range(8):
        cpu.u.mem_write(example + 0x80, struct.pack("<H", index))
        args = cpu.call(0x4540 - HEADER, example, stop=SEND)
        check(args[:3] == [message, 0x2000CC10, 2], "ARM state message")
        check(parcel(cpu.u.mem_read(args[1], 2), 0) == index, "ARM state payload")
    # Match the DSP handler in its own jump table, plus the comparison
    # of pending/active halfwords and the store inside a branch delay slot.
    table = immediate(img, 0xA80B06, 0xF14)
    [offset] = [
        pos + table - addr
        for kind, addr, pos, size in segments(img)
        if kind == "block" and addr <= table and table + 4 <= addr + size
    ]
    check(
        immediate(img, 0xA80AD8, 0xF02) == message
        and immediate(img, 0xA80AE8, 0xF02) == -message & 0xFFFFFFFF
        and STOMP.offset(word(img, offset)) == 0xA80EB4
        and immediate(img, 0xA80B10, 0xF08) == pending
        and wide(img, 0xA80EB4) == 0x0F8C0002
        and immediate(img, 0xA80ED0, 0x1A52) == state
        and immediate(img, 0xA80EDC, 0x1A51) == pending
        and parcel(img, 0xA80EE2) == 0xC321,
        "DSP state comparison",
    )
    check(
        immediate(img, 0xA7B15E, 0x1A52) == pending
        and immediate(img, 0xA7B16A, 0x720) == 0x0400001A
        and immediate(img, 0xA7B170, 0x1B42) == state
        and immediate(img, 0xA7E52C, 0x1A5C) == state
        and wide(img, 0xA803F8) == 0x0F82003C
        and immediate(img, 0xA80402, 0xF0C) == state,
        "DSP state update, read and bulk reference",
    )
    check(
        immediate(img, 0xA7AF62, 0xF15) == 0x25CDE4
        and immediate(img, 0xA7AF68, 0xF14) == 0x25C6A8
        and immediate(img, 0xA7AF76, 0xC00) == 0xC9800006
        and 0x25C6A8 + 201 * 8 <= state
        and stores(img, STOMP, 0x2C4C6C) == [0xA7F202],
        "Separate route packet and block length",
    )
    targets = [STOMP.offset(word(img, STOMP.table + 4 * i)) for i in range(8)]
    check(
        targets == [0xA7EA22, ENTRY, STOP, 0xA7ECD4, RETURN, RETURN, RETURN, 0xA7EE82],
        "Output branch table",
    )
    # Cases 0, 2 and 7 each write M13 (ABI zero) to all four TX pairs.
    for at in (0xA7EA48, 0xA7ECB0, 0xA7EEC0):
        check(immediate(img, at - 6, 0xD02) == 0x80000C, "Clear loop")
        for j, idx in enumerate((3, 2, 5, 4)):
            check(
                immediate(img, at + 6 * j, 0x50FE | idx << 9) == 0x96800000,
                "Expected zero store",
            )
    # Case 3 uses a different set of inputs. Do not label its purpose.
    other = [
        immediate(img, off, op)
        for off, op in ((0xA7ED46, 0xF13), (0xA7ED52, 0xF14), (0xA7ED58, 0xF12))
    ]
    check(other == [0x2C8088, 0x2C7F88, 0x2C4C88], "Other source buffers")
    # Verify the enclosing function reloads its return pointer.
    check(
        wide(img, RETURN + 2) == 0x4DFE0E3F and wide(img, 0xA7EAE0) == 0x083F343F,
        "Outer return via restored I12",
    )
    return {
        "ARM_message": hex(message),
        "synthetic_halfwords_checked": 8,
        "active_selector": hex(state),
        "targets": list(map(hex, targets)),
        "zero_store_loops": [0, 2, 7],
        "main_send_packer": 1,
        "other_sources_case_3": list(map(hex, other)),
        "return_only": [4, 5, 6],
        "block_length_direct_store": "0xa7f202",
        "I12_restore": "0xa7ea68",
        "live_selection_observed": False,
    }


def serial(img, bank):
    cpu = Controller(img)
    cmd = monitor_packet(cpu, bank)
    nodes = [word(cmd, off) for off in (0x5EC, 0x5F8)]
    check(
        nodes == [2, 0],
        "Serial A/B output IDs",
    )
    # For A==2 and B==0, the B output handler writes the L/R values to
    # I1 and I5. This is static control-flow evidence, not execution of B.
    check(
        immediate(img, 0xA7C806, 0x1A51) == 0x25CC94
        and immediate(img, 0xA7C9EA, 0x1A51) == 0x25CCA0,
        "A/B node loads",
    )
    check(
        [
            immediate(img, 0xA7C798 + i * 6, op)
            for i, op in enumerate((0xF11, 0xF15, 0xF13))
        ]
        == [0x2C5288, 0x2C5388, 0x2C5488],
        "I1 I5 I3",
    )
    check(
        wide(img, 0xA7C9DE) == 0x023E0032
        and parcel(img, 0xA7C9E2) == 0x0111
        and wide(img, 0xA7C9F0) == 0x01A88010,
        "Serial A / B output branch",
    )
    for off, opcode in [
        (0xA7C9FA, 0x937C),
        (0xA7C9FC, 0x43BE813F),
        (0xA7CA06, 0x9B7C),
        (0xA7CA08, 0x4BBE813F),
    ]:
        check((wide if opcode > 65535 else parcel)(img, off) == opcode, "Dual store")
    return {
        "ARM_serial_output_ids": nodes,
        "output_dispatch": dispatch(img, cpu),
        "ARM_packet": digest(cmd),
        "B_output_store_buffers": ["0x2c5288", "0x2c5388"],
        "B_output_checked_statically": True,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stock", type=Path)
    ap.add_argument("--dub11", type=Path)
    ap.add_argument("--stage", type=Path)
    ap.add_argument("--dub22", type=Path)
    ap.add_argument(
        "--all-levels",
        action="store_true",
        help="Cross all 451 vectors with all 101 monitor settings",
    )
    args = ap.parse_args()
    img, bank = load(args.stock, "stock")
    data = {
        "scope": "Host execution of dispatch case 1 only. Static DMA and pin lookup. No board or analog test.",
        "serial": serial(img, bank),
        "stock": test_vectors(img, STOMP),
        "monitor": test_vectors(img, STOMP, bank, args.all_levels),
    }
    if args.dub11:
        dub, bank = load(args.dub11, "dub11")
        check(serial(dub, bank) == data["serial"], "Dubshift 1.1 Serial differs")
        check(test_vectors(dub, STOMP) == data["stock"], "Dubshift 1.1 path differs")
        check(
            test_vectors(dub, STOMP, bank, args.all_levels) == data["monitor"],
            "Dubshift 1.1 monitor differs",
        )
        data["dubshift_1.1"] = "same tested path and results"
    if args.stage:
        data["stage_1.7.0"] = test_vectors(reference(args.stage, True), STAGE)
    if args.dub22:
        data["dubshift_2.2.0"] = alternate(reference(args.dub22, False))
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
