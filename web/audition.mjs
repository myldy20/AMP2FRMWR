// SPDX-License-Identifier: GPL-3.0-only
// Left input = isolated bass. Right input = already-folded mono guitar.
// The stereo DSP is checked separately by lab/ports.py.
export function monitorWeights(percent) {
  if (!Number.isInteger(percent) || percent < 0 || percent > 100)
    throw new RangeError("Mon Bass должен быть целым числом от 0 до 100.");
  const bass = Math.fround(percent * Math.fround(0.01));
  return [bass, Math.fround(1 - bass)];
}

export function previewBus(ctx, source, percent, desk) {
  const splitter = ctx.createChannelSplitter(2);
  const [bass, guitar, monitor, direct, output] = Array.from(
    { length: 5 },
    () => ctx.createGain(),
  );
  // The direct stereo tap never passes through the balance controls.
  source.connect(direct);
  source.connect(splitter);
  splitter.connect(bass, 0);
  splitter.connect(guitar, 1);
  bass.connect(monitor);
  guitar.connect(monitor);
  monitor.connect(output);
  direct.connect(output);
  output.gain.value = 0.2;
  const [b, g] = monitorWeights(percent);
  bass.gain.value = b;
  guitar.gain.value = g;
  monitor.gain.value = desk ? 0 : 1;
  direct.gain.value = desk ? 1 : 0;
  function ramp(node, target) {
    const now = ctx.currentTime;
    const param = node.gain;
    if (param.cancelAndHoldAtTime) param.cancelAndHoldAtTime(now);
    else {
      const value = param.value;
      param.cancelScheduledValues(now);
      param.setValueAtTime(value, now);
    }
    param.linearRampToValueAtTime(target, now + 0.008);
  }
  return {
    output,
    balance(value) {
      const [b, g] = monitorWeights(value);
      ramp(bass, b);
      ramp(guitar, g);
    },
    desk(on) {
      ramp(direct, on ? 1 : 0);
      ramp(monitor, on ? 0 : 1);
    },
    disconnect() {
      for (const n of [source, splitter, bass, guitar, monitor, direct, output])
        n.disconnect();
    },
  };
}

// Two steady calibration tones at a low level. No playback on page load.
export function calibration(ctx) {
  const sr = ctx.sampleRate;
  const buffer = ctx.createBuffer(2, sr * 8, sr);
  for (let ch = 0; ch < 2; ch++) {
    const signal = buffer.getChannelData(ch);
    const frequency = ch ? 440 : 110;
    for (let i = 0; i < signal.length; i++) {
      const fade = Math.min(
        1,
        i / (sr * 0.025),
        (signal.length - 1 - i) / (sr * 0.025),
      );
      signal[i] =
        Math.sin((2 * Math.PI * frequency * i) / sr) * fade * (ch ? 0.18 : 0.3);
    }
  }
  return buffer;
}
