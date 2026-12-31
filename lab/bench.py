# SPDX-License-Identifier: GPL-3.0-only
"""Generate public, source-free HTFW repack instructions for the MP-300 bench.

The pinned external reference builder runs only on the maintainer's computer.
All literal bytes are addressed in the user's own *edited* payload. We publish
only our changes, offsets, lengths, LZO control words and target digests.
"""

import argparse
import json
import struct
import subprocess
import zipfile
from pathlib import Path

import lzokay
from control import VERSIONS, check, digest, in_memory, load, word
from loop_controls import control_changes, ui_test
from monitor_tx import ENTRY, STOP, program

ROOT = Path(__file__).resolve().parent
START = 124


def literals(data):
    """Classify compressed bytes by decoded offset, or -1 for control.

    Walk the LZO1X token stream once. Both length and content have already
    been independently verified by lzokay. Keep no original literals here.
    """
    from array import array

    out = array("i", [-1]) * len(data)
    x = y = state = 0

    def take():
        nonlocal x
        x += 1
        return data[x - 1]

    def extended(n, mask):
        if n:
            return n
        while not (b := take()):
            mask += 255
        return mask + b

    def run(n):
        nonlocal x, y, state
        if n:
            out[x : x + n] = array("i", range(y, y + n))
            x += n
            y += n
        state = min(4, n)

    if data[x] > 17:
        run(take() - 17)
    while True:
        k = take()
        if k < 16 and not state:
            run(extended(k, 15) + 3)
            continue
        if k >= 64 or k < 16:
            take()
            y += (k >> 5) + 1 if k >= 64 else (3 if state == 4 else 2)
            run(k & 3)
        else:
            low = k < 32
            m = 7 if low else 31
            n = extended(k & m, m) + 2
            pair = take() + (take() << 8)
            if low and not k & 8 and not pair >> 2:
                check(x == len(data) and n == 3, "LZO end")
                return out
            y += n
            run(pair & 3)


def recipe(base, result, payload):
    # The reference LZO compressor restarts dictionary search at fixed
    # boundaries. Align unchanged chunks using unique compressed windows,
    # then use an exact comparison to trim the edges of the changed spans.
    a, b = base[START:], result[START:]
    marks = literals(b)
    ops = []

    def copy(start, n):
        if not n:
            return
        if ops and isinstance(ops[-1], list) and ops[-1][0] + ops[-1][1] == start:
            ops[-1][1] += n
        else:
            ops.append([start, n])

    def changed(i, j):
        while i < j:
            val = marks[i]
            end = i + 1
            if val < 0:
                while end < j and marks[end] < 0:
                    end += 1
                ops.append(b[i:end].hex())
            else:
                while end < j and marks[end] == val + end - i:
                    end += 1
                check(b[i:end] == payload[val : val + end - i], "Literal mapping")
                ops.append([val, end - i, 1])
            i = end

    step = 2048
    i = j = 0
    while j < len(b):
        if a[i : i + step] == b[j : j + step]:
            n = min(step, len(b) - j)
            copy(i + START, n)
            i += n
            j += n
            continue
        n = 0
        while i + n < len(a) and j + n < len(b) and a[i + n] == b[j + n]:
            n += 1
        copy(i + START, n)
        i += n
        j += n
        # Find a common region ahead. All candidates are checked in full.
        end = j + 32
        while end + 96 <= len(b):
            ref = a.find(b[end : end + 96], i, min(i + 131072, len(a)))
            if ref >= 0:
                break
            end += 32
            check(end - j < 126976, "Unbounded compressed change")
        else:
            changed(j, len(b))
            break
        while ref > i and end > j and a[ref - 1] == b[end - 1]:
            ref -= 1
            end -= 1
        changed(j, end)
        i, j = ref, end
    rebuilt = b"".join(
        bytes.fromhex(o)
        if isinstance(o, str)
        else (payload if len(o) == 3 else base)[o[0] : o[0] + o[1]]
        for o in ops
    )
    check(rebuilt == b, "Recipe round trip")
    return ops


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stock", type=Path)
    ap.add_argument("--builder", required=True, type=Path)
    args = ap.parse_args()
    img, _ = load(args.stock, "stock")
    if zipfile.is_zipfile(args.stock):
        with zipfile.ZipFile(args.stock) as z:
            (name,) = [n for n in z.namelist() if n.lower().endswith(".bin")]
            base = z.read(name)
    else:
        base = args.stock.read_bytes()
    check(digest(base) == VERSIONS["stock"][0], "Stock binary")
    report = json.loads((ROOT / "dual.json").read_text())
    mon = report["monitor"]
    check(
        mon["exhaustive"]
        and mon["level_block_combinations"] == 45551
        and mon["negative_controls"] == 17
        and mon["code_sha256"] == digest(program(True))
        and report["route"]["factory_scene_packets_equal"] == 297,
        "Refresh dual.json",
    )
    manifest = {"input": digest(base), "targets": {}}
    table = control_changes(img)
    for mode in ("ui", "dual"):
        edits = dict(table)
        regions = [(0xA8810, 0xA9200), (0xDF058, 0xDFB00)]
        if mode == "dual":
            edits[ENTRY] = program(True)
            regions.append((ENTRY, STOP))
        output = in_memory(img, edits)
        check(ui_test(output) == mon["ui"], "Control descriptors")
        cfg = {
            "input": str(args.stock.resolve()),
            "dir": str(args.builder.resolve()),
            "original": digest(base),
            "expected": digest(output),
            "token_pipe": True,
            "changes": [[a, output[a:b].hex()] for a, b in regions],
        }
        result = subprocess.run(
            ["node", str(ROOT / "repack.mjs")],
            input=json.dumps(cfg).encode(),
            stdout=subprocess.PIPE,
            check=True,
        ).stdout
        head = bytearray(base[:START])
        struct.pack_into("<I", head, 8, len(result))
        check(
            result[:START] == head and word(result, 0x24) == len(output), "HTFW header"
        )
        check(
            lzokay.decompress(result[START:], len(output)) == output,
            "Independent decompression",
        )
        check(
            output[0x458000:ENTRY] == img[0x458000:ENTRY]
            and output[STOP:] == img[STOP:],
            "Unexpected payload difference",
        )
        if mode == "ui":
            check(output[0x458000:] == img[0x458000:], "DSP change in UI test")
        manifest["targets"][mode] = {
            "size": len(result),
            "image": digest(output),
            "bin": digest(result),
            "dsp": digest(output[ENTRY:STOP]),
            "edits": [
                [k + i, c]
                for k, v in sorted(edits.items())
                if k == ENTRY
                for i, c in enumerate(v)
                if c != img[k + i]
            ],
            "tokens": recipe(base, result, output),
        }
    print(
        "export const benchPlans = " + json.dumps(manifest, separators=(",", ":")) + ";"
    )


if __name__ == "__main__":
    main()
