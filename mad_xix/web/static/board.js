// MAD XIX Board (/mad-xix/board): the read-only TV view, cast from the iPad.
// Renders entirely from the server's public state (see hub.py / projections.py). The only control
// is the one-time "Tap to start" screen, which unlocks audio and asks the iPad to stay awake.
// Sounds fire on state *transitions* (never on the first state after load/reconnect), except the
// Final think loop, which simply follows the phase.
(function () {
  "use strict";

  const TEAMS = ["left", "center", "right"];
  const $ = (id) => document.getElementById(id);
  const S = window.MadXixSound;

  let state = null;
  let started = false;
  let splashText = "";
  let splashUntil = 0;
  let splashTimer = null;
  let toastTimer = null;
  const shownScore = {}; // team -> last rendered score (for the bump animation)
  // Final reveal: last rendered ruling / wager per team, and when each one popped in, so a
  // re-render mid-animation keeps its place (rows are rebuilt on every render).
  const frSeen = {};
  const frPopAt = {};
  const FR_POP_MS = 900;

  const money = (n) => (n < 0 ? "−$" : "$") + Math.abs(n).toLocaleString("en-US");
  const teamOf = (s, id) => s.teams.find((t) => t.id === id) || { id, name: id, score: 0 };
  const nameOf = (s, id) => teamOf(s, id).name;
  const show = (el, on) => (el.hidden = !on);
  const unit = () => $("stage").clientWidth / 100;

  function toast(text, ms = 8000) {
    const el = $("toast");
    el.textContent = text;
    show(el, true);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => show(el, false), ms);
  }

  // ---- auto-fit ------------------------------------------------------------------------------
  // Largest font size (in stage units) at which `el` fits inside `box`, between minU and maxU.
  // Cached on text + box size, so re-renders are free.
  function fit(box, el, maxU, minU) {
    const w = box.clientWidth;
    const h = box.clientHeight;
    if (!w || !h) return;
    const key = `${el.textContent}|${w}x${h}`;
    if (el.dataset.fit === key) return;
    el.dataset.fit = key;
    const u = unit();
    const fits = () => el.offsetHeight <= h && el.scrollWidth <= Math.min(el.clientWidth, w) + 1;
    let lo = minU * u;
    let hi = maxU * u;
    el.style.fontSize = `${hi}px`;
    if (fits()) return;
    for (let i = 0; i < 12; i++) {
      const mid = (lo + hi) / 2;
      el.style.fontSize = `${mid}px`;
      if (fits()) lo = mid;
      else hi = mid;
    }
    el.style.fontSize = `${lo}px`;
  }

  // ---- static DOM ----------------------------------------------------------------------------

  const gridCats = [];
  const gridCells = []; // [cat][row]
  (function buildGrid() {
    const grid = $("grid");
    for (let c = 0; c < 6; c++) {
      const cell = document.createElement("div");
      cell.className = "cell cell-head";
      const p = document.createElement("p");
      p.className = "cell-cat";
      cell.appendChild(p);
      grid.appendChild(cell);
      gridCats.push({ box: cell, text: p });
      gridCells.push([]);
    }
    for (let r = 0; r < 5; r++) {
      for (let c = 0; c < 6; c++) {
        const cell = document.createElement("div");
        cell.className = "cell cell-val";
        grid.appendChild(cell);
        gridCells[c].push(cell);
      }
    }
  })();

  const podiums = {};
  (function buildPodiums() {
    for (const id of TEAMS) {
      const el = document.createElement("div");
      el.className = "podium";
      el.dataset.team = id; // team icon art hooks on this (art.gen.css)
      el.innerHTML =
        '<span class="podium-tag" hidden></span><div class="podium-light"></div>' +
        '<div class="podium-score"></div><div class="podium-name"><p></p></div>';
      $("podiums").appendChild(el);
      podiums[id] = {
        root: el,
        tag: el.querySelector(".podium-tag"),
        score: el.querySelector(".podium-score"),
        nameBox: el.querySelector(".podium-name"),
        name: el.querySelector(".podium-name p"),
      };
    }
  })();

  function makeClock(root) {
    root.innerHTML =
      '<span class="clock-label"></span><div class="clock-track"><div class="clock-fill"></div></div>' +
      '<span class="clock-num"></span>';
    return {
      root,
      label: root.querySelector(".clock-label"),
      fill: root.querySelector(".clock-fill"),
      num: root.querySelector(".clock-num"),
    };
  }
  const finalClock = makeClock($("final-clock"));

  // ---- views ---------------------------------------------------------------------------------

  const VIEWS = ["v-grid", "v-clue", "v-dd", "v-splash", "v-final-intro", "v-final-clue", "v-final-reveal", "v-standings"];
  const CLUE_PHASES = ["reading", "open", "answering", "revealed"];
  // Tiebreaker: category (intro screen), then the clue screen through to the outcome.
  const TB_CLUE_PHASES = ["tiebreak_reading", "tiebreak_open", "tiebreak_answering", "tiebreak_done"];
  const isTb = (s) => s.phase.startsWith("tiebreak_") && !!s.tiebreak;
  const tiedNames = (s) => s.tiebreak.tied.map((id) => nameOf(s, id)).join(" vs ");

  function viewFor(s) {
    if (splashText && performance.now() < splashUntil) return "v-splash";
    if (s.phase === "dd_wager") return "v-dd";
    if (CLUE_PHASES.includes(s.phase) && s.current) return "v-clue";
    if (s.phase === "final_wagers" || s.phase === "final_locked") return "v-final-intro";
    if (s.phase === "tiebreak_category" && s.tiebreak) return "v-final-intro";
    if (TB_CLUE_PHASES.includes(s.phase) && s.tiebreak) return "v-clue";
    if (s.phase === "final_answering") return "v-final-clue";
    if (s.phase === "final_reveal") return "v-final-reveal";
    if (s.phase === "final_standings") return "v-standings";
    return "v-grid";
  }

  function render() {
    const s = state;
    if (!s) return;
    const view = viewFor(s);
    for (const v of VIEWS) show($(v), v === view);

    const lightsOn = s.phase === "open" || s.phase === "tiebreak_open";
    $("light-l").classList.toggle("on", lightsOn);
    $("light-r").classList.toggle("on", lightsOn);

    renderPodiums(s);
    // The reveal camera only lives on the board: a pick, a splash, etc. cuts straight back to the
    // full board (no animation).
    if (view !== "v-grid" || s.phase !== "board") camReset();
    if (view === "v-grid") renderGrid(s);
    else if (view === "v-clue") (isTb(s) ? renderTbClue(s) : renderClue(s));
    else if (view === "v-dd") renderDD(s);
    else if (view === "v-splash") $("splash-text").textContent = splashText;
    else if (view === "v-final-intro") renderFinalIntro(s);
    else if (view === "v-final-clue") renderFinalClue(s);
    else if (view === "v-final-reveal") renderFinalReveal(s);
    else if (view === "v-standings") renderStandings(s);

    if (started) S.think(s.phase === "final_answering");
    renderJoinQr(s);
    renderTutorial(s);
    tickClocks();
  }

  // Join QR (host toggle; the hub clears it once a clue is picked). Display text = this page's host.
  $("join-url").textContent = `${location.host}/mad-xix/play`;
  function renderJoinQr(s) {
    const on = !!s.join_qr;
    const el = $("join-qr");
    el.classList.toggle("on", on);
    el.setAttribute("aria-hidden", on ? "false" : "true");
  }

  // Pregame tutorial (Z91-1068): the host toggles it before the first pick (the hub clears it at
  // the first category reveal or pick). state.tutorial = null | {early_lockout}. Off -> on starts
  // at slide 1 (also on page load; a reconnect with it still on keeps playing); while on, a local timer advances and loops, and
  // a new state only refreshes the live setting in the copy. Silent, so it runs under Tap to start.
  const TUT_SLIDES = [
    { id: "no-question", ms: 9000 },
    { id: "daily-double", ms: 9000 },
    { id: "wait", ms: 9000 },
    { id: "anyone", ms: 9000 },
  ];
  const tut = { on: false, index: 0, timer: null };
  const tutEl = $("tutorial");
  const tutSlides = TUT_SLIDES.map((d) => tutEl.querySelector(`.tut-slide[data-slide="${d.id}"]`));
  const tutDots = tutEl.querySelectorAll(".tut-dot");
  tutEl.querySelector(".tut-url").textContent = `${location.host}/mad-xix/play`;
  const formatSeconds = (x) => (x === 1 ? "1 second" : `${x} seconds`);

  function fitTutorial() {
    const el = tutSlides[tut.index];
    fit(el.querySelector(".tut-head-box"), el.querySelector(".tut-head"), 7.2, 3);
    fit(el.querySelector(".tut-sub-box"), el.querySelector(".tut-sub"), 3.4, 1.6);
  }

  function tutShow(i) {
    clearTimeout(tut.timer);
    tut.index = i;
    tutSlides.forEach((el, n) => el.classList.toggle("active", n === i));
    for (let n = 0; n < tutDots.length; n++) tutDots[n].classList.toggle("on", n === i);
    fitTutorial();
    tut.timer = setTimeout(() => tutShow((i + 1) % TUT_SLIDES.length), TUT_SLIDES[i].ms);
  }

  function renderTutorial(s) {
    const t = s.tutorial || null;
    const on = !!t;
    if (on) {
      const text = formatSeconds(Number(t.early_lockout));
      const lock = tutEl.querySelectorAll(".tut-lockout");
      for (let n = 0; n < lock.length; n++) lock[n].textContent = text;
    }
    if (on && !tut.on) tutShow(0);
    else if (!on && tut.on) {
      clearTimeout(tut.timer);
      // drop .active so the next run's first slide pops in again
      for (const el of tutSlides) el.classList.remove("active");
    } else if (on) fitTutorial(); // a setting change or a resize: re-fit (cached when unchanged)
    tut.on = on;
    tutEl.classList.toggle("on", on);
    tutEl.setAttribute("aria-hidden", on ? "false" : "true");
  }

  // Title last rendered per column: null = hidden (blank tile, category reveal), undefined = never
  // rendered. Hidden -> shown flips the title in; a first render or a reconnect never animates.
  const shownTitles = [];

  // ---- category reveal camera ----------------------------------------------------------------
  // Live reveals one at a time: the board zooms in on the newly revealed header tile (the first),
  // or slides across to it (the next ones), and only then does the title flip in with its whoosh.
  // After the sixth it holds for ZOOM_HOLD_MS, then zooms back out. "Reveal all" (a jump of more
  // than one) zooms out first (if zoomed) and flips the rest together. Anything else (first render,
  // reconnect, a count going down, a pick, a new round, reduced motion) cuts to the full board.
  const ZOOM_SCALE = 2.8; // header tile magnification (capped so the tile stays inside the frame)
  const ZOOM_IN_MS = 800;
  const SLIDE_MS = 700;
  const ZOOM_OUT_MS = 900;
  const ZOOM_HOLD_MS = 2000;
  const reduceMotion = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  const cam = {
    target: null, // header column the camera is on (or heading to); null = full board
    pending: [], // revealed columns waiting for the camera to arrive before they flip in
    moveTimer: null,
    holdTimer: null,
    round: null,
  };

  function camTransform(c) {
    const frame = $("v-grid");
    const box = gridCats[c].box;
    const W = frame.clientWidth;
    const H = frame.clientHeight;
    const w = box.offsetWidth;
    const h = box.offsetHeight;
    if (!W || !H || !w || !h) return "none";
    const k = Math.min(ZOOM_SCALE, (0.92 * W) / w, (0.8 * H) / h);
    const grid = $("grid");
    const clamp = (v, lo) => Math.min(0, Math.max(lo, v)); // never show past the board's edges
    const tx = clamp(W / 2 - k * (box.offsetLeft + w / 2), W - k * grid.offsetWidth);
    const ty = clamp(H / 2 - k * (box.offsetTop + h / 2), H - k * grid.offsetHeight);
    return `translate(${tx.toFixed(1)}px, ${ty.toFixed(1)}px) scale(${k.toFixed(4)})`;
  }

  function camApply(ms, ease) {
    const grid = $("grid");
    grid.style.transition = ms ? `transform ${ms}ms ${ease}` : "none";
    grid.style.transform = cam.target == null ? "" : camTransform(cam.target);
  }

  function flipIn(cols, whoosh) {
    for (const c of cols) {
      const text = gridCats[c].text;
      text.classList.remove("cat-wait", "cat-in");
      void text.offsetWidth; // restart the animation
      text.classList.add("cat-in");
    }
    // One whoosh per reveal, however many titles flipped in together ("Reveal all").
    if (cols.length && whoosh && started) S.whoosh();
  }

  // Move the camera to column `c` (null = full board) over `ms`, then flip `cols` in.
  function camMove(c, ms, ease, cols) {
    clearTimeout(cam.moveTimer);
    clearTimeout(cam.holdTimer);
    // A reveal arriving mid-move: whatever was still waiting flips now; the camera retargets from
    // where it is (the CSS transition picks up from the current transform).
    if (cam.pending.length) flipIn(cam.pending.splice(0), false);
    cam.pending = cols.slice();
    for (const col of cols) gridCats[col].text.classList.add("cat-wait");
    cam.target = c;
    $("v-grid").classList.add("zoomed");
    camApply(ms, ease);
    cam.moveTimer = setTimeout(() => {
      cam.moveTimer = null;
      flipIn(cam.pending.splice(0), true);
      if (c == null) $("v-grid").classList.remove("zoomed");
      else if (c === 5) cam.holdTimer = setTimeout(() => camMove(null, ZOOM_OUT_MS, "cubic-bezier(0.45, 0, 0.2, 1)", []), ZOOM_HOLD_MS);
    }, ms);
  }

  // Straight back to the full board, no animation; anything still waiting just shows.
  function camReset() {
    clearTimeout(cam.moveTimer);
    clearTimeout(cam.holdTimer);
    cam.moveTimer = cam.holdTimer = null;
    for (const c of cam.pending.splice(0)) gridCats[c].text.classList.remove("cat-wait");
    if (cam.target == null && !$("v-grid").classList.contains("zoomed")) return;
    cam.target = null;
    camApply(0);
    $("v-grid").classList.remove("zoomed");
  }

  function renderGrid(s) {
    const board = s.board;
    const titles = [];
    for (let c = 0; c < 6; c++) {
      const cat = board && board.categories[c];
      titles.push(cat ? cat.title : null);
    }
    const count = (list) => list.filter((t) => t != null).length;
    const firstRender = shownTitles.length < 6 || cam.round !== s.round;
    const before = firstRender ? null : count(shownTitles);
    const now = count(titles);
    const fresh = []; // columns going hidden -> shown in this render
    for (let c = 0; c < 6; c++) {
      if (shownTitles[c] === null && titles[c] != null) fresh.push(c);
      if (titles[c] == null) gridCats[c].text.classList.remove("cat-in", "cat-wait");
    }
    cam.round = s.round;

    const live = before != null && started && !(reduceMotion && reduceMotion.matches);
    if (!live || now < before) {
      // No camera: cut to the full board, titles flip in place as before.
      camReset();
      flipIn(fresh, true);
    } else if (fresh.length === 1 && now === before + 1) {
      // One more title: zoom in on it (from the full board) or slide over to it (already zoomed).
      const zoomed = cam.target != null || cam.moveTimer != null;
      if (zoomed) camMove(fresh[0], SLIDE_MS, "cubic-bezier(0.65, 0, 0.35, 1)", fresh);
      else camMove(fresh[0], ZOOM_IN_MS, "cubic-bezier(0.3, 0, 0.2, 1)", fresh);
    } else if (fresh.length) {
      // Reveal all: zoom back out first if zoomed, then the rest flip in together.
      if (cam.target != null) camMove(null, ZOOM_OUT_MS, "cubic-bezier(0.45, 0, 0.2, 1)", fresh);
      else {
        camReset();
        flipIn(fresh, true);
      }
    } else if (cam.target != null && !cam.moveTimer) {
      camApply(0); // re-render at rest (e.g. a resize): keep the camera on its tile
    }

    for (let c = 0; c < 6; c++) {
      const cat = board && board.categories[c];
      const text = gridCats[c].text;
      shownTitles[c] = titles[c];
      text.textContent = titles[c] || "";
      fit(gridCats[c].box, text, 2.6, 1);
      for (let r = 0; r < 5; r++) {
        const cell = cat && cat.cells[r];
        const el = gridCells[c][r];
        el.textContent = cell && cell.available ? money(cell.value) : "";
        el.classList.toggle("played", !(cell && cell.available));
      }
    }
  }

  function renderClue(s) {
    const cur = s.current;
    $("clue-cat").textContent = cur.category;
    $("clue-val").textContent = cur.daily_double
      ? `Daily Double${cur.wager != null ? " · " + money(cur.wager) : ""}`
      : money(cur.value);
    // A voided (thrown-out) clue: the TV says "Clue voided" and never shows its response (the public view
    // doesn't carry it).
    const thrownOut = s.phase === "revealed" && cur.outcome === "thrown_out";
    $("clue-text").textContent = thrownOut ? "Clue voided" : cur.clue || "";
    const revealed = s.phase === "revealed" && !thrownOut;
    // Give the response the room it needs once revealed: the clue gets a smaller budget. The
    // footer is settled first so fit() measures the clue box at its final size.
    $("v-clue").classList.toggle("revealed", revealed);
    show($("clue-band"), s.phase === "answering");
    show($("clue-reveal"), revealed);
    fit($("clue-box"), $("clue-text"), revealed ? 4.4 : 6.2, 1.6);
    if (revealed) {
      $("reveal-text").textContent = cur.response || "";
      fit($("reveal-box"), $("reveal-text"), 6, 2.2);
      const out = $("reveal-outcome");
      const amount = cur.daily_double ? cur.wager || 0 : cur.value;
      const who = cur.daily_double ? s.control : cur.buzzed_team;
      out.className = "outcome";
      if (cur.outcome === "correct" && who) {
        out.textContent = `${nameOf(s, who)} +${money(amount)}`;
        out.classList.add("good");
      } else if (cur.outcome === "wrong" && who) {
        out.textContent = `${nameOf(s, who)} −${money(amount)}`;
        out.classList.add("bad");
      } else {
        out.textContent = "Nobody got it";
      }
    }
  }

  // The tiebreaker on the clue screen: "<Team> wins!" or "Still tied" with the response at the end.
  function renderTbClue(s) {
    const tb = s.tiebreak;
    $("clue-cat").textContent = tb.category;
    $("clue-val").textContent = `Tiebreaker · ${tiedNames(s)}`;
    $("clue-text").textContent = tb.clue || "";
    const done = s.phase === "tiebreak_done";
    $("v-clue").classList.toggle("revealed", done);
    show($("clue-band"), s.phase === "tiebreak_answering");
    show($("clue-reveal"), done);
    fit($("clue-box"), $("clue-text"), done ? 4.4 : 6.2, 1.6);
    if (done) {
      $("reveal-text").textContent = tb.response || "";
      fit($("reveal-box"), $("reveal-text"), 6, 2.2);
      const out = $("reveal-outcome");
      out.className = "outcome tb";
      if (tb.outcome === "won" && tb.winner) {
        out.textContent = `${nameOf(s, tb.winner)} wins!`;
        out.classList.add("good");
      } else {
        out.textContent = "Still tied";
      }
    }
  }

  function renderDD(s) {
    const cur = s.current;
    const who = s.control ? nameOf(s, s.control) : "";
    $("dd-sub").textContent = [cur && cur.category, who && `${who} is wagering`]
      .filter(Boolean)
      .join(" · ");
  }

  function renderFinalIntro(s) {
    if (s.phase === "tiebreak_category") {
      $("fi-kicker").textContent = "Tiebreaker";
      $("fi-cat").textContent = s.tiebreak.category;
      fit($("fi-box"), $("fi-cat"), 8, 2.5);
      $("fi-sub").textContent = `${tiedNames(s)} · first correct response wins`;
      return;
    }
    const fin = s.final || {};
    $("fi-kicker").textContent = "Final Jeopardy";
    $("fi-cat").textContent = fin.category || "";
    fit($("fi-box"), $("fi-cat"), 8, 2.5);
    $("fi-sub").textContent = s.phase === "final_locked" ? "Wagers are locked" : "Teams, make your wagers";
  }

  function renderFinalClue(s) {
    const fin = s.final || {};
    $("fc-cat").textContent = fin.category || "";
    $("fc-text").textContent = fin.clue || "";
    fit($("fc-box"), $("fc-text"), 6.2, 1.8);
  }

  function renderFinalReveal(s) {
    const fin = s.final || { teams: {} };
    $("fr-cat").textContent = fin.category || "";
    $("fr-clue").textContent = fin.clue || "";
    fit($("fr-box"), $("fr-clue"), 3, 1.2);
    const order = fin.reveal_order && fin.reveal_order.length ? fin.reveal_order : fin.eligible || [];
    const ol = $("fr-rows");
    ol.textContent = "";
    if (!order.length) {
      const li = document.createElement("li");
      li.className = "fr-row";
      li.textContent = "No team played Final Jeopardy";
      ol.appendChild(li);
    }
    for (const id of order) {
      const t = (fin.teams || {})[id] || {};
      const li = document.createElement("li");
      li.className = "fr-row";
      if (fin.current_team === id) li.classList.add("current");
      if (t.correct === true) li.classList.add("good");
      if (t.correct === false) li.classList.add("bad");
      // Step 2 shows the ruling (mark) with the wager still hidden; step 3 shows the signed
      // wager (the podium score bumps at the same time).
      const wager = t.wager != null ? (t.correct === true ? "+" : t.correct === false ? "−" : "") + money(t.wager) : "";
      const cells = [
        ["fr-name", nameOf(s, id)],
        ["fr-resp", t.response != null ? t.response || "(no response)" : fin.current_team === id ? "…" : ""],
        ["fr-wager", wager],
        ["fr-mark", t.correct === true ? "Right" : t.correct === false ? "Wrong" : ""],
      ];
      for (const [cls, text] of cells) {
        const span = document.createElement("span");
        span.className = cls;
        span.textContent = text;
        if (cls === "fr-wager" || cls === "fr-mark") popIn(span, `${id}:${cls}`, text);
        li.appendChild(span);
      }
      ol.appendChild(li);
    }
  }

  // Pop a Final reveal cell in when it goes from blank to filled (never on first render).
  function popIn(span, key, text) {
    const now = performance.now();
    if (key in frSeen && !frSeen[key] && text) frPopAt[key] = now;
    else if (!text) delete frPopAt[key];
    frSeen[key] = text;
    const at = frPopAt[key];
    if (at != null && now - at < FR_POP_MS) {
      span.classList.add("pop");
      span.style.animationDelay = `${-(now - at)}ms`;
    }
  }

  function renderStandings(s) {
    const tb = s.tiebreak;
    const tbWinner = tb && tb.outcome === "won" ? tb.winner : null;
    // The tiebreaker winner goes first among the tied teams and is the only one marked.
    const ranked = [...s.teams].sort((a, b) => b.score - a.score || (b.id === tbWinner) - (a.id === tbWinner));
    const top = ranked.length ? ranked[0].score : 0;
    const ol = $("st-rows");
    ol.textContent = "";
    for (const t of ranked) {
      const li = document.createElement("li");
      const winner = tbWinner ? t.id === tbWinner : t.score === top;
      li.className = "st-row" + (winner ? " winner" : "");
      li.innerHTML = '<span class="st-name"></span><span class="st-score"></span>';
      li.querySelector(".st-name").textContent = t.name;
      li.querySelector(".st-score").textContent = money(t.score);
      ol.appendChild(li);
    }
    const resp = s.final && s.final.response;
    $("st-resp").textContent = resp ? `Final Jeopardy response: ${resp}` : "";
    let tbText = "";
    if (tbWinner) tbText = `${nameOf(s, tbWinner)} wins the tiebreaker!`;
    else if (tb && tb.outcome === "still_tied") tbText = "Tiebreaker: still tied";
    $("st-tb").textContent = tbText;
    show($("st-tb"), !!tbText);
  }

  // Courtesy hold seconds left (Z91-1065), counted down from receipt; a cached view can keep
  // `hold` with remaining 0.
  function holdLeft(s) {
    const h = s && s.hold;
    if (!h) return 0;
    return Math.max(0, h.remaining - (s.receivedAt ? (performance.now() - s.receivedAt) / 1000 : 0));
  }

  function podiumTag(s, id) {
    const cur = s.current;
    const fin = s.final;
    if (isTb(s)) {
      const tb = s.tiebreak;
      if (!tb.tied.includes(id)) return "";
      if (tb.winner === id) return "Winner!";
      if (tb.locked_teams.includes(id)) return "Locked out";
      if (tb.buzzed_team === id && s.phase === "tiebreak_answering") return tb.buzzed_player || "Buzzed in";
      return "Tiebreaker";
    }
    if (s.round === "final" && fin) {
      const t = fin.teams[id] || {};
      if (t.correct === true) return "Right";
      if (t.correct === false) return "Wrong";
      if (s.phase === "final_wagers") return t.wager_submitted ? "Wager in" : "Wagering";
      if (s.phase === "final_answering" && t.response_submitted) return "Response in";
      return "";
    }
    if (cur && CLUE_PHASES.concat("dd_wager").includes(s.phase)) {
      if (cur.daily_double) return s.control === id ? "Daily Double" : "";
      if (s.phase === "open" && s.hold && s.hold.team === id && holdLeft(s) > 0) return "Courtesy Hold";
      if (cur.locked_teams.includes(id)) return "Locked out";
      if (cur.buzzed_team === id && s.phase === "answering") return cur.buzzed_player || "Buzzed in";
      return "";
    }
    if (s.phase === "board" && s.control === id) return "Picks next";
    return "";
  }

  function podiumLit(s, id) {
    const cur = s.current;
    if (s.phase === "final_reveal") return s.final && s.final.current_team === id;
    if (isTb(s)) {
      const tb = s.tiebreak;
      return (s.phase === "tiebreak_answering" && tb.buzzed_team === id) || tb.winner === id;
    }
    if (!cur) return false;
    if (cur.daily_double) return ["dd_wager", "reading", "answering"].includes(s.phase) && s.control === id;
    return s.phase === "answering" && cur.buzzed_team === id;
  }

  // Control glow: the team that picks next, all through Single and Double (never in Final).
  function podiumControl(s, id) {
    return (s.round === "single" || s.round === "double") && s.control === id;
  }

  let holdTimer = null;
  function renderPodiums(s) {
    // Re-render when the courtesy hold ends so its tag clears even if no new state arrives.
    clearTimeout(holdTimer);
    const hl = s.phase === "open" ? holdLeft(s) : 0;
    if (hl > 0) holdTimer = setTimeout(() => renderPodiums(s), hl * 1000 + 30);
    for (const id of TEAMS) {
      const p = podiums[id];
      const t = teamOf(s, id);
      p.score.textContent = money(t.score);
      p.score.classList.toggle("neg", t.score < 0);
      if (shownScore[id] !== undefined && shownScore[id] !== t.score) {
        p.score.classList.remove("bump");
        void p.score.offsetWidth; // restart the animation
        p.score.classList.add("bump");
      }
      shownScore[id] = t.score;
      p.name.textContent = t.name;
      fit(p.nameBox, p.name, 2.4, 1);
      const tag = podiumTag(s, id);
      p.tag.textContent = tag;
      show(p.tag, !!tag);
      p.root.classList.toggle("lit", podiumLit(s, id));
      p.root.classList.toggle("control", podiumControl(s, id));
      const tb = isTb(s) ? s.tiebreak : null;
      const locked = tb
        ? s.phase !== "tiebreak_done" && (!tb.tied.includes(id) || tb.locked_teams.includes(id))
        : !!(s.current && s.current.locked_teams.includes(id) && CLUE_PHASES.includes(s.phase));
      p.root.classList.toggle("dim", locked);
    }
  }

  // ---- clocks (every frame; server-time-corrected via MadXix.timeLeft) -----------------------

  function setClock(clock, label, kind, left, total, up) {
    clock.root.dataset.kind = up ? "up" : kind;
    clock.label.textContent = up ? "Time's up" : label;
    const frac = up || !total ? 0 : Math.min(1, left / total);
    clock.fill.style.transform = `scaleX(${frac})`;
    clock.num.textContent = up ? "0" : String(Math.ceil(left));
  }

  // The answering band (clue screen): team colour, team + player name, big countdown + draining
  // bar; "Time's up" once the answer clock has run out. Runs every frame, so DOM writes only on
  // change.
  const band = {
    root: $("clue-band"),
    teamBox: $("band-team-box"),
    team: $("band-team"),
    player: $("band-player"),
    fill: $("band-fill"),
    num: $("band-num"),
  };
  const setText = (el, text) => {
    if (el.textContent !== text) el.textContent = text;
  };
  function setBand(s, teamId, player, t, left) {
    const up = !!s.times_up;
    const running = !up && t && t.kind === "answer";
    if (band.root.dataset.team !== (teamId || "")) band.root.dataset.team = teamId || "";
    band.root.classList.toggle("up", up);
    band.root.classList.toggle("low", !!running && left <= 3);
    setText(band.team, teamId ? nameOf(s, teamId) : "");
    setText(band.player, player || "");
    show(band.player, !!player);
    fit(band.teamBox, band.team, 4.6, 2);
    const frac = running && t.duration ? Math.min(1, left / t.duration) : 0;
    band.fill.style.transform = `scaleX(${frac})`;
    setText(band.num, running ? String(Math.ceil(left)) : up ? "0" : "");
  }

  // Side lights: lit while buzzers are open, the fill draining top-down with the buzz window
  // (full when it opens, or reopens after a Wrong; empty at 0). Off → reset to full, unlit.
  const lightFills = [$("light-l"), $("light-r")].map((el) => el.firstElementChild);
  let lightScale = "";
  function setLights(s, t, left) {
    const open = s.phase === "open" || s.phase === "tiebreak_open";
    const frac = open && t && t.kind === "buzz_window" && t.duration ? Math.min(1, left / t.duration) : 1;
    const scale = `scaleY(${frac.toFixed(3)})`;
    if (scale === lightScale) return;
    lightScale = scale;
    for (const f of lightFills) f.style.transform = scale;
  }

  function tickClocks() {
    const s = state;
    if (!s) return;
    const t = s.timer;
    const left = MadXix.timeLeft(s);
    setLights(s, t, left);
    if (s.phase === "answering" && s.current) {
      const dd = s.current.daily_double;
      setBand(s, dd ? s.control : s.current.buzzed_team, dd ? null : s.current.buzzed_player, t, left);
    }
    if (s.phase === "tiebreak_answering" && s.tiebreak) {
      setBand(s, s.tiebreak.buzzed_team, s.tiebreak.buzzed_player, t, left);
    }
    if (s.phase === "final_answering") {
      if (t && t.kind === "final") setClock(finalClock, "Final answers", "final", left, t.duration, false);
      else setClock(finalClock, "Final answers", "final", 0, 0, true);
    }
  }

  function frame() {
    tickClocks();
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  // ---- buzz-in wash -------------------------------------------------------------------------
  // A team won the buzz: a full-stage sweep in its colour, the team name sliding in from the
  // right in big block letters, then gone again (WASH_MS in all; the clue is never hidden longer).

  const WASH_MS = 1350;
  let washTimer = null;
  function wash(s, teamId, player) {
    const el = $("buzz-wash");
    el.dataset.team = teamId;
    $("wash-team").textContent = nameOf(s, teamId);
    $("wash-player").textContent = player || "";
    show($("wash-player"), !!player);
    el.classList.remove("go");
    show(el, true);
    fit($("wash-team-box"), $("wash-team"), 17, 4);
    void el.offsetWidth; // restart the animation
    el.classList.add("go");
    clearTimeout(washTimer);
    washTimer = setTimeout(() => {
      el.classList.remove("go");
      show(el, false);
    }, WASH_MS);
  }

  // Anton may arrive after the first fit(): re-fit the block-letter names once it has loaded.
  if (document.fonts && document.fonts.load) {
    document.fonts.load("1em Anton").then(() => {
      for (const id of ["wash-team", "band-team"]) delete $(id).dataset.fit;
      for (const el of tutEl.querySelectorAll(".tut-head")) delete el.dataset.fit;
      render();
    }, () => {});
  }

  // ---- transitions → sounds + splashes -------------------------------------------------------

  function splash(text, ms, kind) {
    splashText = text;
    $("v-splash").dataset.kind = kind; // splash art hooks on this (art.gen.css)
    splashUntil = performance.now() + ms;
    clearTimeout(splashTimer);
    splashTimer = setTimeout(() => {
      splashText = "";
      render();
    }, ms + 20);
  }

  function transitions(p, s) {
    if (p.round !== s.round) {
      if (s.round === "double") splash("Double Jeopardy!", 3000, "double");
      else if (s.round === "final") splash("Final Jeopardy!", 3000, "final");
    }
    if (s.phase === "tiebreak_category" && p.phase !== "tiebreak_category") splash("Tiebreaker!", 2500, "tiebreaker");
    if (!started) return;
    if (s.tiebreak && s.phase.startsWith("tiebreak_")) {
      const pt = p.tiebreak;
      const st = s.tiebreak;
      if (s.phase === "tiebreak_answering" && st.buzzed_team && (p.phase !== "tiebreak_answering" || !pt || pt.buzzed_team !== st.buzzed_team)) {
        S.buzz();
        wash(s, st.buzzed_team, st.buzzed_player);
      }
      const tbWrong = pt && st.locked_teams.length > pt.locked_teams.length;
      if (tbWrong) S.wrong();
      // Buzzers (re)open: after the wrong sting when a Wrong reopened them.
      if (s.phase === "tiebreak_open" && p.phase !== "tiebreak_open") S.buzzersOpen(tbWrong ? 0.5 : 0);
      // Tiebreaker won: the Right sting, then the winner fanfare right after it.
      if (st.outcome === "won" && !(pt && pt.outcome === "won")) {
        S.right();
        S.fanfare(0.45);
      }
      const windowUp = p.phase === "tiebreak_open" && s.phase === "tiebreak_done" && st.outcome === "still_tied" && pt && st.locked_teams.length === pt.locked_teams.length;
      if ((s.times_up && !p.times_up) || windowUp) S.timesUp();
      return;
    }
    const pc = p.current;
    const sc = s.current;
    if (s.phase === "dd_wager" && p.phase !== "dd_wager") S.dailyDouble();
    if (
      s.phase === "answering" &&
      sc &&
      !sc.daily_double &&
      sc.buzzed_team &&
      (p.phase !== "answering" || !pc || pc.buzzed_team !== sc.buzzed_team)
    ) {
      S.buzz();
      wash(s, sc.buzzed_team, sc.buzzed_player);
    }
    // Wrong: a regular clue's locked_teams grew (same clue), or a Daily Double became "wrong".
    // When the last team's wrong also ends the clue, this is still the only sound.
    const sameClue = pc && sc && pc.round === sc.round && pc.cat === sc.cat && pc.row === sc.row;
    const wrong =
      sameClue &&
      sc.outcome !== "thrown_out" &&
      (sc.daily_double
        ? sc.outcome === "wrong" && pc.outcome !== "wrong"
        : sc.locked_teams.length > pc.locked_teams.length);
    if (wrong) S.wrong();
    // Right: the same clue (regular or Daily Double) just became "correct".
    if (sameClue && sc.outcome === "correct" && pc.outcome !== "correct") S.right();
    // Buzzers open (from reading, or reopened): after the wrong sting when a Wrong reopened them.
    if (s.phase === "open" && p.phase !== "open") S.buzzersOpen(wrong ? 0.5 : 0);
    // Winner fanfare on reaching the standings, but not coming back from a tiebreaker (its
    // winner was already celebrated; a cancelled/still-tied one has nothing to celebrate).
    if (s.phase === "final_standings" && p.phase !== "final_standings" && !p.phase.startsWith("tiebreak_")) {
      S.fanfare();
    }
    const answerUp = s.times_up && !p.times_up;
    const buzzWindowUp = p.phase === "open" && s.phase === "revealed" && sc && sc.outcome === "dead";
    const finalUp = p.phase === "final_answering" && s.phase === "final_reveal";
    if (answerUp || buzzWindowUp || finalUp) S.timesUp();
  }

  // ---- start screen: audio unlock + wake lock ------------------------------------------------

  let wakeLock = null;
  async function requestWakeLock() {
    if (!("wakeLock" in navigator)) return false;
    if (wakeLock) return true;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => (wakeLock = null));
      return true;
    } catch (_) {
      return false;
    }
  }

  function enterFullscreen() {
    const el = document.documentElement;
    const fn = el.requestFullscreen || el.webkitRequestFullscreen;
    if (!fn) return;
    try {
      const r = fn.call(el);
      if (r && r.catch) r.catch(() => {});
    } catch (_) {
      /* not allowed here: fine */
    }
  }

  $("start").addEventListener("click", async () => {
    started = true;
    const audio = S.unlock();
    show($("start"), false);
    enterFullscreen();
    render();
    const awake = await requestWakeLock();
    const notes = [];
    if (!audio) notes.push("sound isn't available in this browser");
    if (!awake) notes.push("keep-awake isn't available — set Auto-Lock to Never");
    if (notes.length) toast(notes.join(" · "));
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || !started) return;
    S.resume();
    requestWakeLock();
  });

  window.addEventListener("resize", render);

  // ---- connection ----------------------------------------------------------------------------

  MadXix.connect(() => ({ type: "hello", role: "board" }), {
    onStatus: (up) => show($("conn"), !up),
    onState: (s) => {
      const p = state;
      state = s;
      if (p) transitions(p, s);
      render();
    },
  });
})();
