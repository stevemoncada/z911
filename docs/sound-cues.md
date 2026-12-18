# MAD XIX sound cues

Every sound the game makes, when it plays, and how long it lasts. Today every sound is synthesized in
the browser: the TV's in `mad_xix/web/static/sounds.js`, the phones' in `phone-sounds.js`.
The host phone is silent.

General rules:

- **TV:** sounds play only after **Tap to start**. They fire on a change of game state, never on
  the first load or a reconnect.
- **Phones:** sounds play only on the phone that buzzed, as the reply to its own buzz.

## Board (TV)

| Cue | Code | When it plays | Length |
| --- | --- | --- | --- |
| Category reveal | `whoosh` | A category title flips in at the start of Single or Double (host "Reveal next"). "Reveal all" plays it once, not six times. | 0.55 s |
| Daily Double | `dailyDouble` | The board switches to the Daily Double wager screen. | 2.0 s |
| Buzzers open | `buzzersOpen` | The host opens the buzzers (regular clue or tiebreaker). When the buzzers reopen after a Wrong, it starts 0.5 s late so it follows the Wrong sound. | 0.18 s |
| Buzz-in | `buzz` | A team wins the buzz (regular clue or tiebreaker). It plays together with the team-colour wash. | 0.32 s |
| Right | `right` | The host judges a response Right: regular clue, Daily Double or tiebreaker. | 0.48 s |
| Wrong | `wrong` | The host judges a response Wrong: regular clue, Daily Double or tiebreaker. | 0.45 s |
| Time's up | `timesUp` | The answer clock runs out, the buzz window closes with no buzz (or the host ends the clue while the buzzers are open), or the Final clock ends. | 1.1 s |
| Think loop | `think` | Plays for as long as the Final clock runs (60 s by default). It is an 8 s loop that fades in over 0.4 s and out over 0.3 s. | 8 s loop |
| Winner fanfare | `fanfare` | The final standings appear. After a tiebreaker win it starts 0.45 s after Right. It doesn't replay when you go back to the standings after a tiebreaker. | 2.2 s |

The Final reveal (responses, rulings, wagers) has no sounds; the board shows only the marks and
score changes.

## Player phones

| Cue | Code | When it plays | Length |
| --- | --- | --- | --- |
| Won | `won` | This phone won the buzz ("You're on the clock!"). | 0.47 s |
| Too early | `early` | Buzzed before the buzzers opened; that phone is locked out for the early-buzz lockout setting (1 s by default). | 0.38 s |
| Miss | `miss` | Another phone beat this one, this team is locked out on this clue, or the buzzers aren't open. | 0.22 s |

## Using your own audio files

Drop a file named after its cue into `mad_xix/web/static/audio/` (e.g. `buzz.m4a`), commit, and
deploy (`make deploy-game`). No code change. The board and phones play your file for that cue;
every cue without a file keeps its built-in synthesized sound. If a file is missing, can't be
downloaded or won't decode, the built-in sound plays instead (the page logs one console warning
for that file). Files load in the background when the page opens and are ready after "Tap to
start" (board) or the first buzz tap (phones); until then the built-in sound plays. If a cue has
more than one file, `.m4a` wins over `.mp3` over `.wav`. To check which files the server sees,
open `/mad-xix/audio`.

### Format

| Spec | Value | Why |
| --- | --- | --- |
| Container / codec | **AAC in `.m4a`** (first choice) or **MP3** | Both play in iPad Safari and Chrome and on every phone. Avoid OGG/Opus (older iOS can't play them) and FLAC. WAV works but is about 10x larger. |
| Sample rate | 48 kHz (44.1 kHz is fine) | Matches the iPad's audio output, so it isn't resampled. |
| Channels | Mono for stings and phone sounds; stereo is OK for the fanfare and think loop | It plays through one TV, so stereo width mostly goes unheard. |
| Bitrate | AAC 128 kbps mono / 192 kbps stereo; MP3 160 / 256 kbps | Transparent for short cues and still small. |
| Master | Export from a 24-bit (or at least 16-bit) source | Avoids encoding artifacts in quiet tails. |

### Loudness and edits

| Spec | Value |
| --- | --- |
| Peak | True peak ≤ **-1 dBTP** (no clipping after AAC/MP3 encoding) |
| Stings (everything except the think loop) | About **-16 LUFS** (short-term, measured over the sound), all within ±1 dB of each other so no cue jumps out |
| Buzzers open | About 6 dB quieter than the other stings (about -22 LUFS). It's a cue, not an event. |
| Think loop | About **-20 LUFS** integrated. It sits under the host's voice. |
| Phone sounds | About -14 LUFS. Phone speakers are small and the room is loud. |
| Start | **No leading silence**: the sound starts within 5 ms of the file start. Buzz-in, Right/Wrong and phone sounds must feel instant. |
| End | A natural tail or a short fade, with no more than 100 ms of trailing silence. |

### Length per cue

| Cue | Target | Max | Notes |
| --- | --- | --- | --- |
| `whoosh` | 0.4–0.7 s | 1 s | Can play six times in a row during a reveal, so keep it light. |
| `dailyDouble` | 1.5–2.5 s | 3 s | |
| `buzzersOpen` | 0.1–0.3 s | 0.4 s | Plays 0.5 s after Wrong when the buzzers reopen. |
| `buzz` | 0.25–0.5 s | 0.6 s | The most frequent sound of the night: keep it pleasant. |
| `right` | 0.3–0.7 s | 1 s | |
| `wrong` | 0.3–0.6 s | 0.8 s | Should finish before the 0.5 s buzzers-open cue. |
| `timesUp` | 0.6–1.2 s | 1.5 s | |
| `think` | Loop of 8–30 s, or one 60 s track | 60 s | Must loop seamlessly: cut it to exact bars, with no fade at either end and zero-crossings at the loop point. If it's a 60 s track and you change the Final clock setting, it loops or cuts off. |
| `fanfare` | 1.5–3 s | 4 s | |
| `won` (phone) | 0.3–0.5 s | 0.6 s | |
| `early` (phone) | 0.3–0.4 s | 0.5 s | Should sound clearly "bad", unlike `won`. |
| `miss` (phone) | 0.15–0.3 s | 0.4 s | Soft. It's a consolation, not a penalty. |

### Size, names and rights

- **File size:** each sting under about 150 KB, phone sounds under about 30 KB (phones load them
  over the party Wi-Fi), the think loop under about 1.5 MB.
- **Names:** use the cue code as the file name, e.g. `buzz.m4a`, `fanfare.m4a`, `think.m4a`,
  `phone-won.m4a`, `phone-early.m4a`, `phone-miss.m4a`, in `mad_xix/web/static/audio/`. Any cue
  without a file keeps its built-in sound.
- **Rights:** use your own recordings, CC0 or properly licensed sounds. Nothing from the TV show
  (theme, think music, sound effects): that's an anti-goal of the project spec. Record each file's
  source and license in `mad_xix/web/SOUNDS.md`.
