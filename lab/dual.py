# SPDX-License-Identifier: GPL-3.0-only
"""A/B-Y monitor routing. Host-only tests for the MP-300, no USB access."""

import argparse
import json
import struct
from pathlib import Path

from compatibility import monitor_preset
from control import (
    STEP,
    Controller,
    check,
    digest,
    in_memory,
    load,
    order,
    short,
    topology,
    word,
)
from loop_controls import RAM_DELTA, control_changes
from monitor_tx import ENTRY, RETURN, STOP, program
from packer import execute, unpack_code
from ports import STOMP, dispatch, test_vectors, trace, vectors
from run import PAIRS, check_packet
from signal_path import parcel, wide


def route_tests(img, bank):
    cpu = Controller(img)
    candidate = in_memory(img, {**control_changes(img), ENTRY: program(True)})
    edited = Controller(candidate)
    for offset, names in [
        (
            0x8CDFC,
            [
                "Input",
                "FX RTN",
                "USB OUT 3/4",
                "USB OUT 5/6",
                "USB OUT 7/8",
                "Chain A",
                "None",
            ],
        ),
        (0x8D8A8, ["L", "R", "Sum", "Stereo"]),
        (0x8E5A4, ["Output", "FX SND", "Chain B", "None"]),
    ]:
        check(
            [edited.name_at(RAM_DELTA + offset + 4 * k) for k in range(len(names))]
            == names,
            "Input/output label table",
        )
    # Static evidence for A6 -> first TX source when A's output selector is zero.
    for pos, op, addr in [
        (0xA7C5C8, 0x1A52, 0x25CC94),
        (0xA7C5D8, 0xF13, 0x2C5288),
        (0xA7C5DE, 0xF15, 0x2C5288),
        (0xA7C5F6, 0xF11, 0x2C6088),
        (0xA7C626, 0x100C, 0x25CC9C),
        (0xA7C644, 0x1001, 0x25CC98),
    ]:
        check(parcel(img, pos) == op and wide(img, pos + 2) == addr, "Output node A")
    check(
        wide(img, 0xA7C5CE) == 0x01A88120
        and parcel(img, 0xA7C5D2) == 0x72E
        and wide(img, 0xA7C662) == 0x5BBE8013
        and parcel(img, 0xA7C668) == 0x9BB2,
        "A store",
    )
    dispatch(img, cpu)
    _, count, initial, destinations = trace(img, STOMP)
    sources = [STOMP.audio + 256 * i for i in (0, 1, 2, 5, 6, 7, 8)]
    tags = list(vectors())[-2]
    args = (ENTRY, RETURN, count, dict(zip(sources, tags)), destinations, initial)
    stock, _ = execute(unpack_code(img, ENTRY, STOP), *args)
    ops = unpack_code(candidate, ENTRY, STOP)

    def run(packet):
        return execute(ops, *args, packet)[0]

    def set_pair(p, on, balance, scene=0):
        slot = p[0x83 + 3]
        struct.pack_into("<ff", p, 0xD8 + 1400 * scene + slot * 100 + 16, on, balance)

    def probe(reverse=False, ir=0):
        p = monitor_preset(edited, bank, dual=True, reverse=reverse, ir=ir)
        set_pair(p, 1, 35)
        q = edited.packet(p)
        check_packet(q, -1, 4, 6)
        check(
            order(q) == [0, 1, 2, 3, 10, 11, 4, 5, 6, 7, 8, 9], "A/B-Y execution order"
        )
        check(
            (word(q, 0x5DC), word(q, 0x5E4))
            == ((1 << 16, 0) if reverse else (0, 1 << 16)),
            "Separate L/R inputs",
        )
        check(
            (word(q, 0x5EC), word(q, 0x5F8)) == (0, 3), "A to Output and B into mixer"
        )
        check(
            struct.unpack_from("<6f", q, 0x190) == (0, 0, 0, 100, 1, 35),
            "Loop controls",
        )
        check(
            struct.unpack_from("<6f", q, 0x62C) == (0, 0, 0, 100, 0, 50)
            and short(q, 0x644) == 0,
            "A muted only at mixer",
        )
        check(
            short(q, 16 + STEP * 6) == 4 and word(q, 20 + STEP * 6) == 4,
            "B1 Black Twin",
        )
        check(
            short(q, 16 + STEP * 7) == 7 and word(q, 20 + STEP * 7) == 30 + ir,
            "B2 User IR",
        )
        check(q == cpu.packet(p), "ARM packet changed")
        return p, q

    p, packet = probe()
    enabled = run(packet)
    check(enabled[0] != stock[0] and enabled[1:] == stock[1:], "Positive control")
    check(run(probe(True)[1]) == enabled, "Swapped input selection")
    # Exercise all topology pairs with the same FX Loop and its switch on.
    accepted = []
    for split, mix in PAIRS:
        q = edited.packet(topology(p, split, mix))
        check_packet(q, split, mix, 6)
        if run(q) != stock:
            accepted.append((split, mix))
    check(accepted == [(-1, 4)], "Unexpected topology activation")
    # Try all saved positions of the module, including remapped storage.
    for j in range(12):
        other = bytearray(p)
        other[0x86], other[0x83 + j] = other[0x83 + j], other[0x86]
        check(run(edited.packet(other)) == (enabled if j == 3 else stock), "Slot guard")
    # A blank board with only A4 populated should still be eligible.
    bare = bytearray(p)
    for j in range(12):
        if j != bare[0x86]:
            bare[0x91 + j] = 255
            bare[0x1C30 + j] = 0
    check(run(edited.packet(bare)) == enabled, "Single effect test")
    # Independent saved scene records: first switch on, second off, third on.
    # Real on-device writes, linked scenes and transitions are not modelled.
    test = bytearray(p)
    cases = [(1, 0), (0, 50), (1, 100)]
    for scene, (on, value) in enumerate(cases):
        start = 0xD8 + scene * 1400
        test[start : start + 1200] = p[0xD8 : 0xD8 + 1200]
        start = 0x1C30 + scene * 14
        test[start : start + 12] = p[0x1C30 : 0x1C30 + 12]
        set_pair(test, on, value, scene)
    for scene in (0, 1, 2, 0):
        q = edited.packet(test, scene)
        on, value = cases[scene]
        check(struct.unpack_from("<ff", q, 0x1A0) == (on, value), "Wrong scene")
        result = run(q)
        check((result != stock) == bool(on), "Scene enable")
        if on:
            check(
                result[0][1::2] == enabled[0][1::2], "Desk changed with scene balance"
            )
        check(run(edited.packet(bank[0])) == stock, "Return to factory packet")
    for preset in bank:
        for scene in range(3):
            q = edited.packet(preset, scene)
            check(
                q == cpu.packet(preset, scene) and run(q) == stock, "Factory regression"
            )
    for ir in range(50):
        probe(ir=ir)
        impulse = bytearray(8192)
        struct.pack_into("<f", impulse, ir * 8, 0.25)
        check(
            edited.ir(ir, 7, bytes(impulse)) == cpu.ir(ir, 7, bytes(impulse)),
            "IR command",
        )
    return {
        "packet_sha256": digest(packet),
        "inputs": ["L/R", "R/L"],
        "A4": "FX Loop, Mono L, Mix 100, SEND L/R On",
        "mixer": "after A4, A level 0, B level 100, master 50, sum off",
        "order": [
            "A1",
            "A2",
            "A3",
            "A4",
            "B1",
            "B2",
            "B3",
            "B4",
            "B5",
            "B6",
            "A5",
            "A6",
        ],
        "output_A": "Output",
        "output_A_checked_statically": True,
        "topologies_tested": len(PAIRS),
        "matching_topologies": accepted,
        "slot_positions_tested": 12,
        "single_module_accepted": True,
        "synthetic_scene_values": cases,
        "factory_scene_packets_equal": len(bank) * 3,
        "B1": "Black Twin",
        "B2_user_IR_commands_equal": 50,
        "storage": "synthetic only",
        "physical_inputs_or_outputs_measured": False,
        "save_reload_tested": False,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stock", type=Path)
    ap.add_argument("--dub11", type=Path)
    ap.add_argument("--all-levels", action="store_true")
    args = ap.parse_args()
    result = {
        "scope": "Synthetic A/B-Y preset, real ARM routines and output packer model. No complete signal chain or hardware execution."
    }
    for version, path in (("stock", args.stock), ("dub11", args.dub11)):
        if not path:
            continue
        img, bank = load(path, version)
        routes = route_tests(img, bank)
        report = test_vectors(img, STOMP, bank, args.all_levels, dual=True)
        if version == "stock":
            result.update(route=routes, monitor=report)
        else:
            check(
                routes == result["route"] and report == result["monitor"],
                "Dubshift difference",
            )
            result["dubshift_1.1"] = "same tested path and results"
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
