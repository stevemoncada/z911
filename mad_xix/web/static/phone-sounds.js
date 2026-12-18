// MAD XIX player-phone sounds: buzz feedback, synthesized live with WebAudio, nothing sampled or
// imitated from the TV show (provenance: mad_xix/web/SOUNDS.md). A custom file in static/audio/
// (phone-won/-early/-miss; Z91-1031, loaded by audio-files.js at page load, decoded on the first
// buzz tap) replaces its sound once decoded.
//
//   MadXixPhoneSound.unlock()   // call inside the buzz tap (iOS only allows audio after a gesture)
//   MadXixPhoneSound.won() / .early() / .miss()
(function () {
  "use strict";

  let ctx = null;
  let out = null;

  const files = window.MadXixAudioFiles
    ? MadXixAudioFiles.load({ won: "phone-won", early: "phone-early", miss: "phone-miss" })
    : { attach() {}, buffer: () => null };

  function unlock() {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    try {
      if (!ctx) {
        ctx = new AC();
        out = ctx.createGain();
        out.gain.value = 0.9;
        out.connect(ctx.destination);
        // A one-sample silent buffer started inside the gesture fully unlocks older iOS.
        const src = ctx.createBufferSource();
        src.buffer = ctx.createBuffer(1, 1, 22050);
        src.connect(ctx.destination);
        src.start(0);
      }
      if (ctx.state !== "running" && ctx.resume) ctx.resume().catch(() => {});
      files.attach(ctx);
    } catch (_) {
      ctx = null; // no audio on this device: feedback stays visual
    }
  }

  const ready = () => ctx && ctx.state !== "closed";

  // Play a cue's custom file; false when it has none (yet), so the synth plays instead.
  function playFile(cue) {
    const buf = files.buffer(cue);
    if (!buf) return false;
    try {
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(out);
      src.start(ctx.currentTime);
      return true;
    } catch (_) {
      return false;
    }
  }

  function tone({ type = "sine", freq, to, at = 0, dur = 0.2, vol = 0.25, attack = 0.005 }) {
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
    g.connect(out);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  }

  // Won the buzz: a bright rising two-note "ding-ding" (E6 → A6) with a sine shimmer.
  function won() {
    if (!ready() || playFile("won")) return;
    tone({ type: "triangle", freq: 1319, dur: 0.18, vol: 0.3 });
    tone({ type: "triangle", freq: 1760, at: 0.09, dur: 0.38, vol: 0.32 });
    tone({ type: "sine", freq: 3520, at: 0.09, dur: 0.3, vol: 0.06 });
  }

  // Too early: a harsh low sawtooth buzz, two voices beating against each other.
  function early() {
    if (!ready() || playFile("early")) return;
    tone({ type: "sawtooth", freq: 110, to: 98, dur: 0.38, vol: 0.2, attack: 0.008 });
    tone({ type: "square", freq: 116, to: 103, dur: 0.38, vol: 0.12, attack: 0.008 });
  }

  // Beaten / locked out / not open: a soft low thud (sine dropping fast).
  function miss() {
    if (!ready() || playFile("miss")) return;
    tone({ type: "sine", freq: 180, to: 70, dur: 0.22, vol: 0.4, attack: 0.004 });
  }

  window.MadXixPhoneSound = { unlock, won, early, miss };
})();
