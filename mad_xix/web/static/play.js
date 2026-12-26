// MAD XIX player phone (/mad-xix/play): name + team pick, waiting screen, buzzer, Final
// wager/response. Renders entirely from the server's state (see hub.py); the only local state is
// the name and team choice, the device id (client.js), short-lived buzz feedback, and the Final
// boxes' typing state.
//
// Buzz feedback: every `buzz_result` gets a brief full-screen flash (#flash), a synthesized sound
// (phone-sounds.js, unlocked inside the buzz tap) and a vibration. While this team is answering,
// the buzzer shows the answer clock's seconds ("You're on the clock" / "<Name> is on the clock").
// An early buzz disables the buzzer and drains a bar until its lockout (`locked_until`) ends.
//
// Final: each team has ONE shared wager box and ONE shared response box. This phone sends what's
// typed (debounced ~250 ms, and on blur); the server keeps the last write and every teammate's
// phone shows it. While this phone is typing (input in the last 1.5 s, or focused with unsent
// text) it keeps its own text and shows "Teammate edited" with the team's value; once it stops it
// adopts the team value. Whatever is saved when the Final clock ends is the answer: the phone
// flushes unsent text at ~1 s left and locks the box at 0.
(function () {
  "use strict";

  const TEAM_KEY = "madxix.team";
  const NAME_KEY = "madxix.name";
  // Same rule as the server (content.normalize_player_name): trim, collapse runs of spaces, then
  // 1-20 ASCII letters/digits with single spaces between words.
  const NAME_RE = /^[A-Za-z0-9]+( [A-Za-z0-9]+)*$/;
  const NAME_MAX = 20;
  const TEAM_IDS = ["left", "center", "right"];
  const DEFAULT_NAMES = { left: "Left", center: "Center", right: "Right" };
  const $ = (id) => document.getElementById(id);

  let last = null; // newest state for *this* team
  let names = { ...DEFAULT_NAMES };
  let penaltyUntil = 0; // performance.now() ms: device locked after an early buzz
  let penaltyMs = 0; // length of that lockout (for the draining bar)
  let wonKey = null; // clue/rebound key this phone itself won the buzz for
  let flashTimer = null;
  let noteUntil = 0; // performance.now() ms: transient note in the subline
  let note = "";
  let vibedFor = null; // clue/rebound key we already celebrated a win for
  let prevPhase = null;
  let buzzSeq = 0;
  let msgTimer = null;

  const SEND_DEBOUNCE_MS = 250;
  const TYPING_MS = 1500; // a phone typed within this long is "typing": keep its local text
  const FLUSH_AT_S = 1.0; // send unsent Final text when this much of the clock is left
  // No team switching (Final's shared boxes; the live tiebreaker, so nobody hops onto a tied team).
  // The server also sends `teams_locked` (true from the game's first pick until a reset; Z91-1037).
  const LOCKED_PHASES = [
    "final_wagers",
    "final_locked",
    "final_answering",
    "tiebreak_category",
    "tiebreak_reading",
    "tiebreak_open",
    "tiebreak_answering",
  ];

  // One shared Final box (wager or response): what this phone last sent, when it was last typed
  // in, and the debounce timer.
  function makeBox(kind) {
    // sent: last value this phone got onto the socket. pending/pendingAt: that value until the
    // server echoes it back (so a stale frame can't overwrite it). offline: the last send failed.
    return { kind, sent: null, pending: null, pendingAt: 0, typedAt: -Infinity, timer: null, endFlushed: false, offline: false };
  }
  const boxes = { wager: makeBox("wager"), response: makeBox("response") };

  function team() {
    const t = localStorage.getItem(TEAM_KEY);
    return TEAM_IDS.includes(t) ? t : null;
  }

  const cleanName = (raw) => String(raw || "").trim().replace(/ {2,}/g, " ");
  const validName = (n) => n.length > 0 && n.length <= NAME_MAX && NAME_RE.test(n);

  function playerName() {
    const n = cleanName(localStorage.getItem(NAME_KEY));
    return validName(n) ? n : null;
  }

  // Both a valid saved name and a team: returning phones go straight back in.
  const ready = () => !!(team() && playerName());

  const money = (n) => (n < 0 ? "−$" : "$") + Math.abs(n).toLocaleString("en-US");
  const nameOf = (id) => names[id] || DEFAULT_NAMES[id] || id;
  const show = (el, on, display = "flex") => {
    el.classList.toggle("hidden", !on);
    el.classList.toggle(display, on);
  };

  function setMessage(text, ms = 4000) {
    $("message").textContent = text || "";
    clearTimeout(msgTimer);
    if (text) msgTimer = setTimeout(() => ($("message").textContent = ""), ms);
  }

  function setNote(text, ms) {
    note = text;
    noteUntil = performance.now() + ms;
    render();
  }

  function vibrate(pattern) {
    if (navigator.vibrate) {
      try {
        navigator.vibrate(pattern);
      } catch (_) {
        /* iOS / unsupported: ignore */
      }
    }
  }

  // ---- names -------------------------------------------------------------------------------

  function setNames(list) {
    for (const t of list || []) if (t && t.id) names[t.id] = t.name || DEFAULT_NAMES[t.id];
    document.querySelectorAll("[data-team]").forEach((b) => (b.textContent = nameOf(b.dataset.team)));
  }

  fetch("/mad-xix/teams", { cache: "no-cache" })
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => j && setNames(j.teams))
    .catch(() => {});

  // ---- rendering ---------------------------------------------------------------------------

  function buzzer(mode, label, big = false) {
    const b = $("buzz");
    b.dataset.mode = mode;
    b.disabled = mode === "hidden" || mode === "penalty";
    b.toggleAttribute("data-big", big);
    $("buzz-label").textContent = label;
    show($("buzz-wrap"), mode !== "hidden");
  }

  // Seconds left on the courtesy hold (Z91-1065), counted down from receipt; 0 = none/expired
  // (a cached view can keep `hold` with remaining 0).
  function holdLeft(s) {
    const h = s && s.hold;
    if (!h) return 0;
    const elapsed = s.receivedAt ? (performance.now() - s.receivedAt) / 1000 : 0;
    return Math.max(0, h.remaining - elapsed);
  }

  // The bar under the buzzer: null hides it; otherwise {frac: 0..1 left, kind}.
  function buzzBar(bar) {
    const el = $("buzz-bar");
    el.hidden = !bar;
    if (!bar) return;
    el.dataset.kind = bar.kind;
    $("buzz-bar-fill").style.width = `${Math.max(0, Math.min(1, bar.frac)) * 100}%`;
  }

  // Brief full-screen flash: kind won | early | miss. Purely visual (pointer-events: none).
  function flash(kind, text, flashTeam = null) {
    const el = $("flash");
    el.dataset.kind = kind;
    if (flashTeam) el.dataset.flashTeam = flashTeam;
    else delete el.dataset.flashTeam;
    $("flash-text").textContent = text;
    el.hidden = false;
    el.classList.remove("go");
    void el.offsetWidth; // restart the animation
    el.classList.add("go");
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => {
      el.hidden = true;
      el.classList.remove("go");
    }, 600);
  }

  // The answering view for this team's phones: big seconds in the buzzer + draining bar.
  // Returns the headline. `by` is the clue (current or tiebreak) with buzzed_player.
  function onTheClock(s, by, key) {
    const left = MadXix.timeLeft(s);
    const total = (s.timer && s.timer.duration) || 0;
    const mine = wonKey === key || (by.buzzed_player && by.buzzed_player === playerName());
    if (s.times_up || !s.timer || left <= 0) {
      buzzer("won", "TIME'S UP");
      buzzBar(null);
      return "Time's up!";
    }
    const hurry = left < 3;
    buzzer("won", String(Math.ceil(left)), true);
    $("buzz").toggleAttribute("data-hurry", hurry);
    buzzBar({ frac: total ? left / total : 0, kind: hurry ? "hurry" : "clock" });
    if (mine) return "You're on the clock!";
    return by.buzzed_player ? `${by.buzzed_player} is on the clock` : "Your team is on the clock";
  }

  function countdown(seconds) {
    const el = $("countdown");
    if (seconds == null) {
      el.classList.add("hidden");
      return;
    }
    el.classList.remove("hidden");
    el.textContent = seconds.toFixed(seconds < 10 ? 1 : 0);
    el.classList.toggle("text-red-300", seconds < 3);
    el.classList.toggle("text-white", seconds >= 3);
  }

  function renderStandings(s) {
    const ol = $("standings");
    ol.replaceChildren();
    const fin = s.final;
    const sorted = [...s.teams].sort((a, b) => b.score - a.score);
    for (const t of sorted) {
      const li = document.createElement("li");
      li.className =
        "flex items-center justify-between rounded-xl px-3 py-2 " +
        (t.id === s.my_team ? "bg-jeopardy-gold/20 ring-2 ring-jeopardy-gold" : "bg-black/20");
      const left = document.createElement("div");
      const nm = document.createElement("p");
      nm.className = "font-display uppercase";
      nm.textContent = t.name;
      left.append(nm);
      const ft = fin && fin.teams && fin.teams[t.id];
      if (ft && (ft.shown || ft.correct != null || t.id === s.my_team)) {
        const d = document.createElement("p");
        d.className = "text-xs text-white/70";
        const bits = [];
        if (ft.response != null) bits.push(`“${ft.response || "(blank)"}”`);
        if (ft.wager != null) bits.push(`wager ${money(ft.wager)}`);
        if (ft.correct === true) bits.push("✓");
        if (ft.correct === false) bits.push("✗");
        d.textContent = bits.join(" · ");
        left.append(d);
      }
      const sc = document.createElement("p");
      sc.className = "font-display text-xl text-jeopardy-gold";
      sc.textContent = money(t.score);
      li.append(left, sc);
      ol.append(li);
    }
  }

  function render() {
    const t = ready() ? team() : null;
    show($("pick"), !t);
    show($("play"), !!t);
    if (!t) return;

    const s = last && last.my_team === t ? last : null;
    const me = s && s.teams.find((x) => x.id === t);
    $("me-name").textContent = playerName();
    $("team-name").textContent = nameOf(t);
    $("team-score").textContent = me ? money(me.score) : "";

    let headline = "";
    let subline = "";
    let timer = null;
    let wager = false;
    let response = false;
    let standings = false;
    const now = performance.now();
    const penalty = now < penaltyUntil;
    $("buzz").removeAttribute("data-hurry");
    buzzBar(penalty ? { frac: (penaltyUntil - now) / penaltyMs, kind: "penalty" } : null);

    if (!s) {
      headline = "Joining…";
      buzzer("idle", "WAIT");
    } else {
      const cur = s.current;
      const fin = s.final;
      const myFin = fin && fin.teams ? fin.teams[t] : null;
      const left = MadXix.timeLeft(s);
      const ctrl = s.control ? nameOf(s.control) : null;
      if (s.phase !== prevPhase) {
        if (s.phase === "final_wagers") enterBox(boxes.wager, myFin && myFin.wager_submitted ? String(myFin.wager) : "");
        if (s.phase === "final_answering") enterBox(boxes.response, (myFin && myFin.response) || "");
        prevPhase = s.phase;
      }
      const clueTag = cur ? `${cur.category} · ${money(cur.daily_double && cur.wager != null ? cur.wager : cur.value)}` : "";

      switch (s.phase) {
        case "board":
          headline = s.round === "double" ? "Double Jeopardy!" : "Get ready";
          subline = ctrl ? (s.control === t ? "Your team picks the next clue" : `${ctrl} picks the next clue`) : "Waiting for the host";
          buzzer("idle", "WAIT");
          break;

        case "dd_wager":
        case "reading":
        case "answering":
          if (cur && cur.daily_double) {
            headline = "Daily Double!";
            subline = s.control === t ? "Your team is playing it — no buzzing needed" : `${ctrl || "The team in control"} is playing it`;
            if (s.phase !== "dd_wager") subline = `${clueTag} — ${subline}`;
            if (s.phase === "answering") timer = left;
            if (s.times_up) subline = "Time's up!";
            buzzer("hidden", "");
            break;
          }
          if (s.phase === "reading") {
            headline = clueTag;
            subline = "Buzzers locked — wait for the host";
            buzzer(penalty ? "penalty" : "locked", penalty ? "TOO EARLY" : "LOCKED");
            break;
          }
          // answering (regular clue)
          headline = clueTag;
          if (cur.buzzed_team === t) {
            headline = onTheClock(s, cur, winKey(cur));
            subline = clueTag;
          } else {
            subline = cur.buzzed_player
              ? `${cur.buzzed_player} (${nameOf(cur.buzzed_team)}) buzzed in`
              : `${nameOf(cur.buzzed_team)} buzzed in`;
            buzzer("out", nameOf(cur.buzzed_team).toUpperCase());
          }
          break;

        case "open":
          headline = clueTag;
          timer = left;
          if (cur.locked_teams.includes(t)) {
            subline = "Your team already answered this one";
            buzzer("out", "LOCKED OUT");
          } else if (s.hold && s.hold.team === t && holdLeft(s) > 0) {
            subline = "Buzzers open!";
            buzzer("penalty", "Courtesy Hold");
            buzzBar({ frac: holdLeft(s) / (s.hold.duration || 1), kind: "penalty" });
          } else {
            subline = cur.locked_teams.length ? "Buzzers re-opened!" : "Buzzers open!";
            buzzer(penalty ? "penalty" : "open", penalty ? "WAIT" : "BUZZ!");
          }
          break;

        case "revealed": {
          headline =
            cur.outcome === "correct"
              ? "Correct!"
              : cur.outcome === "wrong"
                ? "Wrong"
                : cur.outcome === "thrown_out"
                  ? "Clue voided"
                  : "Nobody got it";
          if (cur.outcome === "correct" && s.control) headline = `${nameOf(s.control)} got it!`;
          subline = cur.response ? `Correct response: ${cur.response}` : "";
          buzzer("idle", "WAIT");
          break;
        }

        case "final_wagers":
        case "final_locked":
        case "final_answering":
          headline = "Final Jeopardy";
          buzzer("hidden", "");
          if (!fin) break;
          if (s.phase === "final_wagers") {
            subline = `Category: ${fin.category}`;
            wager = true;
            const max = Math.max(0, me.score);
            $("wager-max").textContent = money(max);
            syncBox(boxes.wager, myFin && myFin.wager_submitted ? String(myFin.wager) : "", max);
          } else if (s.phase === "final_locked") {
            subline = `Category: ${fin.category}`;
            if (myFin && myFin.wager != null) subline += ` · Your wager: ${money(myFin.wager)}`;
            subline += " — wagers locked, clue coming up…";
          } else {
            subline = `Category: ${fin.category}`;
            if (myFin && myFin.wager != null) subline += ` · Wager ${money(myFin.wager)}`;
            response = true;
            timer = left;
            $("final-clue").textContent = fin.clue || "";
            // Whatever is saved at 0 is the answer: send unsent text just before, then lock.
            if (left <= FLUSH_AT_S && !boxes.response.endFlushed) {
              boxes.response.endFlushed = true;
              flush(boxes.response);
            }
            const over = !!s.timer && left <= 0;
            $("response").disabled = over;
            $("response-done").disabled = over;
            syncBox(boxes.response, (myFin && myFin.response) || "");
            if (over) $("response-saved").textContent = "Time's up — your team's saved response is locked in.";
          }
          break;

        case "final_reveal":
          headline = "Final Jeopardy";
          if (fin && fin.current_team) {
            const cf = fin.teams[fin.current_team] || {};
            const ruled = cf.correct === true ? " — ✓ right! Wager next…" : cf.correct === false ? " — ✗ wrong. Wager next…" : "…";
            subline = `Revealing ${nameOf(fin.current_team)}${ruled}`;
          } else subline = "All revealed";
          buzzer("hidden", "");
          standings = true;
          break;

        case "final_standings": {
          const sorted = [...s.teams].sort((a, b) => b.score - a.score);
          const tied = sorted.filter((x) => x.score === sorted[0].score).map((x) => x.id);
          const tbWin = s.tiebreak && s.tiebreak.outcome === "won" ? s.tiebreak.winner : null;
          if (tbWin) headline = tbWin === t ? "You won!" : "Final standings";
          else if (tied.length > 1) headline = tied.includes(t) ? "Tied for first!" : "Final standings";
          else headline = tied[0] === t ? "You won!" : "Final standings";
          subline = fin && fin.response ? `Correct response: ${fin.response}` : "";
          if (tbWin) subline = `${nameOf(tbWin)} won the tiebreaker`;
          buzzer("hidden", "");
          standings = true;
          break;
        }

        case "tiebreak_category":
        case "tiebreak_reading":
        case "tiebreak_open":
        case "tiebreak_answering":
        case "tiebreak_done": {
          const tb = s.tiebreak;
          if (!tb) break;
          const only = `Tiebreaker: ${tb.tied.map(nameOf).join(" & ")} only`;
          const mine = tb.tied.includes(t);
          headline = s.phase === "tiebreak_category" ? "Tiebreaker!" : tb.category;
          if (s.phase === "tiebreak_done") {
            if (tb.outcome === "won") headline = tb.winner === t ? "You won the tiebreaker!" : `${nameOf(tb.winner)} wins!`;
            else headline = "Still tied";
            subline = tb.response ? `Correct response: ${tb.response}` : "";
            buzzer("hidden", "");
            standings = true;
            break;
          }
          if (!mine) {
            subline = only;
            buzzer("out", "WATCH");
            if (s.phase === "tiebreak_answering" && tb.buzzed_team)
              subline = `${only} · ${tb.buzzed_player ? `${tb.buzzed_player} (${nameOf(tb.buzzed_team)})` : nameOf(tb.buzzed_team)} buzzed in`;
            break;
          }
          if (s.phase === "tiebreak_category") {
            subline = `Category: ${tb.category} — first correct response wins. Get ready!`;
            buzzer("locked", "LOCKED");
          } else if (s.phase === "tiebreak_reading") {
            subline = "Buzzers locked — wait for the host";
            buzzer(penalty ? "penalty" : "locked", penalty ? "TOO EARLY" : "LOCKED");
          } else if (s.phase === "tiebreak_open") {
            timer = left;
            if (tb.locked_teams.includes(t)) {
              subline = "Your team already answered this one";
              buzzer("out", "LOCKED OUT");
            } else {
              subline = tb.locked_teams.length ? "Buzzers re-opened!" : "Buzzers open — first correct response wins!";
              buzzer(penalty ? "penalty" : "open", penalty ? "WAIT" : "BUZZ!");
            }
          } else if (tb.buzzed_team === t) {
            headline = onTheClock(s, tb, tbKey(tb));
            subline = `Tiebreaker · ${tb.category}`;
            celebrateKey(tbKey(tb), tb.buzzed_player);
          } else {
            subline = tb.buzzed_player
              ? `${tb.buzzed_player} (${nameOf(tb.buzzed_team)}) buzzed in`
              : `${nameOf(tb.buzzed_team)} buzzed in`;
            buzzer("out", nameOf(tb.buzzed_team).toUpperCase());
          }
          break;
        }

        default:
          headline = "";
          buzzer("idle", "WAIT");
      }

      // Teammates' phones celebrate too (not only the one that buzzed).
      if (s.phase === "answering" && cur && !cur.daily_double && cur.buzzed_team === t)
        celebrateKey(winKey(cur), cur.buzzed_player);
      if (standings) renderStandings(s);
    }

    show($("switch"), !(s && (s.teams_locked || LOCKED_PHASES.includes(s.phase))), "inline");
    if (now < noteUntil && note) subline = note;
    $("headline").textContent = headline;
    $("subline").textContent = subline;
    countdown(timer);
    show($("wager-form"), wager);
    show($("response-form"), response);
    show($("standings"), standings);
  }

  function winKey(cur) {
    return `${cur.round}:${cur.cat}:${cur.row}:${cur.locked_teams.length}`;
  }

  const tbKey = (tb) => `tb:${tb.locked_teams.length}`;

  // Once per clue/rebound: this team has it. The buzzing phone already flashed from its
  // buzz_result; teammates' phones flash here (from state) with the player's name.
  function celebrateKey(key, player) {
    if (vibedFor === key) return;
    vibedFor = key;
    vibrate([120, 60, 240]);
    const mine = wonKey === key || (player && player === playerName());
    flash("won", mine ? "You're on the clock!" : player ? `${player} is on the clock!` : "Your team is on the clock!", team());
    const b = $("buzz");
    b.classList.remove("flash");
    void b.offsetWidth; // restart the animation
    b.classList.add("flash");
  }

  // ---- connection --------------------------------------------------------------------------

  const game = MadXix.connect(
    () =>
      ready()
        ? { type: "hello", role: "player", team: team(), device: MadXix.deviceId(), name: playerName() }
        : null,
    {
      onStatus(up) {
        const el = $("status");
        el.textContent = up ? "● connected" : "reconnecting…";
        el.className = `mb-2 self-end rounded-full bg-black/30 px-3 py-1 text-xs ${up ? "text-emerald-300" : "text-amber-300"}`;
      },
      onState(s) {
        if (s.teams) setNames(s.teams);
        if (s.my_team !== team()) return; // stale frame from before a team switch
        if (!last) {
          // First frame after joining: don't celebrate a buzz that was already under way.
          const tb = s.phase === "tiebreak_answering" ? s.tiebreak : null;
          if (tb && tb.buzzed_team === s.my_team) vibedFor = tbKey(tb);
          else if (s.phase === "answering" && s.current && s.current.buzzed_team === s.my_team) vibedFor = winKey(s.current);
        }
        last = s;
        render();
      },
      onBuzz(m) {
        const cur = last && last.current;
        const tb = last && last.phase.startsWith("tiebreak_") ? last.tiebreak : null;
        const by = tb || cur;
        const who = by && by.buzzed_team
          ? by.buzzed_player
            ? `${by.buzzed_player} (${nameOf(by.buzzed_team)})`
            : nameOf(by.buzzed_team)
          : null;
        switch (m.result) {
          case "won": {
            // The frame we have may still be the pre-buzz one: same key either way.
            const key = tb ? tbKey(tb) : cur ? winKey(cur) : null;
            wonKey = key;
            MadXixPhoneSound.won();
            if (key) celebrateKey(key);
            else flash("won", "You're on the clock!", team());
            break;
          }
          case "early":
          case "locked_out": {
            let ms = 1000;
            if (m.locked_until && last) {
              const serverNow = last.server_time + (performance.now() - last.receivedAt) / 1000;
              ms = Math.min(4000, Math.max(250, (m.locked_until - serverNow) * 1000));
            }
            penaltyMs = ms;
            penaltyUntil = performance.now() + ms;
            setTimeout(render, ms + 20);
            vibrate([60, 40, 60]);
            MadXixPhoneSound.early();
            flash("early", m.result === "early" ? "Too early!" : "Still locked!");
            setNote("Too early! Wait until the host opens the buzzers.", ms);
            break;
          }
          case "held":
            // Courtesy hold (Z91-1065): no lockout, sound or flash; the buzzer already says so.
            render();
            break;
          case "team_locked": {
            const msg =
              tb && !tb.tied.includes(team())
                ? `Tiebreaker: ${tb.tied.map(nameOf).join(" & ")} only`
                : "Your team is locked out";
            vibrate(30);
            MadXixPhoneSound.miss();
            flash("miss", msg);
            setNote(tb && !tb.tied.includes(team()) ? msg : "Your team already answered this clue.", 1500);
            break;
          }
          case "too_late": {
            vibrate(30);
            MadXixPhoneSound.miss();
            flash("miss", "Beaten to it");
            setNote(who ? `Too late — ${who} got it.` : "Too late!", 1500);
            break;
          }
          case "already_in":
            // your own team has the clue: nothing to say
            break;
          case "ignored": {
            MadXixPhoneSound.miss();
            flash("miss", "Buzzers aren't open");
            setNote("Buzzers aren't open right now.", 1500);
            break;
          }
          default:
            break;
        }
        render();
      },
      onError(m) {
        if (/^team must be/.test(m.message || "")) localStorage.removeItem(TEAM_KEY);
        if (/^teams are locked/.test(m.message || "")) {
          // Picked a different team once the game started / during Final (e.g. from the pick
          // screen): back to picking.
          localStorage.removeItem(TEAM_KEY);
          last = null;
          prevPhase = null;
          const hint = $("name-hint");
          const when = /Final/.test(m.message) ? "during Final" : "once the game starts";
          hint.textContent = `Teams are locked ${when} — rejoin the team you were on.`;
          hint.classList.add("text-red-300");
          hint.classList.remove("text-white/60");
        }
        if (/^name must be/.test(m.message || "")) {
          localStorage.removeItem(NAME_KEY);
          last = null;
          prevPhase = null;
        }
        setMessage(m.message);
        render();
      },
    },
  );

  // ---- input -------------------------------------------------------------------------------

  // Name field: runs of spaces collapse as you type; anything but ASCII letters/digits/spaces is
  // flagged inline and the team buttons stay disabled until the name is valid.
  function checkName() {
    const input = $("player-name");
    const collapsed = input.value.replace(/^ +/, "").replace(/ {2,}/g, " ");
    if (collapsed !== input.value) input.value = collapsed;
    const n = cleanName(input.value);
    const hint = $("name-hint");
    let problem = "";
    if (/[^A-Za-z0-9 ]/.test(input.value)) problem = "Only letters A–Z and numbers 0–9 (no accents, emoji or symbols).";
    else if (n.length > NAME_MAX) problem = `At most ${NAME_MAX} characters.`;
    const ok = !problem && validName(n);
    hint.textContent = problem || (n ? "Now pick your team ↓" : "Letters and numbers, up to 20.");
    hint.classList.toggle("text-red-300", !!problem);
    hint.classList.toggle("text-white/60", !problem);
    input.setAttribute("aria-invalid", problem ? "true" : "false");
    input.classList.toggle("name-needed", !ok);
    document.querySelectorAll("[data-team]").forEach((b) => {
      b.setAttribute("aria-disabled", ok ? "false" : "true");
      b.classList.toggle("opacity-40", !ok);
    });
    return ok ? n : null;
  }

  $("player-name").value = localStorage.getItem(NAME_KEY) || "";
  $("player-name").addEventListener("input", checkName);
  $("name-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    $("player-name").blur();
  });
  checkName();

  document.querySelectorAll("[data-team]").forEach((b) =>
    b.addEventListener("click", () => {
      const n = checkName();
      if (!n) {
        const input = $("player-name");
        input.focus(); // inside the tap, so iOS opens the keyboard
        if (!input.getAttribute("aria-invalid") || input.getAttribute("aria-invalid") === "false") {
          const hint = $("name-hint");
          hint.textContent = "Type your name first ↑";
          hint.classList.add("text-red-300");
          hint.classList.remove("text-white/60");
        }
        input.classList.remove("name-shake");
        void input.offsetWidth;
        input.classList.add("name-shake");
        return;
      }
      localStorage.setItem(NAME_KEY, n);
      localStorage.setItem(TEAM_KEY, b.dataset.team);
      last = null;
      prevPhase = null;
      render();
      game.rehello();
    }),
  );

  $("switch").addEventListener("click", (ev) => {
    ev.preventDefault();
    localStorage.removeItem(TEAM_KEY);
    last = null;
    prevPhase = null;
    $("player-name").value = playerName() || "";
    checkName();
    game.send({ type: "leave" });
    render();
  });

  function buzz() {
    if (!ready()) return;
    MadXixPhoneSound.unlock(); // inside the tap gesture, so iOS allows the feedback sounds
    game.send({ type: "buzz", id: ++buzzSeq });
    const b = $("buzz");
    b.classList.add("pressed");
    setTimeout(() => b.classList.remove("pressed"), 120);
  }

  // pointerdown for the lowest latency; keyboard (Space/Enter) arrives as a click with detail 0.
  $("buzz").addEventListener("pointerdown", (ev) => {
    ev.preventDefault();
    buzz();
  });
  $("buzz").addEventListener("click", (ev) => {
    if (ev.detail === 0) buzz();
  });
  $("buzz").addEventListener("contextmenu", (ev) => ev.preventDefault());

  // ---- Final: shared live boxes ------------------------------------------------------------

  const boxEl = (box) => $(box.kind);
  // Canonical text for comparing a box with the team's saved value.
  const canon = (box, v) => (box.kind === "wager" && /^\d+$/.test(v.trim()) ? String(Number(v.trim())) : v);

  // Why the wager text can't be saved ("" = fine). Only an emptied box ("") clears the team's
  // wager; anything else must be whole dollars (the box is type=text, so "-", "1e", "1." etc. are
  // seen as typed rather than as "").
  function wagerProblem(raw, max) {
    if (raw === "") return "";
    const v = raw.trim();
    if (!/^\d+$/.test(v)) return "Whole dollars only (digits).";
    if (Number(v) > max) return `Max is ${money(max)}.`;
    return "";
  }

  function wagerMax() {
    const me = last && last.teams.find((x) => x.id === team());
    return Math.max(0, me ? me.score : 0);
  }

  function enterBox(box, teamValue) {
    clearTimeout(box.timer);
    box.timer = null;
    box.sent = teamValue;
    box.pending = null;
    box.typedAt = -Infinity;
    box.endFlushed = false;
    box.offline = false;
    const el = boxEl(box);
    el.value = teamValue;
    el.disabled = false;
    if (box.kind === "response") $("response-done").disabled = false;
  }

  // Send the box's text now if it differs from what this phone last sent (and is valid).
  function flush(box) {
    clearTimeout(box.timer);
    box.timer = null;
    const el = boxEl(box);
    if (el.disabled) return;
    const raw = el.value;
    if (canon(box, raw) === canon(box, (box.sent == null ? "" : box.sent))) return;
    let msg;
    if (box.kind === "wager") {
      if (wagerProblem(raw, wagerMax())) return; // shown inline; never sent
      msg = { type: "final_wager", amount: raw === "" ? null : Number(raw.trim()) };
    } else {
      msg = { type: "final_response", response: raw };
    }
    if (game.send(msg)) {
      box.sent = raw;
      box.pending = raw;
      box.pendingAt = performance.now();
      box.offline = false;
    } else {
      box.offline = true; // kept as unsent local text; resent by syncBox once reconnected
    }
  }

  function typed(box) {
    box.typedAt = performance.now();
    clearTimeout(box.timer);
    box.timer = setTimeout(() => flush(box), SEND_DEBOUNCE_MS);
    render();
  }

  // Reconcile the box with the team's saved value (called on every render of its phase).
  function syncBox(box, teamValue, max) {
    const el = boxEl(box);
    const hint = $(`${box.kind}-hint`);
    const local = el.value;
    const problem = box.kind === "wager" ? wagerProblem(local, max) : "";
    const now = performance.now();
    // Our own last send, until the server echoes it (or a short grace passes: then a teammate's
    // newer value wins).
    if (box.pending != null && (canon(box, teamValue) === canon(box, box.pending) || now - box.pendingAt > TYPING_MS)) {
      box.pending = null;
    }
    const awaitingEcho = box.pending != null && canon(box, local) === canon(box, box.pending);
    // Unsent local text (debounce pending, or a send that failed while offline) is never replaced.
    const unsent = canon(box, local) !== canon(box, (box.sent == null ? "" : box.sent));
    const recent = now - box.typedAt < TYPING_MS;
    const typing = recent || unsent || awaitingEcho || !!problem;
    const same = canon(box, local) === canon(box, teamValue);
    if (unsent && !recent && !box.timer && !problem && !el.disabled) flush(box); // retry (reconnect)
    if (!typing && !same && !el.disabled) {
      el.value = teamValue; // stopped typing: adopt the team's value
      box.sent = teamValue;
    }
    const shown = box.kind === "wager" ? (teamValue === "" ? "none yet" : money(Number(teamValue))) : `“${teamValue.trim() || "(blank)"}”`;
    let text;
    let bad = false;
    if (problem) {
      text = `${problem} Not saved — team wager: ${shown}.`;
      bad = true;
    } else if (box.offline && canon(box, el.value) !== canon(box, (box.sent == null ? "" : box.sent))) {
      text = "Not connected — will send when back.";
      bad = true;
    } else if (typing && !same && !awaitingEcho && canon(box, teamValue) !== canon(box, (box.sent == null ? "" : box.sent))) {
      text = `Teammate edited: ${shown}`;
    } else if (unsent || box.timer || awaitingEcho) {
      text = "Saving…";
    } else if (box.kind === "wager") {
      text = teamValue === "" ? "No wager yet." : `Saved for your team ✓ ${shown}`;
    } else {
      text = teamValue.trim() ? "Saved for your team ✓" : "Nothing saved yet.";
    }
    hint.textContent = text;
    hint.classList.toggle("text-red-300", bad);
    hint.classList.toggle("text-white/80", !bad);

    // The Done button doubles as the submitted indicator.
    const has = box.kind === "wager" ? teamValue !== "" : teamValue.trim() !== "";
    const saved = has && !(typing || box.timer) && same;
    const btn = $(`${box.kind}-done`);
    btn.dataset.state = saved ? "saved" : "open";
    if (box.kind === "wager") {
      btn.textContent = saved ? `✓ Wager submitted · ${money(Number(teamValue))}` : has ? "Update wager" : "Submit wager";
      $("wager-saved").textContent = has
        ? "Your team can change it until the host locks wagers."
        : "If no wager is in when the host locks wagers, it's $0.";
    } else {
      btn.textContent = saved ? "✓ Answer submitted" : has ? "Resubmit answer" : "Submit answer";
      $("response-saved").textContent = has
        ? "Your team can change it until time runs out — last saved answer counts."
        : "Whatever's saved when time runs out is your answer. No need to submit.";
    }
  }

  for (const box of Object.values(boxes)) {
    const el = boxEl(box);
    el.addEventListener("input", () => typed(box));
    el.addEventListener("blur", () => {
      flush(box);
      render();
    });
  }

  $("wager-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    flush(boxes.wager);
    $("wager").blur();
    render();
  });

  document.querySelectorAll("[data-wager]").forEach((b) =>
    b.addEventListener("click", () => {
      const max = wagerMax();
      const v = b.dataset.wager;
      $("wager").value = String(v === "all" ? max : v === "half" ? Math.floor(max / 2) : 0);
      sendNow(boxes.wager);
    }),
  );

  function sendNow(box) {
    box.typedAt = -Infinity; // a button tap isn't typing: send now
    flush(box);
    render();
  }

  $("response-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    flush(boxes.response);
    $("response").blur();
    render();
  });
  // Enter in the response box means "done" (the box is a textarea for wrapping, not for lines).
  $("response").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      $("response-form").requestSubmit();
    }
  });

  // Countdown + penalty expiry tick (only re-render while something is moving).
  setInterval(() => {
    const settling = Object.values(boxes).some((b) => b.timer || b.pending != null || performance.now() - b.typedAt < TYPING_MS + 200);
    if (last && (last.timer || holdLeft(last) > 0 || settling || performance.now() < noteUntil + 200)) render();
  }, 100);

  render();
})();
