# Art & graphics: every slot, with specs

Every image the landing page and MAD XIX use. Generate them in ChatGPT, save each one into **`art/`**
under the exact file name below, then deploy. No code changes.

## How it works

- **You drop the source file into `art/`** as `.png`, `.jpg`, `.jpeg` or `.webp`, with the name from
  the table (for example `art/hero.png`). Any size is fine as long as it has the **source aspect**
  listed. ChatGPT's 1536×1024 landscape and 1024×1024 square outputs work as they come.
- **The build does the rest** (`scripts/build_art.py`, run by `make css` and `make game-css`, so by
  every deploy). It center-crops to the exact served size, compresses, and writes the served files
  (gitignored build output, like the CSS). If a file is too wide or tall, the **edges** get cut,
  never the center.
- **Nothing breaks before the art exists.** Icons and link-preview images get a simple blue-and-gold
  placeholder. Optional art isn't requested at all until its file exists, so the pages keep their
  current CSS and text look with no 404s.
- **Removing a file from `art/`** brings the fallback back on the next build.

## Drop in + deploy

| You changed… | Run | Publishes |
| --- | --- | --- |
| `icon`, `hero`, `og`, `og-mad-xix` (site) | `make deploy-site` | `site/public` → S3 + CloudFront invalidation |
| `mad-xix-icon`, `mad-xix-logo`, `board-start`, splashes, `team-*`, `tut-*` (game) | `make deploy-game` | game code + art to the EC2 box, then chains `deploy-site` |
| Both | `make deploy-game` | everything (it runs `deploy-site` at the end) |

Local preview: `make css` (site) / `make game-css` (game), then reload. The `make dev` server serves
the new game art straight away. Open `site/public/index.html` with any static server to preview the
landing page.

Link previews are cached by iMessage, Slack and others. After changing an OG image, check it with a
preview debugger, or paste the URL with `?v=2` to get a fresh card.

## Look (applies to every prompt)

Classic quiz-show TV: deep royal blue (#01018a to #060ce9), warm gold (#ffcc00), crisp white, black
drop shadows, a bit of studio glow. **Original art only:** no Jeopardy! logos, show wordmarks, set
replicas, host likenesses or the show's fonts. Add to every prompt: *"Original design, no logos, no
trademarks, no real TV-show branding."* Ask for **no text** unless the slot says otherwise (the page
draws the words, and ChatGPT misspells them).

## The slots

**Required: 4. Optional: 14.**

### Site (`make deploy-site`)

#### 1. Site icon: Required
- **What/where:** browser-tab favicon, iPhone home-screen icon and Android icon for z911empire.com.
  The game pages use it too unless you make `mad-xix-icon`.
- **Drop:** `art/icon.png`
- **Source:** square 1:1, at least 1024×1024. PNG; transparency is OK (it's flattened onto deep
  blue for the iPhone icon).
- **Served as:** `/favicon.ico` (16/32/48), `/icon-192.png`, `/icon-512.png`, `/apple-touch-icon.png`
  (180×180, opaque). Each one is under about 60 KB.
- **Safe zone:** it gets as small as 16 px, so use one bold shape. Keep it inside the center 80%
  (iOS rounds the corners). No thin lines, no small text; one or two letters at most.
- **Prompt:** *"A bold app icon: a gold 'Z' monogram with a black drop shadow on a deep royal-blue
  rounded square with a soft studio glow. Flat, high contrast, readable at 16 px. Original design,
  no logos, no trademarks."*

#### 2. Landing hero: Required
- **What/where:** the big image under "Z911 EMPIRE" on z911empire.com. It replaces the dashed "Art
  coming soon" box.
