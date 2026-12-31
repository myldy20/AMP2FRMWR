"""Generate a public numeric manifest. No original code or firmware content is exported."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from control import VERSIONS, arm_changes, digest, in_memory, load
from loop_controls import control_changes, shift
from monitor_tx import ENTRY, STOP, program
from signal_path import locate

root = Path(__file__).resolve().parent
record = json.loads((root / "results.json").read_text())
ports = json.loads((root / "ports.json").read_text())
profiles = {}
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("stock")
ap.add_argument("dub11")
ap.add_argument(
    "--builder",
    type=Path,
    help="Optional local Dubshift builder for in-memory SEND round trips",
)
args = ap.parse_args()
for version, path in zip(VERSIONS, (args.stock, args.dub11)):
    data, _ = load(path, version)
    _, pair = locate(data)
    sha, img = VERSIONS[version]
    profiles[sha] = entry = {
        "base": version,
        "image": img,
        "size": len(data),
        "layouts": {},
    }
    code = program()
    if (
        len(code) != STOP - ENTRY
        or digest(code) != ports["monitor"]["code_sha256"]
        or digest(data[ENTRY:STOP]) != ports["stock"]["packer_sha256"]
        or ports["monitor"]["factory_output_matches"] != 99
        or ports["monitor"]["fallback_blocks_compared"] != 451
        or ports["monitor"]["negative_controls"] != 16
        or ports["monitor"]["full_vs_incremental"] != 103
        or not ports["monitor"]["exhaustive"]
        or ports["monitor"]["level_block_combinations"] != 451 * 101
        or ports.get("dubshift_1.1") != "same tested path and results"
    ):
        raise ValueError(
            "Run ports.py --all-levels with both bases before generating the manifest"
        )
    arm = control_changes(data)
    out = in_memory(data, {**arm, ENTRY: code})
    delta = shift(data)
    # Keep full table context for the optional round trip. A window around
    # an individual pointer can be indistinguishable from another empty row.
    ranges = [
        (0xA8810 + delta, 0xA9200 + delta),
        (0xDF058 + delta, 0xDFB00 + delta),
        (ENTRY, STOP),
    ]
    if args.builder:
        cfg = {
            "input": str(Path(path).resolve()),
            "dir": str(args.builder.resolve()),
            "original": sha,
            "expected": digest(out),
            "changes": [(start, out[start:end].hex()) for start, end in ranges],
        }
        built = subprocess.run(
            ["node", str(root / "repack.mjs")],
            input=json.dumps(cfg),
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        )
        print(version, built.stdout.strip(), file=sys.stderr)
    entry["send"] = {
        "hash": digest(out),
        "code": digest(code),
        "tables": digest(b"".join(out[start:end] for start, end in ranges[:2])),
        "changes": [
            [k + i, b]
            for k, buf in sorted({**arm, ENTRY: code}.items())
            for i, b in enumerate(buf)
            if b != data[k + i]
        ],
    }
    for width in (7, 8, 9):
        edits = arm_changes(data, width)
        for core in pair:
            edits.update(core.edits(data, width))
        variant = in_memory(data, edits)
        result = record[version]["experiments"][f"{width}+{12 - width}"]
        if digest(variant) != result["unpacked_research_copy_sha256"]:
            raise ValueError("Re-run the lab before publishing changed profiles")
        changes = [
            [k + i, val]
            for k, buf in sorted(edits.items())
            for i, val in enumerate(buf)
            if val != data[k + i]
        ]
        entry["layouts"][width] = {
            "hash": digest(variant),
            "changes": changes,
            "eligible": result["migration"]["fits_after_reordering_empty_slots"],
        }
print("export const profiles = " + json.dumps(profiles, separators=(",", ":")) + ";")
