# Custom sound files

Optional. Drop a file here named after its cue and it replaces that cue's built-in synthesized
sound; deploy, no code change. Any cue without a file keeps the built-in sound.

- Board: `whoosh`, `dailyDouble`, `buzzersOpen`, `buzz`, `right`, `wrong`, `timesUp`, `think`,
  `fanfare`
- Phones: `phone-won`, `phone-early`, `phone-miss`
- Extensions: `.m4a` (preferred), `.mp3`, `.wav`. If a cue has more than one, m4a wins over mp3
  over wav. Other files here are ignored.

**Audio files here are gitignored and deploy-only** (the repo is public; some may be copyrighted show audio). `make deploy-game` ships whatever is in this folder on the deploying machine, so a deploy from a fresh checkout has none and every cue falls back to the synth. Remove them and redeploy after game night.

Example: `buzz.m4a`, `think.m4a`, `phone-won.m4a`.

When each cue plays, and the format, loudness and length to deliver: `docs/sound-cues.md`.
Record each file's source and license in `mad_xix/web/SOUNDS.md`.
