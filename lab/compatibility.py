"""Check the effect identities after simulated slot reordering. Never writes a preset."""

import struct

from control import STEP, check, digest, fixture, short, topology, word


def migration(cpu, candidate, bank, n):
    moved = []
    incompatible = []
    for i, p in enumerate(bank):
        split, mixer = struct.unpack_from("<bb", p, 0x1E58)
        if (split, mixer) == (6, -1):
            continue
        original = list(p[0x83:0x8F])
        second = original[6:]
        free = [j for j in second if p[0x91 + j] == 255]
        title = p[4:28].split(b"\0")[0].decode("utf8")
        if any(p[0x91 + j] != 255 for j in second[: n - 6]):
            moved.append(title)
        if len(free) < n - 6:
            incompatible.append(title)
            continue
        borrow = free[: n - 6]
        new = original[:6] + borrow + [j for j in second if j not in borrow]
        updated = bytearray(p)
        updated[0x83:0x8F] = bytes(new)
        left = cpu.packet(p)
        right = candidate.packet(updated)

        def path(ids, cmd, a, b):
            return [
                (ids[j], cmd[14 + STEP * j : 128 + STEP * j])
                for j in range(a, b)
                if short(cmd, 16 + STEP * j) != -1
            ]

        # The 27 non-serial factory patches use internal nodes. All their node positions are <= 5.
        check(0 <= split < mixer < 6, "Unexpected factory topology")
        for j, k in zip(
            ((0, split), (split, mixer), (mixer, 6), (6, 12)),
            ((0, split), (split, mixer), (mixer, n), (n, 12)),
        ):
            check(
                path(original, left, *j) == path(new, right, *k),
                "FX or branch membership changed",
            )
    return {
        "affected_nonserial": 27,
        "occupied_slots_moving_without_reorder": moved,
        "fits_after_reordering_empty_slots": 27 - len(incompatible),
        "too_many_occupied_slots_in_B": incompatible,
    }


def monitor_preset(cpu, bank, *, dual=False, reverse=False, ir=0):
    """Exercise the factory Serial path and the Stomp controller output selector."""
    # Basic Bass -> FX Loop(mono L, Send 0, Return 0, Mix 100) -> Twin chain.
    check(dual or not reverse, "Serial has no second Input node")
    nodes = (-1, 4) if dual else (6, -1)
    p = bytearray(topology(fixture(cpu, bank, ir), *nodes))
    p[0x83:0x8F] = bytes([8, 9, 10, 11] + list(range(8)))
    p[0x91 + 11] = 14
    struct.pack_into("<I", p, 0xA0 + 4 * 11, cpu.code(14, 0))
    struct.pack_into("<25f", p, 0xD8 + 100 * 11, 0, 0, 0, 100, *([0] * 21))
    struct.pack_into("<f", p, 0x1D78 + 4, 0)
    struct.pack_into("<f", p, 0x1D78 + 112 + 4, 0)
    if dual:
        # A4 sends the bass out. No return cable. Mute A *at the mixer*
        # so that only B continues through the last two slots on row A.
        struct.pack_into("<2f", p, 0x1C98, int(reverse), 0)
        struct.pack_into("<2f", p, 0x1D08, int(not reverse), 0)
        struct.pack_into("<7f", p, 0x1E84, 0, 0, 100, 0, 0, 50, 0)
    return p


def monitor_packet(cpu, bank):
    cmd = cpu.packet(monitor_preset(cpu, bank))
    check(
        short(cmd, 16 + STEP * 3) == 14
        and struct.unpack_from("<4f", cmd, 28 + STEP * 3) == (0, 0, 0, 100),
        "FX loop pass through",
    )
    check([word(cmd, 20 + STEP * j) for j in (6, 7)] == [4, 30], "Twin and IR")
    check([short(cmd, 16 + STEP * j) for j in (6, 7)] == [4, 7], "AMP and IR groups")
    return cmd


def monitor_probe(cpu, bank):
    cmd = monitor_packet(cpu, bank)
    output_ids = list(cpu.u.mem_read(0x80F9E9CC, 3))
    results = [cpu.call(0x80E014C0, i)[0] for i in range(5)]
    check(
        output_ids == [0, 1, 2] and results == [0, 1, 2, 3, 3],
        "Unexpected Stomp GUI lookup",
    )
    return {
        "GUI_observed_output_table": output_ids,
        "lookup_for_ids_0_to_4": results,
        "command_sha256": digest(cmd),
        "fixture": "3 + FX Loop + 8, AMP in 7 and user IR in 8",
        "FX_loop_values": list(struct.unpack_from("<4f", cmd, 28 + STEP * 3)),
        "arm_command_built": True,
        "independent_headphone_bus": "unknown",
        "phones_mix_in_firmware": False,
    }
