import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { experiment, readImage, sha, decode } from "../web/patch.mjs";
import { profiles } from "../web/profiles.mjs";
assert.equal(Object.keys(profiles).length, 2);
for (const base of Object.values(profiles)) {
  assert.equal(base.send.code.length, 64);
  assert.ok(base.send.changes.length > 0 && base.send.changes.length <= 390);
  for (const [at] of base.send.changes)
    assert.ok(at >= 0xa7eaec && at < 0xa7ec72);
  for (const w of [7, 8, 9]) {
    const p = base.layouts[w];
    assert.equal(p.changes.length, w === 7 ? 31 : 37);
    assert.equal(p.hash.length, 64);
  }
}
await assert.rejects(readImage(new Uint8Array(8)));
await assert.rejects(readImage(Uint8Array.from([80, 75, 0])));
assert.throws(() => decode(new Uint8Array([17, 0, 0]), 1));
assert.throws(() => decode(new Uint8Array([66, 2, 17, 0, 0]), 3));
assert.deepEqual(
  [...decode(new Uint8Array([21, 1, 2, 3, 4, 17, 0, 0]), 4)],
  [1, 2, 3, 4],
);
for (const path of process.argv.slice(2)) {
  const input = new Uint8Array(await readFile(path));
  const src = await readImage(input);
  const profile = profiles[src.original];
  const pre = await sha(src.image);
  for (const n of [7, 8, 9, "send"]) {
    const { ips, report } = await experiment(src, n);
    assert.equal(report.hardware_tested, false);
    assert.equal(report.flashable, false);
    assert.equal(await sha(src.image), pre);
    assert.equal(Buffer.from(ips.subarray(0, 5)).toString(), "PATCH");
    assert.equal(Buffer.from(ips.subarray(-3)).toString(), "EOF");
    const check = src.image.slice();
    const dv = new DataView(ips.buffer);
    for (let pos = 5; pos < ips.length - 3; pos += 6) {
      assert.equal(dv.getUint16(pos + 3), 1);
      check[dv.getUint32(pos) >>> 8] = ips[pos + 5];
    }
    const plan = n === "send" ? profile.send : profile.layouts[n];
    assert.equal(await sha(check), plan.hash);
    if (n === "send") {
      assert.equal(report.layout, "SEND-LR");
      assert.equal(report.independent_phones, false);
      assert.equal(await sha(check.slice(0xa7eaec, 0xa7ec72)), plan.code);
      assert.deepEqual(report.expected_send, ["bass", "mono guitar"]);
    }
    console.log(profile.base, n, ips.length, report.changed_bytes);
  }
  await assert.rejects(experiment(src, 6));
  src.image[15] ^= 1;
  await assert.rejects(experiment(src, 8));
  await assert.rejects(experiment(src, "send"));
}
console.log("Browser logic tests passed");
