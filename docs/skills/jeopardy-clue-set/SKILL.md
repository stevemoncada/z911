---
name: "jeopardy-clue-set"
description: "Write a full Jeopardy-style game (12 categories, Final, tiebreaker) into the MAD XIX Clue Editor from an audience, interests or category list. Use when asked for a new game, board or clue set."
---

# Jeopardy clue set builder

Builds a complete, playable game in the MAD XIX Clue Editor (the `MAD_XIX_Clue_Editor` connector).
One game = 2 rounds x 6 categories x 5 clues + Final + tiebreaker = 62 clues.

The user says "question" and "answer" loosely. The `clue` is what gets read aloud; the `response` is what players say. Don't correct the terms.

## 1. Gather inputs

- **Taste profile, first.** Call `get_taste_profile` before anything else. Its `body` is the user's standing preferences for clues. Where it conflicts with the style advice in this skill, the profile wins; the hard rules (no answer words, lengths, accuracy) still win over the profile. An empty body (version null) means no profile yet: carry on without it. If `ratings_since_refresh` is 25 or more, mention in one line that a taste refresh is due (see "Refreshing the taste profile").
- **Audience.** Who is playing, roughly how old, what they know. This drives every clue.
- **Categories or interests.** The user may give 12 categories, a 13th for Final, or just a list of interests. From interests, design the 12 categories yourself (section 2).
- **Game name.** Default: event plus audience ("MAD XIX Kids", "Florida Christmas 2026"). 1-100 characters, unique (check `list_games`), and never all digits, because a number is read as a game id.
- **Reference game.** `get_game` one existing game to match its intro and note style, and to avoid reusing its answers for the same players.

If the audience is missing, ask. Otherwise don't ask about anything with an obvious default. Start building.

## 2. Board structure

- Round `single` = $200-$1,000. Round `double` = $400-$2,000. Values come from the row.
- If the user listed categories, keep their order and their names. Use plain titles; the user writes his own puns.
- If working from interests: spread each interest over at most two categories, and give the two different angles (songs in round 1, bands in round 2). Put the broader version in round 1.
- No response appears twice on the board.
- Everyone playing should have at least two categories in their wheelhouse.

## 3. Writing clues

### Hard rule: no answer words in the clue

No word of the response may appear in the clue, the category title or the intro.
- Check every meaningful word of the response and of each accepted alternate in the note.
- Count plurals and related forms (mountain / Mount, golden / gold).
- Count words inside compounds (fish / Goldfish, polar / polar bear).
- Count birth names that give away a stage name (Dino / Dean, Anthony / Tony).
- When a clue breaks the rule, rewrite the clue. Don't weaken the response to dodge it.
- Applies to the Final and tiebreaker too.

### Length and formatting

The editor accepts text of any length, so check lengths yourself. The TV shrinks long text, then clips it. Limits below are estimates; the title and clue ones matter most.

| Field | Aim for | Notes |
| --- | --- | --- |
| Category title | 20 characters or fewer, no word over 10 letters | Longer shrinks on the board; over about 30 clips on the host phone. Keep a longer title if the user chose it, and mention it |
| Clue | 80-150 characters | Up to 80 shows full size; never go past 250 |
| Response | 40 characters or fewer | Shown on the TV after the reveal |
| Team name | 15 characters or fewer | Hard limit 24 |
| Intro, note | Any sensible length | Host phone only |

- Plain text only. Markdown and HTML show literally, and line breaks become spaces.
- The TV shows everything in capitals, so a clue can't depend on upper or lower case.
- Accents and curly quotes are fine. Avoid emoji.
- No image, audio or link clues.

### Difficulty

- Row 1: nearly everyone in the room gets it. Row 5: stumps most of them, but feels fair once revealed.
- Pitch to this audience, not to a general one. What is hard for a 9-year-old is easy for a 70-year-old, and the reverse.
- For adults on teams of 2-3, aim for things people half-remember: familiar subject, less obvious detail. "Dead cat bounce" is the model clue.
- After drafting, reorder each category so the hardest clue really is at the bottom.

### Style

- One or two sentences, about 10 seconds aloud. No long lists, nothing that has to be seen.
- Point at the response with "this" or "these".
- Exactly one right answer. If two could fit, add a detail that rules one out.
- Vary the angle within a category: who, what, where, a number, a name.
- Don't quote song lyrics. Describe the song. If the user wants lyric clues, he writes them.
- For family games, skip partisan politics, illness and family sore spots.
- Never invent an inside joke or family fact. Use only what the user has said.

### Accuracy

- Settled facts can come from knowledge.
- Web-search anything that could have changed: marriages, records, current jobs, recent shows, anything from the last couple of years.
- Word such clues so they stay true ("got engaged in 2025", not "is engaged to").
- If a fact can't be confirmed, use a different one.

### Clues drawn from news, newsletters, videos or podcasts

- **The source is where a fact comes from, never the subject.** No clues about what a creator, host or author did, built, tried or said on their own show or channel. "Lewis lengthened his robot's heel to this" is a no-no.
- **Outside test:** could someone who follows the subject, but has never seen this source, know the answer? If not, drop the clue. If a whole category fails, replace the category.
- Creators can appear only when they are news themselves, covered by outlets other than their own.
- **Use evidence, not takes.** Good: votes, rulings, laws, election results, dates, numbers, study findings, on-the-record quotes from newsmakers. Not good: an author's insight, prediction, theory, ranking or characterization, even with "according to" in front.
- **Domestic politics is welcome** in games for adults, under the same evidence rule. Neutral wording, no loaded adjectives. Confirm each fact in a news report or official record, not just the opinion piece it came from. Across a politics category, don't make one party the only subject. (Family games still skip partisan politics unless the user asks for it.)
- Every clue stands alone. No "that startup" pointing back at another clue.
- Name the source in the host note, not in the clue.

