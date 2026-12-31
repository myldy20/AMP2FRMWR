"""Offline routing experiment. Usage: python run.py stock.zip [dubshift-1.1.bin]"""

import argparse
import json
import struct
import subprocess
from collections import Counter
from pathlib import Path

from compatibility import migration, monitor_probe
from control import (
    HEADER,
    PRESET,
    STEP,
    VERSIONS,
    Controller,
    arm_changes,
    check,
    digest,
    fixture,
    in_memory,
    load,
    markers,
    order,
    short,
    strip_routing,
    topology,
    word,
)
from signal_path import comparison, locate

SLOTS = list(range(12))
TEMPLATES = {
    (-1, -1): "Parallel",
    (6, -1): "Serial",
    (0, 6): "Split -> Mix",
    (-1, 6): "A/B -> Y",
    (0, -1): "Y -> A/B",
}
PAIRS = [
    (a, b) for a in range(-1, 7) for b in range(-1, 7) if a == -1 or b == -1 or a < b
]


def expected(width, split, mix):
    flags = [[0, 0] for _ in SLOTS]
    if 0 <= split < 6:
        flags[split][0], flags[width][0] = 1, 2
        if split:
            flags[split - 1][0] = 3
    seq = SLOTS
    if mix >= 0:
        edge = width if mix == 6 else mix
        if edge:
            flags[edge - 1][1] = 4
        flags[11][1] = 5
        if edge != width:
            flags[edge][1] = 6
            seq = SLOTS[:edge] + SLOTS[width:] + SLOTS[edge:width]
    return [tuple(v) for v in flags], [seq.index(i) for i in SLOTS]


def check_packet(data, split, mix, width):
    check(
        (markers(data), order(data)) == expected(width, split, mix),
        f"Failed {width}/{split}/{mix}",
    )
    check(
        (short(data, 0x604), short(data, 0x620)) == (split, mix),
        "Changed topology token",
    )
    check([short(data, 12 + i * STEP) for i in SLOTS] == SLOTS, "Position")
    check(sorted(order(data)) == SLOTS, "Order not a permutation")


def count_delta(image, changes):
    return sum(
        x != y
        for off, p in changes.items()
        for x, y in zip(image[off : off + len(p)], p)
    )


def guard_test(image, p):
    # Stop before the error routine in the unmodified firmware.
    out = {}
    for name, fn, src in (("split", 0x29810, (1, -1)), ("mixer", 0x278C8, (0, 3))):
        for limit in (6, 8):
            c = Controller(image)
            c.u.mem_write(PRESET, topology(p, *src))
            if limit == 8:
                check(image[fn + 14 : fn + 16] == bytes([7, 0x28]), "guard mismatch")
                c.u.mem_write(fn + 14 - HEADER, bytes([9]))
            c.call(fn - HEADER, 8, stop=(fn + 0x2C if limit == 6 else 0x209D0) - HEADER)
            if limit == 6:
                out[name + "_original"] = "guard rejected 8"
            else:
                q = bytes(c.u.mem_read(PRESET, 8700))
                current = struct.unpack_from("<bb", q, 0x1E58)
                check(
                    8 in current and not any(any(v) for v in markers(c.packet(q))),
                    "Guard test",
                )
                out[name + "_raised_limit"] = {"tokens": current, "markers": 0}
    return out


def factory_packets(cpu, bank):
    return [cpu.packet(p, scene) for p in bank for scene in range(3)]


