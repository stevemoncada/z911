// MAD XIX player phone (/mad-xix/play): name + team pick, waiting screen, buzzer, Final
// wager/response. Renders entirely from the server's state (see hub.py); the only local state is
// the name and team choice, the device id (client.js), and short-lived buzz feedback.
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
  let noteUntil = 0; // performance.now() ms: transient note in the subline
  let note = "";
  let vibedFor = null; // clue/rebound key we already celebrated a win for
  let prevPhase = null;
  let buzzSeq = 0;
  let msgTimer = null;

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

  function buzzer(mode, label) {
    const b = $("buzz");
    b.dataset.mode = mode;
    b.disabled = mode === "hidden";
    $("buzz-label").textContent = label;
    show($("buzz-wrap"), mode !== "hidden");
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

    if (!s) {
      headline = "Joining…";
      buzzer("idle", "WAIT");
    } else {
      const cur = s.current;
      const fin = s.final;
      const myFin = fin && fin.teams ? fin.teams[t] : null;
      const left = MadXix.timeLeft(s);
      const ctrl = s.control ? nameOf(s.control) : null;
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
            const leadIn = s.timer && s.timer.kind === "lead_in";
            subline = s.times_up ? "Time's up!" : leadIn ? "You're in — get ready to answer" : "Answer now!";
            if (!leadIn) timer = left;
            buzzer("won", "YOU'RE IN!");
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
          } else {
            subline = cur.locked_teams.length ? "Buzzers re-opened!" : "Buzzers open!";
            buzzer(penalty ? "penalty" : "open", penalty ? "WAIT" : "BUZZ!");
          }
          break;

        case "revealed": {
          headline = cur.outcome === "correct" ? "Correct!" : cur.outcome === "wrong" ? "Wrong" : "Nobody got it";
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
          if (!fin || !fin.eligible.includes(t)) {
            subline = `${fin ? fin.category + " — " : ""}your team sits this one out (score ≤ $0)`;
            standings = true;
            break;
          }
          if (s.phase === "final_wagers") {
            subline = `Category: ${fin.category}`;
            wager = true;
            $("wager-max").textContent = money(Math.max(0, me.score));
            $("wager").max = String(Math.max(0, me.score));
            $("wager-saved").textContent =
              myFin && myFin.wager_submitted
                ? `Wager in: ${money(myFin.wager)}. Any teammate can change it until the host locks wagers.`
                : "No wager yet. If none is in when the host locks wagers, it's $0.";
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
            $("response-saved").textContent =
              myFin && myFin.response_submitted
                ? `Submitted: “${myFin.response || "(blank)"}”. Your team's latest submission counts.`
                : "Nothing submitted yet.";
          }
          break;

        case "final_reveal":
          headline = "Final Jeopardy";
          subline = fin && fin.current_team ? `Revealing ${nameOf(fin.current_team)}…` : "All revealed";
          buzzer("hidden", "");
          standings = true;
          break;

        case "final_standings": {
          const top = [...s.teams].sort((a, b) => b.score - a.score)[0];
          headline = top && top.id === t ? "You won!" : "Final standings";
          subline = fin && fin.response ? `Correct response: ${fin.response}` : "";
          buzzer("hidden", "");
          standings = true;
          break;
        }

        default:
          headline = "";
          buzzer("idle", "WAIT");
      }

      // Entering a Final input phase: prefill from what the team already submitted; after that,
      // never overwrite what this phone is typing.
      if (s.phase !== prevPhase) {
        if (s.phase === "final_wagers") $("wager").value = myFin && myFin.wager_submitted ? myFin.wager : "";
        if (s.phase === "final_answering") $("response").value = (myFin && myFin.response) || "";
        prevPhase = s.phase;
      }

      // Teammates' phones celebrate too (not only the one that buzzed).
      if (s.phase === "answering" && cur && !cur.daily_double && cur.buzzed_team === t) celebrate(cur);
      if (standings) renderStandings(s);
    }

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

  function celebrate(cur) {
    const key = winKey(cur);
    if (vibedFor === key) return;
    vibedFor = key;
    vibrate([120, 60, 240]);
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
        last = s;
        render();
      },
      onBuzz(m) {
        const cur = last && last.current;
        switch (m.result) {
          case "won":
            if (cur) celebrate(cur);
            break;
          case "early":
          case "locked_out": {
            let ms = 250;
            if (m.locked_until && last) {
              const serverNow = last.server_time + (performance.now() - last.receivedAt) / 1000;
              ms = Math.min(2000, Math.max(250, (m.locked_until - serverNow) * 1000));
            }
            penaltyUntil = performance.now() + ms;
            setTimeout(render, ms + 20);
            vibrate(40);
            setNote("Too early! Wait for the host to open buzzers.", 1500);
            break;
          }
          case "team_locked":
            setNote("Your team is locked out of this clue.", 1500);
            break;
          case "too_late":
            setNote(
              cur && cur.buzzed_team
                ? `Too late — ${cur.buzzed_player ? `${cur.buzzed_player} (${nameOf(cur.buzzed_team)})` : nameOf(cur.buzzed_team)} got it.`
                : "Too late!",
              1500,
            );
            break;
          default:
            break;
        }
        render();
      },
      onError(m) {
        if (/^team must be/.test(m.message || "")) localStorage.removeItem(TEAM_KEY);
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
    hint.textContent = problem || (n ? "Now pick your team." : "Letters and numbers, up to 20.");
    hint.classList.toggle("text-red-300", !!problem);
    hint.classList.toggle("text-white/60", !problem);
    input.setAttribute("aria-invalid", problem ? "true" : "false");
    document.querySelectorAll("[data-team]").forEach((b) => {
      b.disabled = !ok;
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
        $("player-name").focus();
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

  $("wager-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const raw = $("wager").value.trim();
    const amount = Number(raw);
    if (raw === "" || !Number.isInteger(amount) || amount < 0) {
      setMessage("Enter a whole-dollar wager.");
      return;
    }
    $("wager").blur();
    game.send({ type: "final_wager", amount }) || setMessage("Not connected — try again in a moment.");
  });

  document.querySelectorAll("[data-wager]").forEach((b) =>
    b.addEventListener("click", () => {
      const s = last;
      const me = s && s.teams.find((x) => x.id === team());
      const max = Math.max(0, me ? me.score : 0);
      const v = b.dataset.wager;
      $("wager").value = v === "all" ? max : v === "half" ? Math.floor(max / 2) : 0;
    }),
  );

  $("response-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const response = $("response").value.trim();
    $("response").blur();
    game.send({ type: "final_response", response }) || setMessage("Not connected — try again in a moment.");
  });

  // Countdown + penalty expiry tick (only re-render while something is moving).
  setInterval(() => {
    if (last && (last.timer || performance.now() < noteUntil + 200)) render();
  }, 100);

  render();
})();
