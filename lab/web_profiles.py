"""Generate a public numeric manifest. No original code or firmware content is exported."""

import json
import sys
from pathlib import Path

from control import VERSIONS, arm_changes, digest, in_memory, load
from signal_path import locate

root = Path(__file__).resolve().parent
record = json.loads((root / "results.json").read_text())
profiles = {}
if len(sys.argv) != 3:
    raise SystemExit("python lab/web_profiles.py stock.zip dub11.bin")
for version, path in zip(VERSIONS, sys.argv[1:]):
    data, _ = load(path, version)
    _, pair = locate(data)
    sha, img = VERSIONS[version]
    profiles[sha] = entry = {
        "base": version,
        "image": img,
        "size": len(data),
        "layouts": {},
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
