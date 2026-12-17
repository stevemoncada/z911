# Board sounds: provenance

All Board audio is **synthesized at runtime with the Web Audio API** in
`mad_xix/web/static/sounds.js`. There are no audio files in the repo, and nothing is sampled,
transcribed or imitated from the TV show (no theme, no "Think!" music, no show sound effects),
per the spec's anti-goals.

| Sound | Where it plays | How it's made (all original, written for MAD XIX) |
| --- | --- | --- |
| Buzz-in | A team wins the buzz on a regular clue | Square + triangle oscillators (~988 / 1480 Hz) gliding down slightly, 0.32 s |
| Time's up | Answer clock expires, buzz window dies with no buzz (or clue killed while open), Final clock ends | Three falling sawtooth tones (G4, E4, C4) and a low sine C3 tail |
| Daily Double | Board enters the Daily Double wager screen | Sine/triangle upward sweep into a C-major arpeggio sparkle |
| Wrong | Host judges a regular clue Wrong (that team is locked out), or a Daily Double wrong | Two slightly detuned square waves (~147 / 151 Hz) sagging to ~125 Hz over a low sine D2, 0.45 s (Z91-1010) |
| Think loop | While the Final Jeopardy clock runs | Original 4-bar loop in D minor at 120 bpm: plucked triangle melody, sine root/fifth bass, high-passed noise "clock tick" on each beat; 8 s, repeats |

Authored by Claude Code for this repo (Z91-1001), 2026-12-16. Free to change; keep anything
added original or CC0, and add a row here with its source and license.

The Board's "Tap to start" screen exists because iOS only allows audio after a user gesture; it
also sets `navigator.audioSession.type = "playback"` (Safari 16.4+) so the iPad's mute setting
doesn't silence the board.