### Intro and note

- **Intro** (read aloud when the title is revealed): one line that frames the category. Goes in the category's `intro` field, never in the first clue's note.
- **Note** (host only): `Accept: X, Y. Not: Z (why).` Add pronunciation for tricky names.

## 4. Daily Doubles, Final, tiebreaker

- **Daily Doubles:** 1 in single, 2 in double. Rows 3-5, different categories, on clues that reward knowledge. Set them with `set_daily_doubles`, once per round. Any left unset are placed at random.
- **Final:** takes some thought, and most teams can reason their way to it. The host judges by ear, so pick a clue with one unambiguous response. The TV standings show the response, so write only the canonical answer there. Put alternates in Final's host-only `note`, which never reaches the TV or phones.
- **Tiebreaker:** a quick buzz-in clue with one short answer, in the same category area as Final. It has a host-only note, and never changes scores.

## 5. Build it

1. `create_game` with the name. It starts with teams Left/Center/Right and the default theme. Use `copy_game` only when the user wants another game's content; it also copies theme and team names, but not scores.
2. `set_category` for all 12, with `intro` and notes. Always pass `game` explicitly, using the exact name or the id, so nothing lands in the active game.
3. `set_daily_doubles` once per round.
4. `set_final` and `set_tiebreaker`.
5. `validate_game`. Fix every problem and read every warning. It also flags response words that leak into the clue, title or intro. It can't judge facts, difficulty or fairness, so passing does not mean the board is good.
6. Audit. `get_game` the finished board and go through all 62 clues:
   - Answer words: if there is a shell, use a short script to compare the words of each response and its accepted alternates with the clue, title and intro. Match whole words, substrings of 4+ letters and shared 5-letter openings. Judge each hit; some are harmless.
   - Duplicate responses.
   - Lengths against the table in section 3.
   - A second possible answer.
   - Source-creator trivia, author takes, and clues that need another clue to make sense.
   - Difficulty order within each category.
   - The taste profile's Avoid examples: rewrite any clue that repeats one of their patterns.
7. Fix with `update_clue`, which changes only the fields you pass. Don't re-send a category with `set_category` to fix one clue, because notes can be lost. When a response changes, write a new note too. Then check the fixed clues again.
8. Don't change the active game, team names or theme unless asked.

## 6. Report back

Keep it short:
- Game name, that it validated, and that it isn't active yet. Offer to activate it.
- Categories by round, plus Final's subject.
- Don't list responses or Daily Double spots unless the user asks. He may want to play instead of host.
- Clues worth a quick look: recent facts, and anything about the players' own family or town. Name the category and value, not the answer.

Offer a printable doc of the full board in one line.

## Switching, editing and replaying

- **Switching:** `set_active_game` changes the TV, host and phones at once. It loads the target game's own saved scores and progress, or a fresh start. Nothing is lost, and switching back resumes the old game. Phones stay connected and pick up the new team names. Only do it when asked.
- **Editing the active game:** edits show immediately on every screen, no refresh. Edits to clues already played never show.
- **Daily Doubles** lock when the first clue of the round is picked.
- **Replaying a game:** `reset_game` clears scores and progress and keeps the clues. The host can do the same with Scores, then Reset game. If the game is active, it resets live on every screen.
- **Renaming:** `rename_game` keeps scores and progress.
- **Deleting:** `delete_game` is permanent and refuses the active game. Confirm with the user first, naming the game. `reset_game` also needs a clear request.
- **Importing:** `import_game` makes a new game from one object in the shape `get_game` returns. All or nothing; it never overwrites a game or becomes active. Useful for loading a finished board in one call.
- **Not possible through the connector:** adjust or undo scores, change timers. Say so, and point the user to the host screen.

## Refreshing the taste profile

When the user asks to "update my clue taste" or similar:

1. `get_taste_profile` for the current body and `refreshed_through`.
2. `get_clue_ratings(since="last_refresh")`, then call again with each `next_cursor` until it is null. The first page's `summary` gives counts and averages; read every item anyway. Items come newest first, so the first item of the first page is the newest rating.
3. Revise the profile. Keep what still holds, promote strong new examples into Loved and Avoid, and move unclear patterns to Open questions. His notes outrank slider numbers. Keep the shape: `# Steve's clue taste (vN, through <date>, from N ratings)`, then `## Principles`, `## Calibration`, `## Loved`, `## Avoid`, `## Open questions`. Stay under about 15 KB.
4. Show the user a short summary of what changed, then the full new text. Save only after he approves.
5. `save_taste_profile` with the whole `body` and `refreshed_through` = the newest rating's `updated_at`.

If there are no new ratings, say so and don't save. `get_taste_profile_history` lists past versions; to roll back, save an old body again.

## If the clue editor isn't connected

Write the same 62-clue board into a doc: one table per category (value, clue, response, note), plus Final and tiebreaker. Say the editor wasn't reachable.