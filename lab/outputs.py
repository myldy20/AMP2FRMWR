"""Find candidate output buffers without assigning them to physical jacks."""

import argparse
import json
from pathlib import Path

from compatibility import monitor_probe
from control import Controller, check, digest, load
from signal_path import enc32, parcel, places, segments, wide

# Locations below are in the uncompressed MP-300 image, not in the HTFW container.
# Each trio has the same targets in a different local register order.
GROUPS = {
    "clear_before_routing": [
        (0xA7D24A, 0x0F04),
        (0xA7D262, 0x0F04),
        (0xA7D280, 0x0F04),
    ],
    "chain_B_output_stage": [
        (0xA7C798, 0x0F11),
        (0xA7C79E, 0x0F15),
        (0xA7C7A4, 0x0F13),
    ],
    "common_gain_stage": [(0xA7E376, 0x0F13), (0xA7E370, 0x0F12), (0xA7E37C, 0x0F15)],
    "copy_from_pointers": [(0xA7E8FA, 0x0F14), (0xA7E918, 0x0F14), (0xA7E936, 0x0F14)],
}


def inspect(image, bank):
    check_sites = {}
    for name, locations in GROUPS.items():
        targets = []
        for off, code in locations:
            check(parcel(image, off) == code, "Unrecognized immediate load")
            targets.append(wide(image, off + 2))
        check(targets == [0x2C5288, 0x2C5388, 0x2C5488], "Buffer candidates differ")
        check_sites[name] = [hex(k) for k in targets]
    for off, _ in GROUPS["clear_before_routing"]:
        check(
            parcel(image, off + 6) == 0x0F8C and parcel(image, off + 8) == 0x100,
            "Clear length",
        )
    for off, _ in GROUPS["copy_from_pointers"]:
        check(
            parcel(image, off - 6) == 0x1015
            and parcel(image, off + 6) == 0x0C00
            and parcel(image, off + 8) >> 8 == 64,
            "Copy loop",
        )
    [(start, size)] = [
        (o, n) for k, a, o, n in segments(image) if k == "block" and a == 0x80A00000
    ]
    references = {}
    for ptr in targets:
        references[hex(ptr)] = [
            hex(x - 2)
            for x in places(image, start, start + size, enc32(ptr))
            if 0xF00 <= parcel(image, x - 2) <= 0xF1F
        ]
    return {
        "ARM": monitor_probe(Controller(image), bank),
        "SHARC_candidates": check_sites,
        "immediate_load_offsets": references,
        "block_lengths_bytes": 256,
        "indirect_sources": [
            hex(wide(image, off - 4)) for off, _ in GROUPS["copy_from_pointers"]
        ],
        "examined_sequences_sha256": digest(
            b"".join(
                image[off : off + 18] for group in GROUPS.values() for off, _ in group
            )
        ),
        "connector_mapping": "unknown",
        "limitation": "Shared DSP code may contain inactive paths. A separate buffer does not establish a separate DAC feed.",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stock", type=Path)
    ap.add_argument("dub11", type=Path, nargs="?")
    args = ap.parse_args()
    results = {"stock": inspect(*load(args.stock, "stock"))}
    if args.dub11:
        results["dub11"] = inspect(*load(args.dub11, "dub11"))
        check(results["stock"] == results["dub11"], "Examined output fragments differ")
    print(json.dumps(results, indent=2))
