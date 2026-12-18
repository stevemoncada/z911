// MAD XIX Board sounds, synthesized live with WebAudio. Nothing sampled or transcribed from the
// TV show: every sound here is an original tone pattern written in this file (provenance:
// mad_xix/web/SOUNDS.md). A cue with a custom file in static/audio/ (Z91-1031, loaded by
// audio-files.js) plays that file instead, once it has decoded; otherwise the synth plays.
//
//   MadXixSound.unlock()        // call from the tap handler (iOS only allows audio after a tap)
//   MadXixSound.buzz() / .timesUp() / .dailyDouble() / .wrong() / .right() / .whoosh()
//   MadXixSound.buzzersOpen(delay?) / .fanfare(delay?)  // delay in seconds, to follow another sound
//   MadXixSound.think(true|false)  // original "thinking" loop for the Final Jeopardy clock
//   MadXixSound.resume()        // after the page comes back to the foreground
(function () {
  "use strict";

  let ctx = null;
  let out = null; // master gain -> compressor -> speakers
  let thinking = null; // { gain, timer?, src? }

  const CUES = ["whoosh", "dailyDouble", "buzzersOpen", "buzz", "right", "wrong", "timesUp"];
  const files = window.MadXixAudioFiles
    ? MadXixAudioFiles.load(Object.fromEntries([...CUES, "think", "fanfare"].map((c) => [c, c])))
    : { attach() {}, buffer: () => null };

  const midi = (n) => 440 * Math.pow(2, (n - 69) / 12);

  function unlock() {
    try {
      // Safari 16.4+: play through the silent switch like a media app.
      if (navigator.audioSession) navigator.audioSession.type = "playback";
    } catch (_) {
      /* unsupported */
    }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return false;
    if (!ctx) {
      ctx = new AC();
      const comp = ctx.createDynamicsCompressor();
      out = ctx.createGain();
      out.gain.value = 0.9;
      out.connect(comp);
      comp.connect(ctx.destination);
    }
    resume();
    files.attach(ctx);
    // A one-sample silent buffer started inside the gesture fully unlocks older iOS.
    const buf = ctx.createBuffer(1, 1, 22050);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.start(0);
    return true;
  }

  function resume() {
    if (ctx && ctx.state !== "running" && ctx.resume) ctx.resume().catch(() => {});
  }

  const ready = () => ctx && ctx.state !== "closed";

  // Play a cue's custom file (`delay` s from now) on the master bus. False when it has none
  // (yet), so the caller plays its synthesized sound. Overlaps a still-playing copy, like the synth.
  function playFile(cue, delay = 0) {
    const buf = files.buffer(cue);
    if (!buf) return false;
    try {
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(out);
      src.start(ctx.currentTime + delay);
      return true;
    } catch (_) {
      return false;
    }
  }

  // One enveloped oscillator note. `to` glides the pitch; `dest` defaults to the master bus.
  function tone({ type = "sine", freq, to, at = 0, dur = 0.2, vol = 0.25, attack = 0.005, dest }) {
    const t0 = ctx.currentTime + at;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t0);
    if (to) osc.frequency.exponentialRampToValueAtTime(to, t0 + dur);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(vol, t0 + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g);
    g.connect(dest || out);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  }

  // Short filtered noise burst (used as a clock tick).
  function tick(t0, vol, dest) {
    const len = Math.floor(ctx.sampleRate * 0.03);
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / len);
    const src = ctx.createBufferSource();
    const hp = ctx.createBiquadFilter();
    const g = ctx.createGain();
    src.buffer = buf;
    hp.type = "highpass";
    hp.frequency.value = 5000;
    g.gain.value = vol;
    src.connect(hp);
    hp.connect(g);
    g.connect(dest || out);
    src.start(t0);
  }

  // Buzz-in: a bright two-voice "ding" that drops a little.
  function buzz() {
    if (!ready() || playFile("buzz")) return;
    tone({ type: "square", freq: 988, to: 880, dur: 0.32, vol: 0.12 });
    tone({ type: "triangle", freq: 1480, to: 1320, dur: 0.32, vol: 0.18 });
  }

  // Time's up: three falling low tones.
  function timesUp() {
    if (!ready() || playFile("timesUp")) return;
    [392, 330, 262].forEach((f, i) =>
      tone({ type: "sawtooth", freq: f, at: i * 0.24, dur: 0.22, vol: 0.12, attack: 0.01 })
    );
    tone({ type: "sine", freq: 131, at: 0.48, dur: 0.6, vol: 0.25 });
  }

  // Wrong: a short, low, slightly detuned buzz (two square waves a few Hz apart) that sags.
  function wrong() {
    if (!ready() || playFile("wrong")) return;
    tone({ type: "square", freq: 147, to: 123, dur: 0.42, vol: 0.13, attack: 0.01 });
    tone({ type: "square", freq: 151, to: 126, dur: 0.42, vol: 0.1, attack: 0.01 });
    tone({ type: "sine", freq: 73, dur: 0.45, vol: 0.22, attack: 0.01 });
  }

  // Daily Double: a rising whoosh into a sparkling major arpeggio.
  function dailyDouble() {
    if (!ready() || playFile("dailyDouble")) return;
    tone({ type: "sine", freq: 180, to: 1400, dur: 0.75, vol: 0.2, attack: 0.3 });
    tone({ type: "triangle", freq: 90, to: 700, dur: 0.75, vol: 0.12, attack: 0.3 });
    [72, 76, 79, 84, 88].forEach((n, i) =>
      tone({ type: "triangle", freq: midi(n), at: 0.7 + i * 0.08, dur: 0.5, vol: 0.16 })
    );
    tone({ type: "sine", freq: midi(96), at: 1.1, dur: 0.9, vol: 0.08 });
  }

  // Right: a quick bright rising major-third + fifth (E5 -> B5) with a soft octave shimmer.
  function right() {
    if (!ready() || playFile("right")) return;
    tone({ type: "triangle", freq: midi(76), dur: 0.18, vol: 0.2 });
    tone({ type: "triangle", freq: midi(80), at: 0.07, dur: 0.2, vol: 0.17 });
    tone({ type: "triangle", freq: midi(83), at: 0.14, dur: 0.34, vol: 0.2 });
    tone({ type: "sine", freq: midi(95), at: 0.14, dur: 0.34, vol: 0.06 });
  }

  // Buzzers open: a short, quiet upward blip (A5 -> E6), much softer than the buzz-in.
  function buzzersOpen(delay = 0) {
    if (!ready() || playFile("buzzersOpen", delay)) return;
    tone({ type: "sine", freq: 880, to: 1319, at: delay, dur: 0.18, vol: 0.09, attack: 0.01 });
    tone({ type: "triangle", freq: 440, to: 660, at: delay, dur: 0.14, vol: 0.05, attack: 0.01 });
  }

  // Category reveal whoosh: white noise through a band-pass that sweeps up then back down.
  function whoosh() {
    if (!ready() || playFile("whoosh")) return;
    const dur = 0.55;
    const t0 = ctx.currentTime;
    const len = Math.floor(ctx.sampleRate * dur);
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    for (let i = 0; i < len; i++) d[i] = Math.random() * 2 - 1;
    const src = ctx.createBufferSource();
    const bp = ctx.createBiquadFilter();
    const g = ctx.createGain();
    src.buffer = buf;
    bp.type = "bandpass";
    bp.Q.value = 1.2;
    bp.frequency.setValueAtTime(350, t0);
    bp.frequency.exponentialRampToValueAtTime(2800, t0 + 0.3);
    bp.frequency.exponentialRampToValueAtTime(900, t0 + dur);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(0.35, t0 + 0.22);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    src.connect(bp);
    bp.connect(g);
    g.connect(out);
    src.start(t0);
    src.stop(t0 + dur + 0.02);
  }

  // One brass-ish note: two slightly detuned sawtooths through a low-pass whose cutoff swells
  // open on the attack (the "blat"), then settles.
  function brass(freq, at, dur, vol) {
    const t0 = ctx.currentTime + at;
    const lp = ctx.createBiquadFilter();
    const g = ctx.createGain();
    lp.type = "lowpass";
    lp.Q.value = 1;
    lp.frequency.setValueAtTime(freq * 1.5, t0);
    lp.frequency.exponentialRampToValueAtTime(freq * 6, t0 + 0.05);
    lp.frequency.exponentialRampToValueAtTime(freq * 3, t0 + Math.min(0.3, dur));
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(vol, t0 + 0.03);
    g.gain.exponentialRampToValueAtTime(vol * 0.75, t0 + dur * 0.6);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    lp.connect(g);
    g.connect(out);
    for (const cents of [-6, 6]) {
      const osc = ctx.createOscillator();
      osc.type = "sawtooth";
      osc.frequency.value = freq;
      osc.detune.value = cents;
      osc.connect(lp);
      osc.start(t0);
      osc.stop(t0 + dur + 0.02);
    }
  }

  // Winner fanfare: an original C-major call (G4 C5 E5 G5, then an E5-G5 pickup) into a held
  // C-major chord over a low C, ~2.2 s.
  function fanfare(delay = 0) {
    if (!ready() || playFile("fanfare", delay)) return;
    const a = delay;
    [
      [67, 0, 0.14],
      [72, 0.14, 0.14],
      [76, 0.28, 0.14],
      [79, 0.42, 0.3],
      [76, 0.74, 0.12],
      [79, 0.86, 0.12],
    ].forEach(([n, at, dur]) => brass(midi(n), a + at, dur, 0.07));
    [72, 76, 79, 84].forEach((n) => brass(midi(n), a + 1.0, 1.2, 0.045));
    tone({ type: "sine", freq: midi(48), at: a + 1.0, dur: 1.2, vol: 0.22, attack: 0.03 });
    tone({ type: "triangle", freq: midi(96), at: a + 1.0, dur: 0.8, vol: 0.05, attack: 0.02 });
  }

  // ---- think loop ------------------------------------------------------------------------
  // Original 4-bar loop in D minor, 120 bpm, eighth-note grid: a plucked melody over a walking
  // root/fifth bass, with a clock tick on every beat. 32 steps = 8 s; repeats until stopped.
  const STEP = 0.25;
  const MELODY = [
    62, null, 65, 69, null, 67, 65, null, // Dm
    64, null, 67, 72, null, 71, 67, null, // C
    65, null, 70, 74, null, 72, 70, 69, // Bb
    67, null, 64, 61, null, 64, null, null, // A
  ];
  const ROOTS = [38, 36, 34, 33];

  function playStep(step, t, dest) {
    const at = t - ctx.currentTime;
    const n = MELODY[step];
    if (n != null) tone({ type: "triangle", freq: midi(n), at, dur: 0.35, vol: 0.14, dest });
    const bar = Math.floor(step / 8);
    const pos = step % 8;
    if (pos === 0) tone({ type: "sine", freq: midi(ROOTS[bar]), at, dur: 0.9, vol: 0.3, dest });
    if (pos === 4) tone({ type: "sine", freq: midi(ROOTS[bar] + 7), at, dur: 0.9, vol: 0.22, dest });
    if (pos % 2 === 0) tick(t, pos === 0 ? 0.18 : 0.09, dest);
  }

  function think(on) {
    if (!ready()) return;
    if (on && !thinking) {
      const gain = ctx.createGain();
      gain.gain.setValueAtTime(0.0001, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.8, ctx.currentTime + 0.4);
      gain.connect(out);
      const buf = files.buffer("think");
      if (buf) {
        // Custom file: loop it seamlessly (cut to exact bars, see docs/sound-cues.md).
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.loop = true;
        src.connect(gain);
        src.start(ctx.currentTime);
        thinking = { gain, src };
        return;
      }
      let step = 0;
      let next = ctx.currentTime + 0.1;
      const timer = setInterval(() => {
        // Look-ahead scheduler: queue every step due in the next 300 ms.
        if (next < ctx.currentTime) next = ctx.currentTime + 0.05; // resumed after a stall
        while (next < ctx.currentTime + 0.3) {
          playStep(step, next, gain);
          step = (step + 1) % MELODY.length;
          next += STEP;
        }
      }, 60);
      thinking = { gain, timer };
    } else if (!on && thinking) {
      const { gain, timer, src } = thinking;
      thinking = null;
      if (timer) clearInterval(timer);
      gain.gain.cancelScheduledValues(ctx.currentTime);
      gain.gain.setValueAtTime(gain.gain.value, ctx.currentTime);
      gain.gain.linearRampToValueAtTime(0, ctx.currentTime + 0.3);
      if (src) src.stop(ctx.currentTime + 0.35);
      setTimeout(() => gain.disconnect(), 1500);
    }
  }

  window.MadXixSound = {
    unlock,
    resume,
    buzz,
    timesUp,
    dailyDouble,
    wrong,
    right,
    buzzersOpen,
    whoosh,
    fanfare,
    think,
  };
})();