def test_ir(cpu, bank, positions, original):
    done, uid = 0, 0
    summed = bytearray()
    for user in range(50):
        for slot in positions:
            # Deliberately vary the position of one nonzero sample over a 2048-float test vector.
            impulse = bytearray(8192)
            struct.pack_into(
                "<f",
                impulse,
                ((user * 37 + slot * 11) % 2048) * 4,
                0.25 + (user % 8) / 16,
            )
            data = fixture(cpu, bank, user, slot)
            q = cpu.packet(data)
            check_packet(q, -1, -1, 8)
            check(
                short(q, 16 + slot * STEP) == 7
                and word(q, 20 + slot * STEP) == 30 + user,
                "IR type/index",
            )
            check(short(q, 14 + slot * STEP) == 1, "IR off")
            check(
                all(
                    short(q, 14 + STEP * i) == 1 and short(q, 16 + STEP * i) >= 0
                    for i in SLOTS
                ),
                "Empty block",
            )
            amp = 7 if slot == 6 else 6
            check(
                short(q, 16 + amp * STEP) == 4 and word(q, 20 + amp * STEP) == 4,
                "Black Twin",
            )
            check(q == original.packet(data), "Parallel controller difference")
            pay = cpu.ir(user, slot, bytes(impulse))
            check(pay == original.ir(user, slot, bytes(impulse)), "IR command changed")
            summed.extend(bytes.fromhex(digest(pay)))
            done += 1
            uid += slot == 7
    return {
        "user_slots": 50,
        "tested_positions": len(positions),
        "IR_transactions": done,
        "twin_at_7_ir_at_8": uid,
        "original_payloads_matched": done,
        "test_bytes_per_IR": 8192,
        "ordered_hashes_sha256": digest(summed),
        "storage": "synthetic mock",
        "read_device": False,
    }


