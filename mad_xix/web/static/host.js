// MAD XIX host phone (/mad-xix/host): Steve's controls. Sign-in gate (Clerk session via
// /mad-xix/auth/me), then a host WebSocket rendered from the `host` projection (see hub.py).
// Big one-tap buttons; the next likely action sits in the fixed bottom bar. Local state is only
// UI state (keypad digits, which sheet is open); everything else comes from the server.
(function () {
  "use strict";

  const TEAM_IDS = ["left", "center", "right"];
  const ROUND_NAMES = { single: "Jeopardy!", double: "Double J!", final: "Final J!" };
  const STEPS = [100, 200, 500, 1000, 2000];
  const MIN_DD_WAGER = 5; // engine.MIN_DD_WAGER
  const SETTINGS = [
    { key: "buzz_window", label: "Buzz window", hint: "No buzz in time = dead clue" },
    { key: "answer", label: "Answer clock", hint: "Starts on a winning buzz" },
    { key: "final", label: "Final clock", hint: "Final Jeopardy! think time" },
    { key: "early_lockout", label: "Early-buzz lockout", hint: "Penalty for buzzing early" },
    { key: "level_delay", label: "Courtesy hold", hint: "Delay for a runaway leader · 0 = off", fmt: "s" },
    { key: "level_lead", label: "Hold when ahead by", hint: "Lead over 2nd place", fmt: "$" },
  ];
  const $ = (id) => document.getElementById(id);

  let game = null;
  let last = null; // newest host state
  let devices = null; // newest devices message
  let me = null; // /mad-xix/auth/me
  let kpDigits = ""; // DD keypad entry
  let kpFor = null; // clue key the keypad belongs to
  let editingWager = false; // DD: re-opened the keypad after a wager was set
  let changingControl = false; // board: re-picking who's in control
  let step = 200; // score-adjust step
  let confirmAction = null;
  let toastTimer = null;

  const money = (n) => (n < 0 ? "−$" : "$") + Math.abs(n).toLocaleString("en-US");
  const show = (el, on, display = "flex") => {
    el.classList.toggle("hidden", !on);
    if (display) el.classList.toggle(display, on);
  };
  const teamOf = (s, id) => s.teams.find((t) => t.id === id);
  const nameOf = (s, id) => (teamOf(s, id) || { name: id }).name;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function button(label, cls, onClick) {
    const b = el("button", `host-btn ${cls}`, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  // A small secondary button with a one-line muted hint under it, as one grid cell.
  function withHint(btn, hint) {
    const wrap = el("div", "flex flex-col gap-1");
    wrap.append(btn, el("p", "px-1 text-xs leading-snug text-white/55", hint));
    return wrap;
  }

  function send(type, args) {
    if (!game || !game.send({ type, ...(args || {}) })) toast("Not connected — try again in a moment.");
  }

  function toast(text, ms = 4000) {
    const t = $("toast");
    t.textContent = text;
    show(t, !!text, null);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => show(t, false, null), ms);
  }

  function ask(title, body, yesLabel, action) {
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = body;
    $("confirm-yes").textContent = yesLabel;
    confirmAction = action;
    show($("confirm"), true, null);
  }

  // ---- sign-in gate ------------------------------------------------------------------------

  function gate(kind, text) {
    show($("gate"), true);
    show($("app"), false);
    $("gate-msg").textContent = text;
    show($("gate-signin"), kind === "signed_out", null);
    show($("gate-signout"), kind === "not_host", null);
    $("gate-who").textContent =
      me && me.signed_in ? `Signed in as ${me.name || me.email || me.user_id}` : "";
  }

  // ---- rendering ---------------------------------------------------------------------------

  function clueKey(cur) {
    return cur ? `${cur.round}:${cur.cat}:${cur.row}` : null;
  }

  // The team whose turn it is right now (gold podium).
  function hotTeam(s) {
    const cur = s.current;
    if (s.phase === "answering" && cur) return cur.daily_double ? s.control : cur.buzzed_team;
    if (s.phase === "final_reveal" && s.final) return s.final.current_team;
    if (s.phase === "tiebreak_answering" && s.tiebreak) return s.tiebreak.buzzed_team;
    return null;
  }

  function renderTeams(s) {
    const box = $("teams");
    box.replaceChildren();
    const hot = hotTeam(s);
    const cur = s.current;
    for (const t of s.teams) {
      const c = el("div", "host-team");
      if (s.control === t.id && s.round !== "final") c.classList.add("ctrl");
      if (hot === t.id) c.classList.add("hot");
      const tb = s.tiebreak;
      const lockedOut = tb && ["tiebreak_reading", "tiebreak_open", "tiebreak_answering"].includes(s.phase)
        ? !tb.tied.includes(t.id) || tb.locked_teams.includes(t.id)
        : cur && ["open", "answering"].includes(s.phase) && cur.locked_teams.includes(t.id);
      if (lockedOut) c.classList.add("out");
      c.append(el("p", "line-clamp-2 break-words text-[11px] font-bold uppercase leading-tight tracking-wide opacity-80", t.name));
      c.append(el("p", "font-display text-xl leading-tight tabular-nums", money(t.score)));
      const n = devices ? devices.teams[t.id] || 0 : null;
      const phones = el(
        "p",
        `text-[11px] ${n === 0 ? "text-red-300" : "opacity-70"}`,
        n == null ? "…" : `${n} phone${n === 1 ? "" : "s"}`,
      );
      const who = devices && devices.names ? devices.names[t.id] || [] : [];
      if (who.length) phones.title = who.join(", ");
      if (hot === t.id) phones.className = "text-[11px] opacity-70";
      c.append(phones);
      box.append(c);
    }
  }

  function renderClock(s) {
    const box = $("clock");
    const t = s.timer;
    if (!t && !s.times_up) return show(box, false, null);
    show(box, true, null);
    if (!t) {
      box.dataset.kind = "up";
      $("clock-label").textContent = "Time's up";
      $("clock-fill").style.width = "0%";
      $("clock-num").textContent = "0";
      return;
    }
    const left = MadXix.timeLeft(s);
    box.dataset.kind = t.kind;
    $("clock-label").textContent =
      { buzz_window: "Buzz in", answer: "Answer", final: "Final" }[t.kind] || t.kind;
    $("clock-fill").style.width = `${Math.max(0, Math.min(100, (left / t.duration) * 100))}%`;
    $("clock-num").textContent = left < 10 ? left.toFixed(1) : left.toFixed(0);
  }

  function renderPickTeam(s) {
    const box = $("pick-team");
    box.replaceChildren();
    for (const t of s.teams) {
      const b = el(
        "button",
        "tile rounded-2xl py-5 font-display text-3xl uppercase active:scale-[0.98]" +
          (s.control === t.id ? " text-jeopardy-gold" : ""),
        t.name,
      );
      b.type = "button";
      b.addEventListener("click", () => {
        changingControl = false;
        send("set_control", { team: t.id });
      });
      box.append(b);
    }
  }

  function renderReveal(rv) {
    show($("reveal-last"), rv.last != null);
    $("reveal-last-title").textContent = rv.last_title || "";
    $("reveal-intro").textContent = rv.intro || "(no intro line)";
    $("reveal-intro").classList.toggle("text-white/50", !rv.intro);
    $("reveal-intro").classList.toggle("text-jeopardy-gold", !!rv.intro);
    show($("reveal-next"), rv.next != null);
    $("reveal-next-title").textContent = rv.next != null ? `${rv.next + 1}. ${rv.next_title || "(untitled)"}` : "";
  }

  function renderGrid(s) {
    const g = $("grid");
    g.replaceChildren();
    const board = s.board;
    if (!board) return;
    board.categories.forEach((cat) => {
      // Shrink long single words (e.g. "BREAKFAST") rather than breaking them mid-word.
      const longest = Math.max(1, ...cat.title.split(/\s+/).map((w) => w.length));
      const words = cat.title.split(/\s+/).length;
      const c = el("div", "host-cat", cat.title);
      c.style.fontSize = `${Math.min(0.62, 5.4 / Math.max(longest + 1, 9), words > 5 ? 0.5 : 1)}rem`;
      g.append(c);
    });
    for (let row = 0; row < 5; row++) {
      board.categories.forEach((cat, ci) => {
        const cell = cat.cells[row];
        const b = el("button", `host-cell${cell.value >= 1000 ? " big" : ""}`, money(cell.value));
        b.type = "button";
        b.disabled = !cell.available;
        b.setAttribute("aria-label", `${cat.title} for ${money(cell.value)}`);
        if (cell.available && cell.daily_double) b.append(el("span", "dd", "DD"));
        b.addEventListener("click", () => send("pick_clue", { cat: ci, row }));
        g.append(b);
      });
    }
  }

  function remainingClues(s) {
    if (!s.board) return 0;
    return s.board.categories.reduce((n, c) => n + c.cells.filter((x) => x.available).length, 0);
  }

  // "End clue" (wire: kill_clue) = nobody gets it: response shown, back to the board.
  function endClueAction() {
    return withHint(
      button("End clue", "host-btn-dark py-3 text-sm", () => send("kill_clue")),
      "Nobody gets it — shows the response, back to the board.",
    );
  }

  // "Void clue" (wire: throw_out) = bad or misread clue: reverses its judgments, control back to
  // who picked, response never shown on the TV.
  function throwOutAction(s) {
    const cur = s.current;
    const judged = cur.outcome === "correct" || cur.outcome === "wrong" || cur.locked_teams.length > 0;
    const b = button("Void clue…", "host-btn-dark py-3 text-sm", () =>
      ask(
        "Void this clue?",
        (judged ? "Every score change judged on it is reversed. " : "") +
          "Control goes back to the team that picked it, the cell stays used, " +
          "and the TV shows “Clue voided” without the response. Manual adjustments stay. Undo brings it back.",
        "Void",
        () => send("throw_out"),
      ),
    );
    return withHint(b, "Bad or misread clue — takes back its points, never shows the response.");
  }

  function endRoundAction(s) {
    const left = remainingClues(s);
    const toFinal = s.round === "double";
    return button(toFinal ? "Go to Final…" : "End round…", "host-btn-dark py-3 text-sm", () =>
      ask(
        toFinal ? "Go to Final Jeopardy?" : "End this round?",
        `${left} clue${left === 1 ? "" : "s"} left unplayed. ` +
          (toFinal
            ? "Every team plays Final; teams at $0 or below can only wager $0."
            : "Double Jeopardy starts; the lowest score picks first."),
        toFinal ? "Go to Final" : "End round",
        () => send("end_round"),
      ),
    );
  }

  // ---- keypad (Daily Double wager) ---------------------------------------------------------

  function kpAmount() {
    return kpDigits === "" ? null : Number(kpDigits);
  }

  function renderKeypad(s) {
    const cur = s.current;
    const max = cur.max_wager;
    const amt = kpAmount();
    const over = amt != null && amt > max;
    const under = amt != null && amt < MIN_DD_WAGER;
    $("kp-value").textContent = amt == null ? "$—" : money(amt);
    $("kp-value").classList.toggle("text-red-300", over || under);
    $("kp-value").classList.toggle("text-jeopardy-gold", !over && !under);
    $("kp-max").textContent = over
      ? `over the max (${money(max)})`
      : under
        ? `minimum ${money(MIN_DD_WAGER)}`
        : `${money(MIN_DD_WAGER)} – ${money(max)}`;
    $("kp-true").textContent = `True Daily Double · ${money(max)}`;

    const quick = $("kp-quick");
    quick.replaceChildren();
    const top = cur.top_value;
    const opts = [...new Set([top / 2, top, Math.floor(max / 200) * 100])].filter((v) => v > 0 && v < max);
    opts.sort((a, b) => a - b);
    for (const v of opts.slice(0, 3)) {
      quick.append(
        button(money(v), "host-btn-dark py-3 text-base", () => {
          kpDigits = String(v);
          render();
        }),
      );
    }
  }

  function buildKeys() {
    const keys = $("kp-keys");
    for (const k of ["1", "2", "3", "4", "5", "6", "7", "8", "9", "C", "0", "⌫"]) {
      const b = el("button", "host-key", k);
      b.type = "button";
      b.addEventListener("click", () => {
        if (k === "C") kpDigits = "";
        else if (k === "⌫") kpDigits = kpDigits.slice(0, -1);
        else if (kpDigits.length < 6) kpDigits = (kpDigits + k).replace(/^0+(?=\d)/, "");
        render();
      });
      keys.append(b);
    }
    $("kp-true").addEventListener("click", () => {
      const cur = last && last.current;
      if (!cur || cur.max_wager == null) return;
      kpDigits = String(cur.max_wager);
      editingWager = false;
      send("set_wager", { amount: cur.max_wager });
    });
  }

  // ---- the clue card -----------------------------------------------------------------------

  function renderClue(s, { wager } = {}) {
    const cur = s.current;
    $("clue-tag").textContent = `${cur.category} · ${money(cur.value)}${cur.daily_double ? " · Daily Double" : ""}`;
    $("clue-text").textContent = cur.clue || "";
    $("clue-response").textContent = cur.response || "";
    $("clue-note").textContent = cur.note ? `Note: ${cur.note}` : "";
    show($("clue-note"), !!cur.note, null);
    const w = $("clue-wager");
    w.textContent = wager || "";
    show(w, !!wager, null);
    renderHold(s);
  }

  // Courtesy hold note (Z91-1065): only on a live regular clue in `open` while the local countdown
  // is still running; `hold` can linger in a cached view with remaining 0.
  function renderHold(s) {
    const h = $("clue-hold");
    const hold = s.hold;
    const on = !!hold && s.phase === "open" && hold.remaining - (s.receivedAt ? (performance.now() - s.receivedAt) / 1000 : 0) > 0;
    if (on) h.textContent = `${nameOf(s, hold.team)} on courtesy hold (${+Number(hold.duration).toFixed(2)} s)`;
    show(h, on, null);
  }

  function renderFinalClue(fin) {
    $("clue-tag").textContent = `Final Jeopardy · ${fin.category}`;
    $("clue-text").textContent = fin.clue || "";
    $("clue-response").textContent = fin.response || "";
    $("clue-note").textContent = fin.note ? `Note: ${fin.note}` : "";
    show($("clue-note"), !!fin.note, null);
    show($("clue-wager"), false, null);
  }

  function renderTbClue(s) {
    const tb = s.tiebreak;
    $("clue-tag").textContent = `Tiebreaker · ${tb.category}`;
    $("clue-text").textContent = tb.clue || "";
    $("clue-response").textContent = tb.response || "";
    $("clue-note").textContent = tb.note ? `Note: ${tb.note}` : "";
    show($("clue-note"), !!tb.note, null);
    const w = $("clue-wager");
    w.textContent = "No points either way — the scores never change.";
    show(w, true, null);
  }

  const tiedNames = (s) => s.tiebreak.tied.map((t) => nameOf(s, t)).join(" & ");

  function killTbAction() {
    return withHint(
      button("End clue (still tied)", "host-btn-dark py-3 text-sm", () => send("kill_clue")),
      "Nobody gets it — ends still tied.",
    );
  }

  function renderFinalList(s, mode) {
    const ol = $("final-list");
    ol.replaceChildren();
    const fin = s.final;
    const order = mode === "standings" ? [...s.teams].sort((a, b) => b.score - a.score).map((t) => t.id) : TEAM_IDS;
    for (const id of order) {
      const t = teamOf(s, id);
      const ft = fin && fin.teams[id];
      const cur = mode === "reveal" && fin.current_team === id;
      const li = el(
        "li",
        "flex flex-col gap-1 rounded-xl px-3 py-2 " +
          (cur ? "bg-jeopardy-gold/20 ring-2 ring-jeopardy-gold" : "bg-black/25"),
      );
      const top = el("div", "flex items-baseline justify-between gap-2");
      top.append(el("p", "truncate font-display text-lg uppercase", t.name));
      top.append(el("p", "font-display text-lg tabular-nums text-jeopardy-gold", money(t.score)));
      li.append(top);
      let detail = "";
      if (!ft) detail = "";
      else if (mode === "wagers") detail = ft.wager_submitted ? `wager ${money(ft.wager)}` : "no wager yet ($0 if locked now)";
      else if (mode === "locked") detail = `wager ${money(ft.wager || 0)}`;
      else if (mode === "answering") detail = `wager ${money(ft.wager || 0)} · ${ft.response_submitted ? "response in ✓" : "no response yet"}`;
      else {
        const res = ft.correct === true ? " · ✓ correct" : ft.correct === false ? " · ✗ wrong" : "";
        const pending = mode === "reveal" && ft.correct != null && !ft.wager_shown ? " · wager not shown yet" : "";
        detail = `wager ${money(ft.wager || 0)}${res}${pending}`;
      }
      li.append(el("p", "text-sm text-white/75", detail));
      if (ft && (mode === "reveal" || mode === "standings")) {
        li.append(el("p", `font-clue ${cur ? "text-xl" : "text-base"} leading-snug text-white`, `“${ft.response || "(blank)"}”`));
      }
      ol.append(li);
    }
  }

  // ---- main render -------------------------------------------------------------------------

  const JOIN_QR_PHASES = ["board", "final_standings", "tiebreak_done"]; // hub.JOIN_QR_PHASES

  function setPgMenu(open) {
    $("pg-menu").classList.toggle("hidden", !open);
    $("pg-toggle").setAttribute("aria-expanded", open ? "true" : "false");
  }

  function render() {
    const s = last;
    if (!s) return;
    const cur = s.current;
    const fin = s.final;
    const ctrl = s.control ? nameOf(s, s.control) : null;
    const key = clueKey(cur);
    if (key !== kpFor) {
      kpFor = key;
      kpDigits = "";
      editingWager = false;
    }
    if (s.phase !== "board") changingControl = false;

    $("round-label").textContent = s.phase.startsWith("tiebreak_") ? "Tiebreaker" : ROUND_NAMES[s.round] || "MAD XIX";
    const boards = devices ? devices.boards : null;
    const bp = $("board-pill");
    bp.textContent = boards == null ? "board…" : boards ? "Board on" : "No board";
    bp.className = `rounded-full px-2 py-1 text-[11px] ${boards === 0 ? "bg-red-900/60 text-red-200" : "bg-black/30 text-white/60"}`;
    const undo = $("undo");
    show(undo, !!s.can_undo, null);
    undo.classList.toggle("undo-hot", ["revealed", "final_reveal", "tiebreak_done"].includes(s.phase));
    $("tools-undo").disabled = !s.can_undo;
    // PG popover: Join QR / Tutorial on the board, only between clues; the tutorial also only before the game starts.
    const between = JOIN_QR_PHASES.includes(s.phase);
    const qrOn = !!s.join_qr;
    const tutOn = !!s.tutorial;
    const qrOff = !qrOn && !between;
    const tutOff = !tutOn && (!between || !!s.teams_locked);
    const pg = $("pg-toggle");
    pg.classList.toggle("qr-on", qrOn || tutOn);
    pg.disabled = qrOff && tutOff;
    if (pg.disabled) setPgMenu(false);
    for (const [id, on, off] of [
      ["pg-qr", qrOn, qrOff],
      ["pg-tutorial", tutOn, tutOff],
    ]) {
      const row = $(id);
      row.disabled = off;
      row.setAttribute("aria-checked", on ? "true" : "false");
      row.classList.toggle("pg-on", on);
      row.lastElementChild.textContent = on ? "On" : "Off";
    }

    renderTeams(s);
    renderClock(s);
    renderToolsSheet(s);
    renderSettingsSheet(s);
    renderTeamNames(s);

    let headline = "";
    let subline = "";
    let pickTeam = false;
    let revealCard = false;
    let grid = false;
    let keypad = false;
    let clue = false;
    let finalList = null;
    const primary = []; // rows of buttons for the bottom bar
    const secondary = [];

    switch (s.phase) {
      case "board": {
        const rv = s.reveal;
        // Keep the reveal card up until the first pick, so the last title's intro can be read.
        revealCard = !!rv && rv.revealed > 0 && remainingClues(s) === 30;
        if (rv && rv.next != null && !changingControl) {
          revealCard = true;
          headline = "Reveal the categories";
          subline = `${rv.revealed} of 6 shown. Read each title, then its intro.`;
          primary.push([button("Reveal next", "host-btn-primary py-5 text-2xl", () => send("reveal_category"))]);
          secondary.push(button("Reveal all", "host-btn-dark py-3 text-sm", () => send("reveal_all_categories")));
          secondary.push(
            button(s.control ? `${ctrl} picks · change` : "Set who picks", "host-btn-dark py-3 text-sm", () => (
              (changingControl = true), render()
            )),
          );
        } else if (!s.control || changingControl) {
          revealCard = revealCard && !changingControl;
          headline = s.control ? "Who picks?" : "Who picks first?";
          subline = "Tap the team in control.";
          pickTeam = true;
          if (changingControl)
            secondary.push(button("Cancel", "host-btn-dark py-3 text-sm", () => ((changingControl = false), render())));
        } else {
          headline = `${ctrl} picks`;
          subline = "Tap the clue they call. DD = Daily Double (only you see it).";
          grid = true;
          secondary.push(
            button("Change who picks", "host-btn-dark py-3 text-sm", () => ((changingControl = true), render())),
          );
          secondary.push(endRoundAction(s));
        }
        break;
      }

      case "dd_wager":
        headline = "Daily Double!";
        subline = `${ctrl} · ${cur.category} · enter their wager`;
        keypad = true;
        primary.push([wagerButton(s)]);
        secondary.push(button("Cancel pick", "host-btn-dark py-3 text-sm", () => send("cancel_clue")));
        secondary.push(endClueAction());
        secondary.push(throwOutAction(s));
        break;

      case "reading":
        if (cur.daily_double && editingWager) {
          headline = "Change wager";
          subline = `${ctrl} · currently ${money(cur.wager)}`;
          keypad = true;
          primary.push([wagerButton(s)]);
          secondary.push(button("Keep " + money(cur.wager), "host-btn-dark py-3 text-sm", () => ((editingWager = false), render())));
          break;
        }
        clue = true;
        if (cur.daily_double) {
          headline = "Read the Daily Double";
          subline = `${ctrl} wagered ${money(cur.wager)}. Start the clock when you've read it.`;
          renderClue(s, { wager: `${ctrl} plays for ±${money(cur.wager)}` });
          primary.push([button("Start answer clock", "host-btn-primary py-5 text-2xl", () => send("open_buzzers"))]);
          secondary.push(button("Change wager", "host-btn-dark py-3 text-sm", () => ((editingWager = true), (kpDigits = String(cur.wager)), render())));
        } else {
          headline = "Read the clue";
          subline = "Buzzers are locked until you open them.";
          renderClue(s);
          primary.push([button("Open buzzers", "host-btn-primary py-5 text-2xl", () => send("open_buzzers"))]);
        }
        secondary.push(button("Cancel pick (mis-tap)", "host-btn-dark py-3 text-sm", () => send("cancel_clue")));
        secondary.push(endClueAction());
        secondary.push(throwOutAction(s));
        break;

      case "open":
        headline = cur.locked_teams.length ? "Buzzers re-opened" : "Buzzers open";
        subline = cur.locked_teams.length
          ? `${cur.locked_teams.map((t) => nameOf(s, t)).join(" & ")} locked out. Waiting for a buzz…`
          : "Waiting for a buzz…";
        clue = true;
        renderClue(s);
        secondary.push(endClueAction());
        secondary.push(throwOutAction(s));
        break;

      case "answering": {
        const team = cur.daily_double ? s.control : cur.buzzed_team;
        const amt = cur.daily_double ? cur.wager : cur.value;
        headline = cur.daily_double
          ? `${nameOf(s, team)} answers`
          : cur.buzzed_player
            ? `${cur.buzzed_player} (${nameOf(s, team)}) buzzed in!`
            : `${nameOf(s, team)} buzzed in!`;
        subline = s.times_up ? "Time's up — mark it." : `Answering for ±${money(amt)}`;
        clue = true;
        renderClue(s, cur.daily_double ? { wager: `Daily Double wager ${money(cur.wager)}` } : {});
        primary.push([
          button("✗ Wrong", "host-btn-bad py-6 text-2xl", () => send("judge", { correct: false })),
          button("✓ Correct", "host-btn-good py-6 text-2xl", () => send("judge", { correct: true })),
        ]);
        secondary.push(endClueAction());
        secondary.push(throwOutAction(s));
        break;
      }

      case "revealed":
        if (cur.outcome === "correct") headline = `${ctrl} got it!`;
        else if (cur.outcome === "wrong") headline = "Wrong";
        else if (cur.outcome === "thrown_out") headline = "Clue voided";
        else headline = "Nobody got it";
        if (cur.outcome === "thrown_out")
          subline = `Any scores judged on it are reversed. TV hides the response.${ctrl ? ` ${ctrl} picks.` : ""}`;
        else subline = cur.outcome === "correct" ? `${ctrl} picks next.` : ctrl ? `${ctrl} still picks.` : "";
        clue = true;
        renderClue(s);
        primary.push([
          button(
            remainingClues(s) ? "Back to board" : s.round === "double" ? "On to Final" : "On to Double Jeopardy",
            "host-btn-primary py-5 text-2xl",
            () => send("back_to_board"),
          ),
        ]);
        if (cur.outcome !== "thrown_out") secondary.push(throwOutAction(s));
        if (remainingClues(s)) secondary.push(endRoundAction(s));
        break;

      case "final_wagers": {
        const inCount = fin.eligible.filter((t) => fin.teams[t].wager_submitted).length;
        headline = "Final Jeopardy";
        subline = `Category: ${fin.category}. Teams are wagering on their phones.`;
        finalList = "wagers";
        clue = true;
        renderFinalClue(fin);
        primary.push([
          button(`Lock wagers (${inCount}/${fin.eligible.length} in)`, "host-btn-primary py-5 text-xl", () => {
            const missing = fin.eligible.filter((t) => !fin.teams[t].wager_submitted).map((t) => nameOf(s, t));
            if (!missing.length) return send("lock_wagers");
            ask(
              "Lock wagers now?",
              `${missing.join(" & ")} ${missing.length === 1 ? "hasn't" : "haven't"} wagered yet and will play for $0.`,
              "Lock",
              () => send("lock_wagers"),
            );
          }),
        ]);
        break;
      }

      case "final_locked":
        headline = "Wagers locked";
        subline = `Category: ${fin.category}. Reveal the clue to start the ${(s.settings || {}).final || 60} s clock.`;
        finalList = "locked";
        clue = true;
        renderFinalClue(fin);
        primary.push([button("Reveal the clue", "host-btn-primary py-5 text-2xl", () => send("reveal_final_clue"))]);
        break;

      case "final_answering":
        headline = "Think music…";
        subline = "Teams are writing their responses.";
        finalList = "answering";
        clue = true;
        renderFinalClue(fin);
        break;

      case "final_reveal": {
        finalList = "reveal";
        const ct = fin.current_team;
        if (!ct) {
          headline = "All judged";
          subline = "Show the final standings on the Board.";
          primary.push([button("Show standings", "host-btn-primary py-5 text-2xl", () => send("show_standings"))]);
          break;
        }
        const ft = fin.teams[ct];
        headline = nameOf(s, ct);
        if (!ft.shown) {
          subline = `Lowest score first. Wager ${money(ft.wager || 0)}.`;
          primary.push([
            button(`Show ${nameOf(s, ct)}'s response`, "host-btn-primary py-5 text-xl", () => send("show_final_response")),
          ]);
        } else if (ft.correct == null) {
          subline = `Correct response: ${fin.response} — rule it. The TV shows Right/Wrong; the wager and score wait for the next tap.`;
          primary.push([
            button("✗ Wrong", "host-btn-bad py-6 text-2xl", () => send("judge", { correct: false })),
            button("✓ Correct", "host-btn-good py-6 text-2xl", () => send("judge", { correct: true })),
          ]);
        } else {
          const w = ft.wager || 0;
          const score = teamOf(s, ct).score;
          const after = ft.correct ? score + w : score - w;
          subline =
            `Ruled ${ft.correct ? "✓ correct" : "✗ wrong"}. ` +
            `Show the wager: ${ft.correct ? "+" : "−"}${money(w)} → ${money(after)}. Undo changes the ruling.`;
          primary.push([
            button(`Show wager ${ft.correct ? "+" : "−"}${money(w)}`, "host-btn-primary py-5 text-xl", () => send("reveal_final_wager")),
          ]);
        }
        break;
      }

      case "final_standings": {
        const top = [...s.teams].sort((a, b) => b.score - a.score);
        const tie = top.length > 1 && top[0].score === top[1].score;
        const tb = s.tiebreak;
        const st = s.tiebreaker || {};
        subline = fin && fin.response ? `Final response: ${fin.response}` : "";
        if (tb && tb.outcome === "won" && tb.winner) {
          headline = `${nameOf(s, tb.winner)} wins!`;
          subline = `Won the tiebreaker. ${subline}`;
        } else if (tb && tb.outcome === "still_tied" && tie) {
          headline = "Still tied";
          subline = "The tiebreaker didn't settle it — adjust scores in Scores ⋯ (or call co-champions).";
        } else headline = tie ? "It's a tie!" : `${top[0].name} wins!`;
        if (tie && !tb) {
          const b = button("Play tiebreaker", "host-btn-primary py-5 text-2xl", () => send("play_tiebreaker"));
          b.disabled = !st.can_play;
          primary.push([b]);
          if (!st.has_content) subline = "No tiebreaker clue — add one in the Clue Editor (set_tiebreaker).";
          else subline = `${(st.tied || []).map((t) => nameOf(s, t)).join(" & ")} are tied. One sudden-death clue; no points change.`;
        }
        finalList = "standings";
        secondary.push(button("Reset game…", "host-btn-danger py-3 text-sm", askReset));
        break;
      }

      case "tiebreak_category":
        headline = "Tiebreaker";
        subline = `TV shows the category. ${tiedNames(s)} only — first correct response wins.`;
        clue = true;
        renderTbClue(s);
        primary.push([button("Show clue", "host-btn-primary py-5 text-2xl", () => send("show_tiebreaker_clue"))]);
        secondary.push(button("Cancel tiebreaker", "host-btn-dark py-3 text-sm", () => send("cancel_clue")));
        break;

      case "tiebreak_reading":
        headline = "Read the tiebreaker";
        subline = `Buzzers are locked until you open them. ${tiedNames(s)} only.`;
        clue = true;
        renderTbClue(s);
        primary.push([button("Open buzzers", "host-btn-primary py-5 text-2xl", () => send("open_buzzers"))]);
        secondary.push(button("Cancel tiebreaker", "host-btn-dark py-3 text-sm", () => send("cancel_clue")));
        secondary.push(killTbAction());
        break;

      case "tiebreak_open": {
        const tb = s.tiebreak;
        const left = tb.tied.filter((t) => !tb.locked_teams.includes(t));
        headline = tb.locked_teams.length ? "Buzzers re-opened" : "Buzzers open";
        subline = `${left.map((t) => nameOf(s, t)).join(" & ")} can buzz. No buzz in time = still tied.`;
        clue = true;
        renderTbClue(s);
        secondary.push(killTbAction());
        break;
      }

      case "tiebreak_answering": {
        const tb = s.tiebreak;
        const team = nameOf(s, tb.buzzed_team);
        headline = tb.buzzed_player ? `${tb.buzzed_player} (${team}) buzzed in!` : `${team} buzzed in!`;
        subline = s.times_up ? "Time's up — mark it." : "Right wins the game; wrong locks them out.";
        clue = true;
        renderTbClue(s);
        primary.push([
          button("✗ Wrong", "host-btn-bad py-6 text-2xl", () => send("judge", { correct: false })),
          button("✓ Correct", "host-btn-good py-6 text-2xl", () => send("judge", { correct: true })),
        ]);
        secondary.push(killTbAction());
        break;
      }

      case "tiebreak_done": {
        const tb = s.tiebreak;
        if (tb.outcome === "won" && tb.winner) {
          headline = `${nameOf(s, tb.winner)} wins!`;
          subline = "TV shows the winner and the response. Scores are unchanged.";
        } else {
          headline = "Still tied";
          subline = "TV shows the response and “Still tied”. Settle it by hand in Scores ⋯.";
        }
        clue = true;
        renderTbClue(s);
        primary.push([button("Back to standings", "host-btn-primary py-5 text-2xl", () => send("show_standings"))]);
        break;
      }

      default:
        headline = s.phase;
    }

    $("headline").textContent = headline;
    $("subline").textContent = subline;
    show($("reveal"), revealCard);
    if (revealCard) renderReveal(s.reveal);
    show($("pick-team"), pickTeam);
    if (pickTeam) renderPickTeam(s);
    show($("grid"), grid, null);
    if (grid) renderGrid(s);
    show($("keypad"), keypad);
    if (keypad) renderKeypad(s);
    show($("clue"), clue);
    show($("final-list"), !!finalList);
    if (finalList) renderFinalList(s, finalList);

    const sec = $("secondary");
    sec.replaceChildren(...secondary);
    show(sec, secondary.length > 0, "grid");

    const bar = $("actions-inner");
    bar.replaceChildren(
      ...primary.map((row) => {
        const r = el("div", `grid gap-2 ${row.length > 1 ? "grid-cols-2" : "grid-cols-1"}`);
        r.append(...row);
        return r;
      }),
    );
    show($("actions"), primary.length > 0, null);
  }

  function wagerButton(s) {
    const amt = kpAmount();
    const max = s.current.max_wager;
    const b = button(
      amt == null ? "Enter a wager" : `Lock in ${money(amt)}`,
      "host-btn-primary py-5 text-2xl",
      () => {
        editingWager = false;
        send("set_wager", { amount: amt });
      },
    );
    b.disabled = amt == null || amt < MIN_DD_WAGER || amt > max;
    return b;
  }

  // ---- tools sheet -------------------------------------------------------------------------

  function stepAmount() {
    const raw = $("step-custom").value.trim();
    const n = Number(raw);
    return raw && Number.isInteger(n) && n > 0 ? n : step;
  }

  function renderToolsSheet(s) {
    const custom = $("step-custom").value.trim() !== "";
    document.querySelectorAll("[data-step]").forEach((b) => {
      const on = !custom && Number(b.dataset.step) === step;
      b.classList.toggle("on", on);
    });
    const rows = $("adjust-rows");
    rows.replaceChildren();
    const amt = stepAmount();
    for (const t of s.teams) {
      const r = el("div", "grid grid-cols-[4.5rem_1fr_4.5rem] items-center gap-2");
      r.append(button(`−${amt >= 1000 ? amt / 1000 + "k" : amt}`, "host-btn-bad py-3 text-lg", () => send("adjust_score", { team: t.id, delta: -stepAmount() })));
      const mid = el("div", "min-w-0 text-center");
      mid.append(el("p", "truncate text-xs font-bold uppercase tracking-wider text-white/70", t.name));
      mid.append(el("p", "font-display text-2xl tabular-nums text-jeopardy-gold", money(t.score)));
      r.append(mid);
      r.append(button(`+${amt >= 1000 ? amt / 1000 + "k" : amt}`, "host-btn-good py-3 text-lg", () => send("adjust_score", { team: t.id, delta: stepAmount() })));
      rows.append(r);
    }
    $("tools-who").textContent = me ? me.name || me.email || "" : "";
  }

  function buildToolsSheet() {
    const row = $("step-row");
    for (const v of STEPS) {
      const b = el("button", "host-step", v >= 1000 ? `${v / 1000}k` : String(v));
      b.type = "button";
      b.dataset.step = String(v);
      b.addEventListener("click", () => {
        step = v;
        $("step-custom").value = "";
        render();
      });
      row.append(b);
    }
    $("step-custom").addEventListener("input", render);
    $("tools-open").addEventListener("click", () => show($("tools"), true, null));
    $("tools-close").addEventListener("click", () => {
      $("step-custom").blur();
      show($("tools"), false, null);
    });
    $("tools").addEventListener("click", (ev) => {
      if (ev.target === $("tools")) show($("tools"), false, null);
    });
    $("tools-undo").addEventListener("click", () => send("undo"));
    $("tools-reset").addEventListener("click", askReset);
    $("undo").addEventListener("click", () => send("undo"));
    $("pg-toggle").addEventListener("click", (ev) => {
      ev.stopPropagation();
      setPgMenu($("pg-menu").classList.contains("hidden"));
    });
    $("pg-qr").addEventListener("click", () => {
      send("show_join_qr", { show: !(last && last.join_qr) });
      setPgMenu(false);
    });
    $("pg-tutorial").addEventListener("click", () => {
      send("show_tutorial", { show: !(last && last.tutorial) });
      setPgMenu(false);
    });
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest("#pg-menu")) setPgMenu(false);
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !$("pg-menu").classList.contains("hidden")) {
        setPgMenu(false);
        $("pg-toggle").focus();
      }
    });
    $("confirm-no").addEventListener("click", () => show($("confirm"), false, null));
    $("confirm-yes").addEventListener("click", () => {
      show($("confirm"), false, null);
      const fn = confirmAction;
      confirmAction = null;
      fn && fn();
    });
  }

  // ---- settings sheet ----------------------------------------------------------------------

  // Taps faster than the WebSocket round trip step from the last value sent, not the last render.
  const pendingSettings = {};

  // Seconds as shown: "10 s", "1 s", "0.75 s", "1.5 s" (values are on a 0.25 s grid at worst).
  const fmtSeconds = (v) => `${+Number(v).toFixed(2)} s`;
  const fmtSetting = (def, v) => (def.fmt === "$" ? money(v) : fmtSeconds(v));

  function stepSetting(def, lim, v, dir) {
    const base = pendingSettings[def.key] ?? v;
    // Snap to the step grid so fractional steps (0.25 s) never accumulate float drift.
    const stepped = Math.round((base + dir * lim.step) / lim.step) * lim.step;
    const next = Math.min(lim.max, Math.max(lim.min, +stepped.toFixed(2)));
    if (next === base) return;
    pendingSettings[def.key] = next;
    const num = document.querySelector(`[data-setting="${def.key}"]`);
    if (num) num.textContent = fmtSetting(def, next);
    send("set_setting", { key: def.key, value: next });
  }

  function renderSettingsSheet(s) {
    const vals = s.settings || {};
    const limits = s.setting_limits || {};
    const rows = $("settings-rows");
    rows.replaceChildren();
    let allDefault = true;
    for (const def of SETTINGS) {
      const lim = limits[def.key];
      const v = vals[def.key];
      if (!lim || v == null) continue;
      if (v !== lim.default) allDefault = false;
      if (pendingSettings[def.key] === v) delete pendingSettings[def.key];
      const shown = pendingSettings[def.key] ?? v;
      const r = el("div", "grid grid-cols-[3.5rem_1fr_3.5rem] items-center gap-2 rounded-2xl bg-black/25 p-2");
      const down = button("−", "host-btn-dark py-3 text-2xl", () => stepSetting(def, lim, v, -1));
      down.disabled = shown <= lim.min;
      down.setAttribute("aria-label", `${def.label} shorter`);
      const mid = el("div", "min-w-0 text-center");
      mid.append(el("p", "truncate text-xs font-bold uppercase tracking-wider text-white/70", def.label));
      const num = el("p", "font-display text-3xl tabular-nums text-jeopardy-gold", fmtSetting(def, shown));
      num.dataset.setting = def.key;
      mid.append(num);
      mid.append(el("p", "truncate text-[11px] text-white/50", `${def.hint} · ${fmtSetting(def, lim.min)}–${fmtSetting(def, lim.max)}`));
      const up = button("+", "host-btn-dark py-3 text-2xl", () => stepSetting(def, lim, v, 1));
      up.disabled = shown >= lim.max;
      up.setAttribute("aria-label", `${def.label} longer`);
      r.append(down, mid, up);
      rows.append(r);
    }
    const d = $("settings-defaults");
    d.disabled = allDefault;
    d.textContent = allDefault ? "Defaults (in use)" : "Defaults";
  }

  // Team names: inputs are refilled from state only while the host isn't editing them (not
  // focused, and not holding unsaved text that differs from the saved name).
  const DEFAULT_TEAM_NAMES = { left: "Left", center: "Center", right: "Right" }; // content.DEFAULT_TEAM_NAMES
  let teamNamesSaving = false;
  const teamInputs = () => Array.from(document.querySelectorAll("#team-names input[data-team]"));
  const intendedName = (inp) => inp.value.trim() || DEFAULT_TEAM_NAMES[inp.dataset.team];

  function renderTeamNames(s) {
    let allSaved = true;
    for (const inp of teamInputs()) {
      const saved = nameOf(s, inp.dataset.team);
      if (inp.dataset.dirty && intendedName(inp) === saved) delete inp.dataset.dirty;
      if (inp.dataset.dirty) allSaved = false;
      if (document.activeElement === inp || inp.dataset.dirty) continue;
      if (inp.value !== saved) inp.value = saved;
    }
    if (teamNamesSaving && allSaved) {
      teamNamesSaving = false;
      toast("Team names saved", 1500);
    }
  }

  function buildTeamNames() {
    const form = $("team-names");
    for (const inp of teamInputs()) {
      inp.addEventListener("input", () => {
        inp.dataset.dirty = "1";
      });
    }
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (!last) return;
      const names = {};
      for (const inp of teamInputs()) {
        if (intendedName(inp) !== nameOf(last, inp.dataset.team)) names[inp.dataset.team] = inp.value.trim();
      }
      if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      if (!Object.keys(names).length) {
        for (const inp of teamInputs()) delete inp.dataset.dirty;
        renderTeamNames(last);
        return;
      }
      teamNamesSaving = true;
      send("set_team_names", { names });
    });
  }

  // Game switcher (``games`` message, authed hosts only).
  let games = null;

  function renderGames() {
    const box = $("games");
    box.replaceChildren();
    if (!games) {
      box.append(el("p", "text-sm text-white/50", "Loading games…"));
      return;
    }
    for (const g of games) {
      const r = el("div", "flex min-h-14 items-center gap-2 rounded-2xl bg-black/25 p-2 pl-3");
      r.append(el("p", "min-w-0 flex-1 truncate text-lg text-white", g.name));
      if (g.active) {
        r.append(el("span", "shrink-0 rounded-full bg-jeopardy-gold px-3 py-1 text-xs font-bold uppercase tracking-wider text-jeopardy-deep", "Active"));
      } else {
        const b = button("Switch", "host-btn-dark shrink-0 px-4 py-2 text-base", () =>
          ask(
            `Switch to ${g.name}?`,
            "The current game is saved and resumes where it left off if you switch back.",
            "Switch",
            () => send("set_active_game", { game_id: g.id }),
          ),
        );
        r.append(b);
      }
      box.append(r);
    }
  }

  function buildSettingsSheet() {
    const bm = document.querySelector('meta[name="madxix-build"]');
    if (bm && bm.content) $("build-label").textContent = "Build " + bm.content;
    $("settings-open").addEventListener("click", () => show($("settings"), true, null));
    $("settings-close").addEventListener("click", () => show($("settings"), false, null));
    $("settings").addEventListener("click", (ev) => {
      if (ev.target === $("settings")) show($("settings"), false, null);
    });
    $("settings-defaults").addEventListener("click", () => send("reset_settings"));
    buildTeamNames();
    renderGames();
  }

  function askReset() {
    ask(
      "Reset the game?",
      "All scores go to $0 and a fresh Jeopardy! board comes back. The clues themselves aren't changed.",
      "Reset",
      () => {
        show($("tools"), false, null);
        send("reset_game");
      },
    );
  }

  // ---- connection --------------------------------------------------------------------------

  function start() {
    show($("gate"), false);
    show($("app"), true);
    game = MadXix.connect(() => ({ type: "hello", role: "host" }), {
      onStatus(up) {
        $("conn").className = `h-2.5 w-2.5 shrink-0 rounded-full ${up ? "bg-emerald-400" : "bg-amber-400 animate-pulse"}`;
        if (!up) toast("Reconnecting…", 2000);
      },
      onWelcome(m) {
        if (!m.authed) {
          game.close();
          gate("signed_out", "Your host session ended. Sign in again.");
        }
      },
      onDevices(m) {
        devices = m;
        render();
      },
      onGames(m) {
        const prev = games && games.find((g) => g.active);
        games = m.games || [];
        const now = games.find((g) => g.active);
        if (prev && now && prev.id !== now.id) toast(`Now playing ${now.name}`, 2500);
        renderGames();
      },
      onError(m) {
        for (const k of Object.keys(pendingSettings)) delete pendingSettings[k];
        teamNamesSaving = false;
        toast(m.message || "Something went wrong");
      },
      onState(s) {
        if (s.role !== "host") return;
        last = s;
        render();
      },
    });
  }

  buildKeys();
  buildToolsSheet();
  buildSettingsSheet();
  setInterval(() => {
    if (last && last.timer) renderClock(last);
    if (last && last.hold && last.current) renderHold(last);
  }, 100);

  const authError = new URLSearchParams(location.search).get("auth_error");
  if (authError) $("gate-error").textContent = authError;

  fetch("/mad-xix/auth/me", { cache: "no-store" })
    .then((r) => r.json())
    .then((m) => {
      me = m;
      if (!m.signed_in) gate("signed_out", "Host controls need a sign-in.");
      else if (!m.host)
        gate("not_host", "Not authorized. This account isn't on the host list — sign out and use the host's account.");
      else start();
    })
    .catch(() => gate("error", "Couldn't check sign-in. Reload to try again."));
})();
