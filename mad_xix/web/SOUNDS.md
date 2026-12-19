# Game sounds: provenance

The built-in Board audio is **synthesized at runtime with the Web Audio API** in
`mad_xix/web/static/sounds.js`. Nothing is sampled, transcribed or imitated from the TV show (no
theme, no "Think!" music, no show sound effects), per the spec's anti-goals.

## Custom sound files (`mad_xix/web/static/audio/`, Z91-1031)

Any cue can be replaced by a file named after it (`buzz.m4a`, `think.m4a`, `phone-won.m4a`, ...;
cue list and file spec in `docs/sound-cues.md`); cues without a file keep the synth below.
The files are **gitignored and deploy-only**. For game night Steve chose to use show audio
privately (2026-12-18), so it must never be committed to this public repo. Add a row per file:

| File | Source | License |
| --- | --- | --- |
| `think.m4a` | Steve's clip `30secondThink.mp4` (TV show Think music), trimmed, -20 LUFS | Not ours: copyrighted show audio, used privately at the party. **Gitignored, never committed** |
| `wrong.m4a` | Steve's clip `buzzerWrong.mp4`, 0.64-1.83 s, -16 LUFS | Same: show audio, deploy-only |
| `dailyDouble.m4a` | Steve's clip `dailyDouble.mp4`, 0.06-3.06 s, -16 LUFS | Same: show audio, deploy-only |
| `timesUp.m4a` | Steve's clip `timesup.mp4`, 0.13-0.62 s, -16 LUFS | Same: show audio, deploy-only |

## Built-in synthesized sounds

| Sound | Where it plays | How it's made (all original, written for MAD XIX) |
| --- | --- | --- |
| Buzz-in | A team wins the buzz on a regular clue | Square + triangle oscillators (~988 / 1480 Hz) gliding down slightly, 0.32 s |
| Time's up | Answer clock expires, buzz window dies with no buzz (or clue killed while open), Final clock ends | Three falling sawtooth tones (G4, E4, C4) and a low sine C3 tail |
| Daily Double | Board enters the Daily Double wager screen | Sine/triangle upward sweep into a C-major arpeggio sparkle |
| Wrong | Host judges a regular clue Wrong (that team is locked out), or a Daily Double wrong | Two slightly detuned square waves (~147 / 151 Hz) sagging to ~125 Hz over a low sine D2, 0.45 s (Z91-1010) |
| Right | Host judges a regular clue or Daily Double Right, or the tiebreaker Right (then the winner fanfare follows ~0.45 s later) (Z91-1028) | Three quick triangle notes rising E5 → G#5 → B5 with a quiet sine B6 shimmer, ~0.5 s |
| Buzzers open | Buzzers open from reading, or reopen after a Wrong (delayed 0.5 s so it follows the wrong sting); regular clue and tiebreaker (Z91-1028) | Quiet sine glide A5 → E6 over a soft triangle an octave down, 0.18 s |
| Category whoosh | A hidden category title flips in during the reveal; one whoosh per reveal even for "Reveal all" (Z91-1028) | 0.55 s white noise through a band-pass sweeping 350 → 2800 → 900 Hz, swelling in and out |
| Winner fanfare | Board reaches the Final standings (not when returning from a tiebreaker), and a tiebreaker won (after the Right sting) (Z91-1028) | Brass-ish voices (two ±6-cent detuned sawtooths through a low-pass that swells open) playing an original C-major call G4 C5 E5 G5 · E5 G5, then a held C-major chord over a low sine C3, ~2.2 s |
| Think loop | While the Final Jeopardy clock runs | Original 4-bar loop in D minor at 120 bpm: plucked triangle melody, sine root/fifth bass, high-passed noise "clock tick" on each beat; 8 s, repeats |

## Player phone buzz feedback (`mad_xix/web/static/phone-sounds.js`, Z91-1025)

Same rules: synthesized at runtime with the Web Audio API, no files, nothing from the show. The
phone's AudioContext is created/resumed inside the buzz tap itself, so iOS allows it.

| Sound | Where it plays | How it's made (all original, written for MAD XIX) |
| --- | --- | --- |
| Won ding | This phone won the buzz (`buzz_result` `won`) | Two triangle notes rising E6 → A6 (~1319 / 1760 Hz) with a quiet sine A7 shimmer, ~0.45 s |
| Too early | Buzzed before the buzzers opened (`early` / `locked_out`) | Sawtooth ~110 Hz + square ~116 Hz beating against each other, both sagging ~11%, 0.38 s |
| Soft thud | Beaten to it (`too_late`; own team re-buzzing gets silent `already_in`), team locked out (`team_locked`), buzzers not open (`ignored`) | One sine dropping 180 → 70 Hz, 0.22 s |

Authored by Claude Code for this repo (Z91-1001), 2026-12-16. Free to change; keep anything
added original or CC0, and add a row here with its source and license.

The Board's "Tap to start" screen exists because iOS only allows audio after a user gesture; it
also sets `navigator.audioSession.type = "playback"` (Safari 16.4+) so the iPad's mute setting
doesn't silence the board.