def test_one(version, image, bank, reference=None, builder=None, original_path=None):
    cpu = Controller(image)
    original = factory_packets(cpu, bank)
    if reference is not None:
        check(original == reference, "Stock vs Dubshift difference")
    counts = Counter(struct.unpack_from("<bb", p, 0x1E58) for p in bank)
    for i, q in enumerate(original):
        check_packet(q, *struct.unpack_from("<bb", bank[i // 3], 0x1E58), 6)
    empty = [
        sum(
            p[0x1C30 + j * 14 : 0x1C30 + j * 14 + 12] == bytes([255]) * 12 for p in bank
        )
        for j in range(3)
    ]
    _, cores = locate(image)
    baseline = [d.infer(image) for d in cores]
    check(
        all(x["coherent"] and x["direct_A_end"] == 6 for x in baseline), "Expected 6+6"
    )
    info = {
        "firmware_sha256": VERSIONS[version][0],
        "image_sha256": digest(image),
        "factory_presets": len(bank),
        "factory_presets_by_split_mix": {str(k): v for k, v in counts.items()},
        "factory_empty_scene_entries_by_index": empty,
        "factory_command_positions": len(original),
        "original_commands_sha256": digest(b"".join(original)),
        "stock_fragments": baseline,
        "original_guard": guard_test(image, bank[22]),
        "experiments": {},
    }
    info["phones"] = monitor_probe(cpu, bank)
    case = fixture(cpu, bank)
    wrong = Controller(in_memory(image, arm_changes(image, 8, ordinal=False)))
    bad = order(wrong.packet(topology(case, 0, 6)))
    check(sorted(bad) != SLOTS, "Negative control unexpectedly valid")
    info["markers_only_invalid_order_zero_based"] = bad
    # Negative controls consider the input comparator alone, without changing the output addresses.
    stale = in_memory(image, {c.at + 2: struct.pack("<H", 8) for c in cores})
    check(
        not any(c.infer(stale)["coherent"] for c in cores),
        "Expected stale buffer references",
    )
    info["comparator_only_detected_as_incoherent"] = True
    for width in (7, 8, 9):
        shape = f"{width}+{12 - width}"
        arm = arm_changes(image, width)
        dsp = {k: v for f in cores for k, v in f.edits(image, width).items()}
        patched = in_memory(image, {**arm, **dsp})
        check(len(arm) == 14 and len(dsp) == 14, "Patch count")
        check(image[0x458000:0x4ACFC0] == patched[0x458000:0x4ACFC0], "Factory bank")
        check(image[0x209D0:0x20B70] == patched[0x209D0:0x20B70], "IR routine")
        check(image[0x3974:0x39C4] == patched[0x3974:0x39C4], "IR transfer")
        indirect = [f.infer(patched) for f in cores]
        check(
            all(s["coherent"] and s["direct_A_end"] == width for s in indirect),
            "Path mismatch",
        )
        test = Controller(patched)
        same, total = 0, 0
        for i, p in enumerate(bank):
            split, mix = struct.unpack_from("<bb", p, 0x1E58)
            for scene in range(3):
                q = test.packet(p, scene)
                ref = original[3 * i + scene]
                check_packet(q, split, mix, width)
                check(
                    strip_routing(q) == strip_routing(ref),
                    "Unexpected change to module payload",
                )
                total += 1
                same += q == ref
        templates = {}
        for split, mix in PAIRS:
            q = topology(case, split, mix)
            a, b = cpu.packet(q), test.packet(q)
            check_packet(a, split, mix, 6)
            check_packet(b, split, mix, width)
            check(strip_routing(a) == strip_routing(b), "Non-routing bytes changed")
            if (split, mix) in TEMPLATES:
                templates[TEMPLATES[split, mix]] = {
                    "different_bytes": sum(x != y for x, y in zip(a, b)),
                    "markers_slots_one_based": {
                        i + 1: v for i, v in enumerate(markers(b)) if any(v)
                    },
                    "order_zero_based": order(b),
                    "processor_tags": [short(b, 0x82 + i * STEP) for i in SLOTS],
                }
        check(
            templates["Parallel"]["different_bytes"] == 0
            and templates["Serial"]["different_bytes"] == 0,
            "Unexpected parallel or serial ARM command",
        )
        run = {
            "changed_bytes_ARM": count_delta(image, arm),
            "changed_bytes_DSP": count_delta(image, dsp),
            "different_ARM_fields": len(arm),
            "different_DSP_fields": len(dsp),
            "factory_commands_effect_data_preserved": total,
            "factory_commands_identical": same,
            "synthetic_split_mix_cases": len(PAIRS),
            "templates": templates,
            "DSP_static_model": indirect,
            "unpacked_research_copy_sha256": digest(patched),
        }
        run["migration"] = migration(cpu, test, bank, width)
        if width == 8:
            run["IR_and_Black_Twin"] = test_ir(test, bank, SLOTS, cpu)
        if builder:
            cfg = {
                "input": str(Path(original_path).resolve()),
                "dir": str(Path(builder).resolve()),
                "original": VERSIONS[version][0],
                "expected": digest(patched),
                "changes": [
                    (off, x.hex()) for off, x in sorted({**arm, **dsp}.items())
                ],
            }
            result = subprocess.run(
                ["node", str(Path(__file__).with_name("repack.mjs"))],
                input=json.dumps(cfg),
                text=True,
                stdout=subprocess.PIPE,
                check=True,
            )
            run["browser_builder_check"] = json.loads(result.stdout)
        info["experiments"][shape] = run
        print(version, shape, "ARM command and static DSP checks passed", flush=True)
    return info, original


def main():
    parser = argparse.ArgumentParser(
        description="Offline MP-300 routing analysis. No device or firmware output."
    )
    parser.add_argument("stock", help="Official MP-300 V2.5.0 .zip or .bin")
    parser.add_argument(
        "dub11", nargs="?", help="Optional personal build of Dubshift 1.1 (.bin)"
    )
    parser.add_argument(
        "--json", help="Write a new .json report. Existing files are never overwritten."
    )
    parser.add_argument(
        "--builder",
        help="Optional folder with verified public patch.js and lzo.js, Node 24",
    )
    args = parser.parse_args()
    if args.json:
        check(
            Path(args.json).suffix == ".json" and not Path(args.json).exists(),
            "Use a new .json path",
        )
    base, bank = load(args.stock, "stock")
    other = load(args.dub11, "dub11") if args.dub11 else None
    report = {
        "target": "Hotone Ampero II Stomp MP-300",
        "evidence": "ARM Thumb execution to transport + static SHARC fragment model",
        "limitations": [
            "No I/O device",
            "No SHARC audio execution",
            "No editor or IR file import",
            "No saved upgrade file",
        ],
    }
    report["stock"], original = test_one(
        "stock", base, bank, builder=args.builder, original_path=args.stock
    )
    if other:
        check(bank == other[1], "Factory bank differs")
        report["comparison"] = comparison(base, other[0])
        report["dub11"], _ = test_one(
            "dub11",
            *other,
            reference=original,
            builder=args.builder,
            original_path=args.dub11,
        )
        report["comparison"]["identical_command_positions"] = len(original)
    if args.json:
        with open(args.json, "x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    else:
        print(json.dumps(report, indent=2))
    print(
        "Offline checks complete. No audio was processed and no firmware file was generated."
    )


if __name__ == "__main__":
    main()
