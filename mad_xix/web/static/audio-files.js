// MAD XIX custom sound files (Z91-1031). Loads the files the server lists at /mad-xix/audio
// (one per cue, in static/audio/; spec in docs/sound-cues.md) and hands back decoded buffers.
// A cue with no file, or whose file hasn't decoded yet or failed to, gets null: the caller
// plays its synthesized sound instead.
//
//   const files = MadXixAudioFiles.load({ buzz: "buzz", won: "phone-won" }); // cue -> file name
//   files.attach(ctx)     // with the AudioContext, once it exists (from the unlock tap)
//   files.buffer("buzz")  // AudioBuffer or null
(function () {
  "use strict";

  function load(names) {
    const raw = {}; // cue -> ArrayBuffer, fetched but not decoded yet
    const buffers = {}; // cue -> AudioBuffer
    let ctx = null;

    const warn = (cue, err) =>
      console.warn("MAD XIX: sound file for " + cue + " unusable, using the built-in sound", err);

    function decode(cue) {
      if (!ctx || !raw[cue]) return;
      const data = raw[cue];
      delete raw[cue];
      let failed = false;
      const fail = (err) => {
        if (failed) return;
        failed = true;
        warn(cue, err);
      };
      try {
        // Callback form for older Safari; newer browsers also return a promise (swallowed: the
        // error callback already reported it).
        const p = ctx.decodeAudioData(data, (buf) => (buffers[cue] = buf), fail);
        if (p && p.catch) p.catch(fail);
      } catch (err) {
        fail(err);
      }
    }

    fetch("/mad-xix/audio", { cache: "no-cache" })
      .then((r) => (r.ok ? r.json() : { cues: {} }))
      .then((m) =>
        Object.keys(names).forEach((cue) => {
          const url = m && m.cues && m.cues[names[cue]];
          if (!url) return;
          fetch(url)
            .then((r) => {
              if (!r.ok) throw new Error("HTTP " + r.status);
              return r.arrayBuffer();
            })
            .then((data) => {
              raw[cue] = data;
              decode(cue);
            })
            .catch((err) => warn(cue, err));
        })
      )
      .catch(() => {
        /* no manifest (offline, old server): everything stays synthesized */
      });

    return {
      attach(context) {
        if (!context || ctx === context) return;
        ctx = context;
        Object.keys(raw).forEach(decode);
      },
      buffer: (cue) => buffers[cue] || null,
    };
  }

  window.MadXixAudioFiles = { load };
})();