- **Drop:** `art/hero.png`
- **Source:** 16:9 (or 3:2, which crops a little top and bottom), at least 2048×1152. No transparency.
- **Served as:** `/img/hero.jpg`, 2048×1152 (that's @2x for the 1024 px-wide column). JPG, about
  250 to 500 KB.
- **Safe zone:** desktop shows the full 16:9. **Phones crop to 4:3**: only the **center 75% of the
  width** survives, so keep the subject and anything important there. Don't put the "Z911 Empire"
  name in the art: the page already shows it as the heading.
- **Prompt:** *"Wide 16:9 cinematic scene: a glowing game-show stage in deep royal blue and gold,
  spotlights, a grid of glowing blue screens, confetti in the air, an empty podium in the center.
  Rich, celebratory, no text. Original design, no logos, no trademarks."*

#### 3. Link preview: z911empire.com: Required
- **What/where:** the card that shows when someone pastes `https://z911empire.com` into iMessage,
  Slack, WhatsApp and so on (Open Graph `og:image`).
- **Drop:** `art/og.png`
- **Source:** 1.91:1. ChatGPT's 1536×1024 works but loses some top and bottom, so keep the subject
  in the middle band. No transparency.
- **Served as:** `https://z911empire.com/img/og.jpg`, 1200×630. JPG, under 300 KB (WhatsApp skips
  bigger ones).
- **Safe zone:** some apps crop to a square or 2:1, so keep anything important in the **center
  630×630**. Text here is OK (it's a card, not the page). Keep it large and to a few words.
- **Prompt:** *"Wide banner, 1.91:1: the words 'Z911 EMPIRE' in big bold gold letters with a black
  drop shadow, centered on a deep royal-blue background with a soft spotlight glow. Original design,
  no logos, no trademarks."* Check the spelling before you use it.

#### 4. Link preview: /mad-xix: Required
- **What/where:** the card for `https://z911empire.com/mad-xix`, the link you'll text guests. It
  lives on the site bucket, so the card still works after the game box is torn down.
- **Drop:** `art/og-mad-xix.png`
- **Source / served / safe zone:** same as slot 3. Served at
  `https://z911empire.com/img/og-mad-xix.jpg`.
- **Prompt:** *"Wide banner, 1.91:1: 'MAD XIX' in huge gold block letters with a black shadow over a
  glowing grid of royal-blue quiz-board screens, a party atmosphere with confetti. Original design,
  no logos, no trademarks, no real TV-show branding."*

### Game (`make deploy-game`)

#### 5. Game icon: Optional (falls back to `art/icon`, then to a "XIX" placeholder)
- **What/where:** favicon and home-screen icon for `/mad-xix`, board, host and play. Guests may add
  the buzzer page to their home screen.
- **Drop:** `art/mad-xix-icon.png`
- **Source / served / safe zone:** same as slot 1. Served from `/mad-xix/static/art/`.
- **Prompt:** *"A bold app icon: gold Roman numerals 'XIX' with a black drop shadow on a deep
  royal-blue rounded square, studio glow, flat and high contrast, readable at 16 px. Original
  design, no logos."*

#### 6. MAD XIX logo: Optional (falls back to the text title)
- **What/where:** replaces the "This is MAD XIX Jeopardy!" text title on the `/mad-xix` chooser, and
  the "MAD XIX" title on the board's Tap-to-start screen. The text stays for screen readers.
- **Drop:** `art/mad-xix-logo.png`
- **Source:** 2:1 landscape, **transparent background**, at least 1600×800. PNG (ChatGPT: ask for a
  "transparent background").
- **Served as:** `/mad-xix/static/art/logo.png`, scaled to fit inside 1600×800 with nothing cropped.
  PNG, about 300 KB or less.
- **Safe zone:** fill the frame; there's no crop. It sits on deep blue, so give gold or white
  lettering a dark outline or shadow.
- **Prompt:** *"Logo lettering 'MAD XIX' in chunky gold 3D block letters with a black outline and a
  subtle glow, on a transparent background, 2:1 landscape. Original design, not the Jeopardy!
  logo, no trademarks."* Check the spelling.

#### 7. Board Tap-to-start backdrop: Optional (falls back to the blue gradient)
- **What/where:** full-screen background behind "MAD XIX / TAP TO START" on the TV (iPad → 16:9 TV)
  before the game. A 35% dark scrim is laid on top so the white and gold text stays readable.
- **Drop:** `art/board-start.png`
- **Source:** 16:9, at least 1920×1080. No transparency.
- **Served as:** `/mad-xix/static/art/board-start.jpg`, 1920×1080. JPG, about 300 to 500 KB.
- **Safe zone:** **TV overscan**: keep anything important out of the outer 5% on every side. The
  title and button cover the middle third, so keep that area calm (soft light, nothing busy). No
  text.
- **Prompt:** *"16:9 background: an empty game-show stage before the show, deep royal-blue haze, gold
  spotlight beams from the top, a soft glow in the center, rich but calm in the middle, no text, no
  people. Original design, no logos, no trademarks."*

#### 8. Daily Double splash: Optional (falls back to the spinning blue rays)
- **What/where:** background behind the big gold "DAILY DOUBLE" words (and the "team · wager" line
  under them) on the board when a Daily Double is found.
- **Drop:** `art/daily-double.png`
- **Source:** about **2.3:1** wide (the board area above the podiums). ChatGPT's 1536×1024 works:
  top and bottom get cropped. No transparency.
- **Served as:** `/mad-xix/static/art/splash-dd.jpg`, 2300×1000. JPG, about 300 to 500 KB.
- **Safe zone:** the page draws the words over the middle, so **no text in the art**, and keep the
  center 60% fairly dark and even (the gold words need contrast). Put the drama at the edges.
  Overscan: nothing important in the outer 5%.
- **Prompt:** *"Ultra-wide 2.3:1 burst background: deep royal-blue and electric-blue light rays
  radiating from the center, gold sparkles and confetti toward the edges, darker in the middle, no
  text. Original design, no logos, no trademarks."*

#### 9. Double Jeopardy round splash: Optional (falls back to the spinning blue rays)
- **What/where:** background behind "DOUBLE JEOPARDY!" for 3 seconds when round two starts.
- **Drop:** `art/double-jeopardy.png`
- **Source / served / safe zone:** same as slot 8. Served as `splash-double.jpg`.
- **Prompt:** *"Ultra-wide 2.3:1 background: two overlapping grids of glowing royal-blue screens,
  doubled gold light streaks, high energy toward the edges, darker calm center, no text. Original
  design, no logos, no trademarks."*

#### 10. Final Jeopardy round splash: Optional (falls back to the spinning blue rays)
- **What/where:** background behind "FINAL JEOPARDY!" for 3 seconds when Final starts.
- **Drop:** `art/final-jeopardy.png`
- **Source / served / safe zone:** same as slot 8. Served as `splash-final.jpg`.
- **Prompt:** *"Ultra-wide 2.3:1 background: a dramatic, moody deep-blue stage with a single gold
  spotlight cone, light fog, tension, darker center, no text. Original design, no logos, no
  trademarks."*

#### 11 to 13. Team icons: Left, Center, Right: Optional (fall back to no icon)
- **What/where:** a small badge beside each team's name on the board podiums (TV), and on the
  "Pick your team" buttons on players' phones. Icons belong to the side of the room, so they stay
  the same when team names change.
- **Drop:** `art/team-left.png`, `art/team-center.png`, `art/team-right.png`
- **Source:** square 1:1, **transparent background**, at least 512×512. PNG.
- **Served as:** `/mad-xix/static/art/team-<side>.png`, fit inside 256×256. PNG, about 60 KB or less
  each.
- **Safe zone:** shown at about 28 px on the TV and 48 px on phones. Use one bold silhouette that
  fills the square: no text, no fine detail. Give each side its own color so they're easy to tell
  apart.
- **Prompt:** *"Simple bold mascot badge icon: a [couch / chef's hat / door] silhouette in gold with
  a thick black outline, flat, on a transparent background, readable at 28 px. Original design, no
  logos."*

### Tutorial slides (`make deploy-game`)

The pregame tutorial (Z91-1068) is a four-slide autoplay deck on the TV, turned on from the host
phone before the first pick. The page draws every word (headline, subline, progress dots) and the
join QR card, so **all five slots are optional backgrounds with no text**; without them a slide shows
the spinning blue sunburst.

| # | Slot | Drop | Slide |
| --- | --- | --- | --- |
| 14 | Tutorial stage | `art/tut-stage.png` | background for any slide without its own art |
| 15 | No "What is…" | `art/tut-no-question.png` | 1. No "What is…" needed |
| 16 | Daily Doubles | `art/tut-daily-double.png` | 2. Daily Doubles are hiding |
| 17 | Wait for the lights | `art/tut-wait.png` | 3. Your phone is your buzzer |
| 18 | Anyone can buzz | `art/tut-anyone.png` | 4. Anyone can buzz |

- **Source:** landscape, any size. ChatGPT's 1536×1024 (3:2) works: it's cropped to **16:9**, so
  the **top and bottom get trimmed**. Keep the subject centred vertically. No transparency.
- **Served as:** `/mad-xix/static/art/tut-<id>.jpg`, 1920×1080. JPG, about 300 to 500 KB.
- **Safe zone:** the text panel covers the **left ~45%** (dark scrim, so it can be busy-ish, but keep
  it calm), and the join QR card covers the **bottom-right corner** (about 17% of the width, a third
  of the height). Put the subject centre to centre-right. Overscan: nothing important in the outer
  5%.

**Style preamble** (prepend to every tutorial prompt): *"1970s Saturday-morning cartoon style,
limited animation look: thick black ink outlines, flat cel-shaded colors, subtle halftone dot
texture, retro 70s TV game-show set with marquee light bulbs and a radiating sunburst backdrop.
Palette: deep royal blue (#060ce9), warm gold (#ffcc00), white, with orange and teal accents.
Landscape 3:2. No text, no letters, no numbers. Original design, no logos, no trademarks, no real
TV-show branding, no real people."*

**Mascot "The Host"** (original character): generate a turnaround sheet first, then attach it to
every slide prompt with *"use this exact character"*: *"Character turnaround sheet (front, three
quarter, side, back) of an original cartoon game-show host: lanky, big toothy grin, thick mustache,
feathered brown hair, powder-blue leisure suit with wide lapels, oversized gold bow tie, holding a
skinny vintage stick microphone. Plain white background."* (plus the preamble).

**Prompts** (preamble first):

- **`tut-stage`:** *"An empty retro game-show set before the show: a stage floor, wood-panel
  contestant podiums at the far right edge, marquee light bulbs framing a big radiating sunburst
  backdrop, spotlights. No characters. Large clear calm area in the centre and on the left."*
- **`tut-no-question`:** *"The Host (use this exact character), standing centre-right, winks at the
  viewer while tossing a giant gold question-mark shape over his shoulder into a wastebasket, a
  motion arc behind it. Sunburst backdrop, marquee bulbs."* (A question-mark shape isn't a letter,
  but check that no text sneaks in.)
- **`tut-daily-double`:** *"A giant game board of blank royal-blue panels, centre-right, with one
  panel bursting open in a shower of gold confetti and light rays; the Host (use this exact
  character) beside it, delighted, hands on cheeks. No writing on the panels."*
- **`tut-wait`:** *"A contestant at a wood-panel podium, centre-right, frozen mid-tap over a phone
  with a big glowing round button, sweating nervously; the Host (use this exact character) dressed
  as a traffic cop with a whistle, pointing at two tall white light columns on either side of the
  stage. Tense, funny."*
- **`tut-anyone`:** *"Three teammates on a couch, centre-right, lunging at their phones at the same
  moment, cartoon impact stars and speed lines, one finger clearly touching first with a burst of
  light; the Host (use this exact character) cheering in the background."*

## Not image slots (on purpose)

- **Sounds** are synthesized in code (`mad_xix/web/SOUNDS.md`).
- **The host console** stays plain on purpose (it's a phone control panel).
- **Category and clue screens** stay as text on blue (clue text needs clean contrast).
