// MAD XIX Solitaire (/mad-xix/solo; Z91-1055): one player, self-graded, on a phone. Talks to the
// solo HTTP API (mad_xix/solo_api.py) and renders SoloRun.view() (mad_xix/solo.py). The server
// owns every rule and timer: timers are deadlines, this page only counts them down locally and,
// when one hits zero, re-GETs the run so the server settles it. Responses arrive only once
// revealed. ES2018 only (no ?. / ?? / optional catch binding): old iPhones/iPads must run it.
//
// Screens: sign-in gate -> game list (Resume / New run / past runs) -> run (#run=<id> in the
// URL, so a reload resumes) -> results. Sounds fire on transitions, never on the first view
// after a load/resume, and only after a tap has unlocked audio.
(function () {
  "use strict";

  var API = "/mad-xix/solo/api";
  var ROUND_NAMES = { single: "Jeopardy! round", double: "Double Jeopardy!", final: "Final Jeopardy!" };
  var ROUND_SHORT = { single: "Jeopardy!", double: "Double J!", final: "Final J!" };
  var NUM_CATEGORIES = 6;
  var SETTINGS = [
    { key: "reading_speed", label: "Reading speed", unit: "chars/s", hint: "Faster = buzzers open sooner" },
    { key: "buzz_window", label: "Buzz window", unit: "s", hint: "No buzz in time = no change" },
    { key: "answer", label: "Answer clock", unit: "s", hint: "Starts when you buzz" },
    { key: "early_lockout", label: "Early-buzz lockout", unit: "s", hint: "Penalty for buzzing early" },
    { key: "final", label: "Final clock", unit: "s", hint: "Final Jeopardy! think time" },
  ];

  var $ = function (id) {
    return document.getElementById(id);
  };

  var me = null; // /mad-xix/auth/me
  var games = null; // last /games list
  var run = null; // run record {id, game_id, game_name, status, ...}
  var view = null; // newest run view (stamped with receivedAt)
  var prevTitles = null; // revealed-title flags of the last render, for the flip-in
  var started = false; // a tap has unlocked audio this page load
  var busy = false; // an action is in flight
  var reqSeq = 0; // request counter: an older response never overwrites a newer one
  var appliedSeq = 0;
  var settleFor = null; // deadline we've already re-fetched for
  var settleAt = 0;
  var kpDigits = "";
  var kpFor = null;
  var settings = null; // {settings, limits}
  var confirmAction = null;
  var toastTimer = null;
  var flashTimer = null;
  var wakeLock = null;
  var lastBuzzAt = 0; // performance.now() of the last buzzer press
  var skippedKey = null; // clue we skipped (its reveal plays no time's-up sting)
  var SKIP_GUARD_MS = 600; // a Skip tap this soon after a buzzer press is ignored

  // ---- small helpers -----------------------------------------------------------------------

  function money(n) {
    return (n < 0 ? "−$" : "$") + Math.abs(n).toLocaleString("en-US");
  }

  function show(el, on, display) {
    if (display === undefined) display = "flex";
    el.classList.toggle("hidden", !on);
    if (display) el.classList.toggle(display, on);
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function button(label, cls, onClick) {
    var b = el("button", "host-btn " + cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function toast(text, ms) {
    var t = $("toast");
    t.textContent = text;
    show(t, !!text, null);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      show(t, false, null);
    }, ms || 4000);
  }

  function ask(title, body, yesLabel, action) {
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = body;
    $("confirm-yes").textContent = yesLabel;
    confirmAction = action;
    show($("confirm"), true, null);
  }

  function shortDate(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  }

  function flash(kind, text, ms) {
    var f = $("flash");
    f.dataset.kind = kind;
    $("flash-text").textContent = text;
    f.hidden = false;
    f.classList.remove("go");
    f.style.animationDuration = (ms || 550) + "ms";
    $("flash-text").style.animationDuration = (ms || 550) + "ms";
    void f.offsetWidth; // restart the animation
    f.classList.add("go");
    clearTimeout(flashTimer);
    flashTimer = setTimeout(function () {
      f.hidden = true;
      f.classList.remove("go");
    }, (ms || 550) + 50);
  }

  // Seconds until an absolute server time, counted down locally from when the view arrived.
  function until(t) {
    if (!view || t == null) return 0;
    var elapsed = (performance.now() - view.receivedAt) / 1000;
    return Math.max(0, t - view.server_time - elapsed);
  }

  function timerLeft() {
    return view && view.timer ? until(view.timer.deadline) : 0;
  }

  function lockLeft() {
    return view && view.buzz_locked_until != null ? until(view.buzz_locked_until) : 0;
  }

  // ---- audio, wake lock ----------------------------------------------------------------------

  function unlock() {
    started = true;
    try {
      MadXixSound.unlock();
      MadXixPhoneSound.unlock();
    } catch (e) {
      /* no audio: everything stays visual */
    }
    keepAwake();
  }

  function keepAwake() {
    if (!started || wakeLock || !navigator.wakeLock || document.visibilityState !== "visible") return;
    navigator.wakeLock
      .request("screen")
      .then(function (lock) {
        wakeLock = lock;
        lock.addEventListener("release", function () {
          wakeLock = null;
        });
      })
      .catch(function () {});
  }

  function sound(name, arg) {
    if (!started) return;
    try {
      if (name === "early" || name === "miss") MadXixPhoneSound[name]();
      else MadXixSound[name](arg);
    } catch (e) {
      /* ignore */
    }
  }

  // ---- HTTP --------------------------------------------------------------------------------

  // Resolves {status, body}; 401/403 drop to the gate (and resolve with handled: true).
  // `keepalive`: the page may be going away (a rating saved on visibilitychange).
  function api(method, path, body, keepalive) {
    var opts = { method: method, cache: "no-store", credentials: "same-origin", headers: {} };
    if (keepalive) opts.keepalive = true;
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(API + path, opts).then(function (r) {
      if (window.MadXix && MadXix.checkVersion) MadXix.checkVersion(r.headers.get("X-MadXix-Client"));
      return r
        .json()
        .catch(function () {
          return {};
        })
        .then(function (j) {
          if (r.status === 401) {
            gate("signed_out", "Your session ended. Sign in again to play solo.");
            return { status: r.status, body: j, handled: true };
          }
          if (r.status === 403 && j.error === "not authorized") {
            gate("not_host", "Not authorized. Solo play is limited to the host's account for now.");
            return { status: r.status, body: j, handled: true };
          }
          return { status: r.status, body: j };
        });
    });
  }

  function netError() {
    toast("Couldn't reach the server. Check the connection and try again.");
  }

  // ---- routing -----------------------------------------------------------------------------

  function routeRunId() {
    var m = /^#run=(\d+)$/.exec(location.hash);
    return m ? Number(m[1]) : null;
  }

  function goList() {
    if (location.hash) history.pushState(null, "", location.pathname);
    route();
  }

  function goRun(id) {
    location.hash = "run=" + id; // hashchange -> route()
  }

  function route() {
    var id = routeRunId();
    closeSheets();
    if (id == null || !run || run.id !== id) syncRater(null); // quit / another run: save the rating
    if (id == null) {
      MadXix.applyTheme({});
      run = null;
      view = null;
      sound("think", false);
      lights(false);
      showScreen("list");
      loadGames();
      return;
    }
    if (!run || run.id !== id) {
      run = null;
      view = null;
      prevTitles = null;
    }
    showScreen("app");
    if (!started) show($("start"), true);
    loadRun(id);
  }

  function showScreen(name) {
    show($("gate"), name === "gate");
    show($("list"), name === "list");
    show($("app"), name === "app");
  }

  function gate(kind, text) {
    showScreen("gate");
    show($("start"), false);
    lights(false);
    $("gate-msg").textContent = text;
    show($("gate-signin"), kind === "signed_out", null);
    show($("gate-signout"), kind === "not_host", null);
    $("gate-who").textContent = me && me.signed_in ? "Signed in as " + (me.name || me.email || me.user_id) : "";
  }

  // ---- game list ---------------------------------------------------------------------------

  function loadGames() {
    return api("GET", "/games")
      .then(function (res) {
        if (res.handled) return;
        if (res.status !== 200) return toast(res.body.error || "Couldn't load the games.");
        games = res.body.games || [];
        renderList();
        if (view && view.phase === "finished") renderHistory();
      })
      .catch(netError);
  }

  var PROBLEMS_SHOWN = 3;

  // A not-ready game's problem lines (from Game.validate()): the first few, then a tap toggle
  // for the rest. textContent only: the lines quote authored text.
  function problemList(problems) {
    var box = el("div", "flex flex-col gap-1");
    var list = el("ul", "flex flex-col gap-0.5 text-xs leading-snug text-white/60");
    box.append(list);
    var extra = [];
    problems.forEach(function (p, i) {
      var li = el("li", "break-words", "· " + p);
      if (i >= PROBLEMS_SHOWN) {
        li.classList.add("hidden");
        extra.push(li);
      }
      list.append(li);
    });
    if (extra.length) {
      var open = false;
      var label = "Show all " + problems.length + " problems";
      var more = el("button", "self-start text-xs font-semibold text-white/80 underline", label);
      more.type = "button";
      more.setAttribute("aria-expanded", "false");
      more.addEventListener("click", function () {
        open = !open;
        extra.forEach(function (li) {
          li.classList.toggle("hidden", !open);
        });
        more.textContent = open ? "Show fewer" : label;
        more.setAttribute("aria-expanded", open ? "true" : "false");
      });
      box.append(more);
    }
    return box;
  }

  function renderList() {
    var box = $("games");
    clear(box);
    show($("list-empty"), !games.length, null);
    games.forEach(function (g) {
      var card = el("article", "tile flex flex-col gap-2 rounded-2xl p-4");
      card.append(el("p", "font-display text-2xl uppercase leading-tight text-white", g.name));
      var sub;
      if (!g.ready) sub = "Not ready · fix it in Claude with the MAD XIX Clue Editor connector";
      else if (g.active_run) sub = "In progress · " + money(g.active_run.score) + " · saved " + shortDate(g.active_run.updated_at);
      else if (g.finished.length) sub = "Played " + g.finished.length + "×";
      else sub = "Not played yet";
      card.append(el("p", "text-sm text-white/70", sub));
      if (!g.ready) card.append(problemList(g.problems || []));
      var row = el("div", "grid grid-cols-2 gap-2");
      if (g.active_run) {
        var resume = button("Resume", "host-btn-primary py-3 text-lg", function () {
          unlock();
          goRun(g.active_run.id);
        });
        resume.disabled = !g.ready;
        row.append(resume);
      }
      var fresh = button("New run", (g.active_run ? "host-btn-dark" : "host-btn-primary") + " py-3 text-lg", function () {
        unlock();
        if (g.active_run) {
          ask(
            "Start over?",
            "Your unfinished run of " + g.name + " (" + money(g.active_run.score) + ") will be abandoned.",
            "New run",
            function () {
              newRun(g, true);
            }
          );
        } else newRun(g, false);
      });
      fresh.disabled = !g.ready;
      if (!g.active_run) fresh.classList.add("col-span-2");
      row.append(fresh);
      card.append(row);
      if (g.finished.length) {
        // past runs open on their results screen, where their clues can be rated
        var past = el("div", "flex flex-wrap items-center gap-1.5 text-xs text-white/60");
        past.append(el("span", "", "Past (tap to rate):"));
        g.finished.slice(0, 6).forEach(function (r) {
          var chip = el("button", "host-chip solo-past text-white", shortDate(r.finished_at) + " " + money(r.score));
          chip.type = "button";
          chip.addEventListener("click", function () {
            unlock();
            goRun(r.id);
          });
          past.append(chip);
        });
        if (g.finished.length > 6) past.append(el("span", "", "…"));
        card.append(past);
      }
      box.append(card);
    });
  }

  function newRun(g, replace) {
    api("POST", "/runs", { game_id: g.id, replace: replace })
      .then(function (res) {
        if (res.handled) return;
        if (res.status === 201) {
          run = res.body.run;
          setView(res.body.view, ++reqSeq, true);
          goRun(run.id);
          return;
        }
        if (res.status === 409 && res.body.active_run) {
          var a = res.body.active_run;
          ask(
            "Start over?",
            "You already have an unfinished run of " + g.name + " (" + money(a.score) + "). Starting a new one abandons it.",
            "New run",
            function () {
              newRun(g, true);
            }
          );
          return;
        }
        toast(res.body.error || "Couldn't start a run.");
        loadGames();
      })
      .catch(netError);
  }

  // ---- run: load / act -----------------------------------------------------------------------

  // `quiet`: a resume (back from the background), so no transition sounds.
  function loadRun(id, quiet) {
    var seq = ++reqSeq;
    return api("GET", "/runs/" + id)
      .then(function (res) {
        if (res.handled) return;
        if (res.status !== 200) {
          toast(res.body.error === "no such run" ? "That run doesn't exist any more." : res.body.error || "Couldn't load the run.");
          goList();
          return;
        }
        if (res.body.run.status === "abandoned") {
          toast("That run was abandoned. Start a new one from the list.");
          goList();
          return;
        }
        run = res.body.run;
        setView(res.body.view, seq, !!quiet);
      })
      .catch(netError);
  }

  function act(type, args) {
    if (!run || busy) return;
    busy = true;
    var body = { type: type };
    Object.keys(args || {}).forEach(function (k) {
      body[k] = args[k];
    });
    var seq = ++reqSeq;
    api("POST", "/runs/" + run.id + "/action", body)
      .then(function (res) {
        busy = false;
        if (res.handled) return;
        var b = res.body;
        if (res.status === 200) {
          run = b.run;
          setView(b.view, seq, false);
          if (b.buzz) onBuzz(b.buzz);
          return;
        }
        if (res.status === 400 && b.view) {
          if (b.run) run = b.run;
          setView(b.view, seq, false);
          toast(b.error || "Not allowed right now.");
          return;
        }
        if (res.status === 409) {
          if (type === "undo") {
            toast("You've started a newer run of this game, so this finished one can't be reopened.", 5000);
          } else {
            toast(b.error || "That run can't be changed any more.");
            goList();
          }
          return;
        }
        toast(b.error || "Something went wrong.");
      })
      .catch(function () {
        busy = false;
        netError();
      });
  }

  function onBuzz(result) {
    if (result === "won") {
      sound("buzz");
      flash("won", "You're in!");
    } else if (result === "early") {
      sound("early");
      flash("early", "Too early!");
    } else if (result === "locked_out") {
      sound("miss");
    } else if (result === "too_late") {
      sound("miss");
      flash("miss", "Too late");
    }
  }

  // Apply a view (newest request wins). `fresh` = a brand-new run: no transition sounds either.
  function setView(v, seq, fresh) {
    if (seq < appliedSeq) return;
    appliedSeq = seq;
    var prev = view;
    v.receivedAt = performance.now();
    view = v;
    MadXix.applyTheme(v.theme);
    if (prev && !fresh) transitions(prev, v);
    render();
  }

  // ---- transitions -> sounds -----------------------------------------------------------------

  function revealedCount(v) {
    if (!v.board) return 0;
    return v.board.categories.filter(function (c) {
      return c.title != null;
    }).length;
  }

  function curKey(v) {
    var c = v.current;
    return c ? c.round + ":" + c.category + ":" + c.row : null;
  }

  function transitions(p, v) {
    if (p.round === v.round && revealedCount(v) > revealedCount(p)) sound("whoosh");
    if (p.phase === "reading" && v.phase === "open") sound("buzzersOpen");
    if (v.phase === "dd_wager" && p.phase !== "dd_wager") {
      sound("dailyDouble");
      flash("won", "Daily Double!", 1600);
    }
    var answering = { answering: 1, dd_answering: 1, final_answering: 1 };
    if (answering[v.phase] && p.phase === v.phase && !p.times_up && v.times_up) sound("timesUp");
    // A skip ends the clue on purpose: no time's-up sting for it.
    if (p.phase === "open" && v.phase === "revealed" && v.current && v.current.outcome === "unanswered" && curKey(v) !== skippedKey) sound("timesUp");
    var graded = null;
    if (v.current && p.current && curKey(v) === curKey(p) && p.current.outcome == null && v.current.outcome != null && v.current.outcome !== "unanswered") {
      graded = v.current.outcome;
    }
    if (v.final && p.final && p.final.outcome == null && v.final.outcome != null) graded = v.final.outcome;
    if (graded) sound(graded === "correct" ? "right" : "wrong");
    if (v.phase === "finished" && p.phase !== "finished") sound("fanfare", 1.2);
  }

  // ---- rendering ---------------------------------------------------------------------------

  function render() {
    if (!view || !run) return;
    var v = view;
    var ph = v.phase;
    syncRater(v); // first: leaving a clue saves its rating before anything reloads
    $("round-label").textContent = (run.game_name ? run.game_name + " · " : "") + (ROUND_SHORT[v.round] || "");
    $("score").textContent = money(v.score);
    show($("undo"), !!v.can_undo, null);
    $("quit").textContent = ph === "finished" ? "Games" : "Quit";

    var onBoard = ph === "reveal" || ph === "board";
    show($("grid"), onBoard, null);
    if (onBoard) renderGrid(v);
    else prevTitles = null;
    show($("reveal"), !!v.reveal);
    if (v.reveal) renderReveal(v.reveal);

    var cardOn = !!v.current || (v.final && ph !== "finished");
    show($("clue"), cardOn);
    if (v.current) renderClue(v.current);
    else if (v.final && ph !== "finished") renderFinalCard(v.final);

    var kp = ph === "dd_wager" || ph === "final_wager";
    show($("keypad"), kp);
    show($("results"), ph === "finished");
    if (ph === "finished") renderResults(v);

    sound("think", ph === "final_answering" && !v.times_up);
    renderText(v);
    renderActions(v);
    tick();
  }

  function renderText(v) {
    var ph = v.phase;
    var head = "";
    var sub = "";
    var cur = v.current;
    if (ph === "reveal") {
      head = ROUND_NAMES[v.round];
      sub = "Reveal the categories: " + revealedCount(v) + " of " + NUM_CATEGORIES + " shown";
    } else if (ph === "board") {
      var left = 0;
      v.board.categories.forEach(function (c) {
        c.cells.forEach(function (cell) {
          if (!cell.played) left++;
        });
      });
      head = "Pick a clue";
      sub = left + " clue" + (left === 1 ? "" : "s") + " left in this round";
    } else if (ph === "reading") {
      head = "Read along…";
      sub = "Buzz once it's read. Too early locks you out for a moment.";
    } else if (ph === "open") {
      head = "Buzz in!";
      sub = "Not sure? Skip or let the clock run out: no change to your score.";
    } else if (ph === "answering" || ph === "dd_answering") {
      head = v.times_up ? "Time's up" : "Say your response";
      sub = "Out loud, then reveal it and grade yourself.";
    } else if (ph === "dd_wager") {
      head = "Daily Double!";
      sub = cur ? cur.category_title + " · your score " + money(v.score) : "";
    } else if (ph === "revealed" && cur) {
      var amount = cur.daily_double && cur.wager != null ? cur.wager : cur.value;
      if (cur.outcome == null) {
        head = "Were you right?";
        sub = "Be honest: Right +" + money(amount) + ", Wrong −" + money(amount) + ".";
      } else if (cur.outcome === "correct") {
        head = "Right! +" + money(amount);
      } else if (cur.outcome === "wrong") {
        head = "Wrong · −" + money(amount);
      } else {
        head = "No buzz";
        sub = "No change to your score.";
      }
    } else if (ph === "final_wager") {
      head = "Final Jeopardy!";
      sub = v.wager && v.wager.max === 0 ? "At " + money(v.score) + " the only wager is $0." : "Your score " + money(v.score) + ". Wager on the category.";
    } else if (ph === "final_answering") {
      head = v.times_up ? "Time's up" : "Final Jeopardy!";
      sub = "Wager " + money(v.final.wager || 0) + ". Say your response, then reveal it.";
    } else if (ph === "final_revealed") {
      head = "Were you right?";
      sub = "Right +" + money(v.final.wager || 0) + ", Wrong −" + money(v.final.wager || 0) + ".";
    } else if (ph === "finished") {
      head = "Game over";
      sub = run.game_name || "";
    }
    $("headline").textContent = head;
    $("subline").textContent = sub;
    var headEl = $("headline");
    headEl.classList.toggle("solo-good", ph === "revealed" && !!cur && cur.outcome === "correct");
    headEl.classList.toggle("solo-bad", ph === "revealed" && !!cur && cur.outcome === "wrong");
  }

  function renderGrid(v) {
    var g = $("grid");
    clear(g);
    var board = v.board;
    var wait = v.phase === "reveal";
    var titles = board.categories.map(function (c) {
      return c.title != null;
    });
    board.categories.forEach(function (cat, ci) {
      var title = cat.title || "";
      var words = title.split(/\s+/);
      var longest = Math.max.apply(
        null,
        [1].concat(
          words.map(function (w) {
            return w.length;
          })
        )
      );
      var c = el("div", "host-cat", title);
      c.style.fontSize = Math.min(0.62, 5.4 / Math.max(longest + 1, 9), words.length > 5 ? 0.5 : 1) + "rem";
      if (prevTitles && titles[ci] && !prevTitles[ci]) c.classList.add("solo-cat-in");
      g.append(c);
    });
    prevTitles = titles;
    for (var row = 0; row < 5; row++) {
      board.categories.forEach(function (cat, ci) {
        var cell = cat.cells[row];
        var r = row;
        var b = el("button", "host-cell" + (cell.value >= 1000 ? " big" : "") + (wait ? " solo-wait" : ""), money(cell.value));
        b.type = "button";
        b.disabled = cell.played;
        b.setAttribute("aria-label", (cat.title || "Category " + (ci + 1)) + " for " + money(cell.value));
        b.addEventListener("click", function () {
          if (view.phase === "reveal") return toast("Reveal all six categories first.", 2000);
          act("pick", { round: board.round, category: ci, row: r });
        });
        g.append(b);
      });
    }
  }

  function renderReveal(rv) {
    show($("reveal-last"), rv.last != null);
    $("reveal-last-title").textContent = rv.last_title || "";
    var intro = $("reveal-intro");
    intro.textContent = rv.intro || "(no intro line)";
    intro.classList.toggle("text-white/50", !rv.intro);
    intro.classList.toggle("text-jeopardy-gold", !!rv.intro);
    $("reveal-next").textContent =
      rv.next != null ? "Next: category " + (rv.next + 1) + " of " + NUM_CATEGORIES : "All six are up. Pick any clue.";
  }

  function renderClue(cur) {
    var tag = cur.category_title + " · " + money(cur.value);
    if (cur.daily_double) tag = cur.category_title + " · Daily Double" + (cur.wager != null ? " · wager " + money(cur.wager) : "");
    $("clue-tag").textContent = tag;
    $("clue-text").textContent = cur.clue == null ? "The clue comes after your wager." : cur.clue;
    $("clue-text").classList.toggle("text-white/50", cur.clue == null);
    showAnswer(cur.revealed ? cur.response : null, cur.note);
  }

  function renderFinalCard(fin) {
    $("clue-tag").textContent = "Final Jeopardy! · " + fin.category;
    $("clue-text").textContent = fin.clue == null ? "Category: " + fin.category + ". The clue comes after your wager." : fin.clue;
    $("clue-text").classList.toggle("text-white/50", fin.clue == null);
    showAnswer(fin.response, fin.note);
  }

  function showAnswer(response, note) {
    var on = response != null;
    show($("clue-answer"), on);
    $("clue-response").textContent = on ? response : "";
    $("clue-note").textContent = on && note ? "Note: " + note : "";
    show($("clue-note"), on && !!note, null);
  }

  function renderResults(v) {
    var r = v.results || { score: v.score, right: 0, wrong: 0, unanswered: 0 };
    $("res-score").textContent = money(r.score);
    $("res-right").textContent = r.right;
    $("res-wrong").textContent = r.wrong;
    $("res-none").textContent = r.unanswered;
    var fin = v.final;
    $("res-final").textContent = fin
      ? "Final: " + (fin.outcome === "correct" ? "right, +" : "wrong, −") + money(fin.wager || 0) + " · " + fin.response
      : "";
    if (rateListFor !== run.id) loadRateList();
    renderHistory();
    if (!games || !games.some(function (g) { return g.id === run.game_id && g.finished.some(function (f) { return f.id === run.id; }); })) {
      loadGames();
    }
  }

  function renderHistory() {
    var g =
      games &&
      games.filter(function (x) {
        return run && x.id === run.game_id;
      })[0];
    var list = (g && g.finished) || [];
    show($("res-history-wrap"), list.length > 0);
    var ol = $("res-history");
    clear(ol);
    list.slice(0, 8).forEach(function (f) {
      var li = el("li", "flex justify-between rounded-xl bg-black/25 px-3 py-2 text-sm" + (f.id === run.id ? " text-jeopardy-gold" : " text-white/80"));
      li.append(el("span", "", shortDate(f.finished_at) + (f.id === run.id ? " · this run" : "")));
      li.append(el("span", "font-display tabular-nums", money(f.score)));
      ol.append(li);
    });
  }

  // ---- clue ratings (spec 2026-12-24-solo-clue-ratings-design.md) ------------------------------
  // Optional sliders once a response is revealed (revealed / final_revealed), and a "Rate clues"
  // list + sheet on the results screen. Every slider starts at the center = no opinion; only
  // moved ones are sent. No Save button: a rating is PUT when its clue is left (Back to board,
  // the Final's grade, quit, another run), when the sheet closes, and when the page is hidden.
  // The PUT replaces the whole rating; empty scores + empty note deletes it.

  var dims = null; // active rating dimensions, in order (re-fetched at every new clue)
  var rater = null; // the revealed screen's rater
  var rateKey = null; // run/clue the revealed screen's rating block is for (rater may still be loading)
  var sheetRater = null; // the results sheet's rater
  var saving = Promise.resolve(); // settles once every rating save sent so far has
  var rateList = null; // last GET /runs/{id}/ratings for the results list
  var rateListFor = null; // run id it belongs to
  var OUTCOME_WORDS = { right: "Right", wrong: "Wrong", unanswered: "No buzz" };

  function loadDims() {
    return api("GET", "/rating-dimensions").then(function (res) {
      if (res.status === 200) dims = res.body.dimensions || [];
      return dims || [];
    });
  }

  function dimsSig(list) {
    return JSON.stringify(
      (list || []).map(function (d) {
        return [d.key, d.label, d.low_label, d.high_label, d.relative_to_value];
      })
    );
  }

  function clueKey(t) {
    return t.round + ":" + t.cat + ":" + t.row;
  }

  function findRating(list, t) {
    return (list || []).filter(function (r) {
      return r.round === t.round && r.cat === t.cat && r.row === t.row;
    })[0];
  }

  // Difficulty-style dimensions are judged against the clue's value: "too hard for $600".
  function highLabel(d, t) {
    if (!d.relative_to_value) return d.high_label;
    var what = t.round === "final" ? "Final" : t.daily_double ? "this clue" : money(t.value);
    return d.high_label + " for " + what;
  }

  // Canonical form of a rating, to tell whether it changed since it was loaded or saved.
  function canon(scores, note) {
    var keys = Object.keys(scores || {})
      .filter(function (k) {
        return scores[k];
      })
      .sort();
    return JSON.stringify([
      keys.map(function (k) {
        return [k, scores[k]];
      }),
      String(note || "").trim(),
    ]);
  }

  // Build the sliders + note into `box` for clue `t` ({round, cat, row, value, daily_double}).
  function makeRater(box, runId, t, list) {
    clear(box);
    var r = { runId: runId, t: t, base: canon({}, ""), touched: false, rows: [] };
    var head = el("div", "mb-1 flex items-center justify-between gap-2");
    var h = el("p", "text-xs font-semibold uppercase tracking-widest text-white/70", "Rate this clue ");
    h.append(el("span", "normal-case tracking-normal text-white/50", "(optional)"));
    var reset = el("button", "host-chip", "Reset");
    reset.type = "button";
    head.append(h, reset);
    box.append(head);
    list.forEach(function (d) {
      var wrap = el("div", "solo-rate-dim");
      wrap.append(el("p", "solo-rate-name", d.label));
      var input = document.createElement("input");
      input.type = "range";
      input.min = "-3";
      input.max = "3";
      input.step = "1";
      input.value = "0";
      input.className = "solo-rate-range";
      input.setAttribute("aria-label", d.label + ": " + d.low_label + " to " + highLabel(d, t) + " (center = no opinion)");
      var ends = el("div", "solo-rate-ends");
      var lo = el("span", "", d.low_label);
      var hi = el("span", "text-right", highLabel(d, t));
      ends.append(lo, hi);
      wrap.append(input, ends);
      box.append(wrap);
      var row = { key: d.key, input: input, lo: lo, hi: hi };
      r.rows.push(row);
      input.addEventListener("input", function () {
        r.touched = true;
        paint(row);
      });
    });
    var note = document.createElement("input");
    note.type = "text";
    note.maxLength = 500;
    note.placeholder = "Note (optional): what struck you?";
    note.setAttribute("enterkeyhint", "done");
    note.setAttribute("aria-label", "Note");
    note.className = "solo-rate-note mt-1 w-full min-w-0 select-text rounded-xl bg-black/30 px-3 py-2 text-base text-white";
    note.addEventListener("input", function () {
      r.touched = true;
    });
    note.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") note.blur();
    });
    box.append(note);
    r.note = note;

    function paint(row) {
      var v = Number(row.input.value);
      row.input.toggleAttribute("data-set", v !== 0);
      row.lo.classList.toggle("on", v < 0);
      row.hi.classList.toggle("on", v > 0);
    }
    function setAll(scores, text) {
      r.rows.forEach(function (row) {
        var v = scores && scores[row.key];
        row.input.value = String(v || 0);
        paint(row);
      });
      note.value = text || "";
    }
    reset.addEventListener("click", function () {
      r.touched = true;
      setAll({}, "");
    });
    r.current = function () {
      var scores = {};
      r.rows.forEach(function (row) {
        var v = Number(row.input.value);
        if (v) scores[row.key] = v;
      });
      return { scores: scores, note: note.value.trim() };
    };
    r.dirty = function () {
      var c = r.current();
      return canon(c.scores, c.note) !== r.base;
    };
    // Saved values arrive: show them unless he has already started rating this clue.
    r.restore = function (saved) {
      r.base = canon(saved.scores, saved.note);
      if (!r.touched) setAll(saved.scores, saved.note);
    };
    return r;
  }

  // PUT the rating if it changed since it was loaded/saved. Returns `saving`.
  function saveRating(r, keepalive) {
    if (!r || !r.dirty()) return saving;
    var c = r.current();
    var before = r.base;
    var sent = canon(c.scores, c.note);
    r.base = sent;
    var body = { round: r.t.round, cat: r.t.cat, row: r.t.row, scores: c.scores, note: c.note };
    var fail = function (msg) {
      if (r.base === sent) r.base = before; // try again at the next save point
      toast(msg || "Couldn't save the rating.");
    };
    var p = api("PUT", "/runs/" + r.runId + "/ratings", body, keepalive)
      .then(function (res) {
        if (res.handled) return;
        if (res.status !== 200) fail(res.body.error);
      })
      .catch(function () {
        fail("Couldn't save the rating. Check the connection.");
      });
    saving = Promise.all([saving, p]);
    return saving;
  }

  function rateTarget(v) {
    var c = v.current;
    if (v.phase === "revealed" && c) return { round: c.round, cat: c.category, row: c.row, value: c.value, daily_double: c.daily_double };
    if (v.phase === "final_revealed") return { round: "final", cat: 0, row: 0, value: null, daily_double: false };
    return null;
  }

  // Keep the revealed screen's rating block on the clue in view: leaving a clue saves it.
  function syncRater(v) {
    var t = v && run ? rateTarget(v) : null;
    var key = t ? run.id + "/" + clueKey(t) : null;
    if (key === rateKey) return;
    if (rater) saveRating(rater);
    rater = null;
    rateKey = key;
    var box = $("rate");
    box.hidden = !t;
    clear(box);
    if (!t) return;
    var runId = run.id;
    var cached = dims;
    if (cached) rater = makeRater(box, runId, t, cached);
    else box.append(el("p", "text-sm text-white/60", "Loading the rating sliders…"));
    Promise.all([loadDims(), api("GET", "/runs/" + runId + "/ratings")])
      .then(function (got) {
        if (rateKey !== key) return;
        if (!rater || (!rater.touched && dimsSig(got[0]) !== dimsSig(cached))) rater = makeRater(box, runId, t, got[0]);
        var res = got[1];
        if (res.status === 200) {
          var saved = findRating(res.body.ratings, t);
          if (saved) rater.restore(saved);
        }
      })
      .catch(function () {
        if (rateKey !== key || rater) return;
        clear(box);
        box.append(el("p", "text-sm text-white/60", "Couldn't load the rating sliders."));
      });
  }

  // ---- results: "Rate clues" list + sheet ------------------------------------------------------

  function loadRateList() {
    if (!run) return;
    var runId = run.id;
    rateListFor = runId;
    if (!rateList || rateList.runId !== runId) $("res-rate-wrap").hidden = true;
    saving
      .then(function () {
        return Promise.all([loadDims(), api("GET", "/runs/" + runId + "/ratings")]);
      })
      .then(function (got) {
        var res = got[1];
        if (res.handled || !run || run.id !== runId) return;
        if (res.status !== 200) return toast(res.body.error || "Couldn't load the clue list.");
        rateList = res.body;
        rateList.runId = runId;
        renderRateList();
      })
      .catch(netError);
  }

  function clueLabel(c) {
    if (c.round === "final") return "Final · " + c.category_title;
    return c.category_title + " · " + (c.daily_double ? "DD " : "") + money(c.value);
  }

  function renderRateList() {
    var box = $("res-rate-list");
    clear(box);
    var clues = (rateList && rateList.clues) || [];
    $("res-rate-wrap").hidden = !clues.length;
    var lastRound = null;
    clues.forEach(function (c) {
      if (c.round !== lastRound) {
        lastRound = c.round;
        box.append(el("p", "mt-2 text-[11px] font-semibold uppercase tracking-widest text-white/50", ROUND_NAMES[c.round] || c.round));
      }
      var b = el("button", "solo-rate-item");
      b.type = "button";
      b.disabled = !c.revealed;
      var dot = el("span", "solo-rate-dot");
      dot.toggleAttribute("data-on", !!c.rated);
      dot.setAttribute("aria-label", c.rated ? "rated" : "not rated");
      b.append(dot, el("span", "min-w-0 flex-1 truncate", clueLabel(c)));
      var out = el("span", "shrink-0 text-xs", OUTCOME_WORDS[c.outcome] || "—");
      if (c.outcome === "right") out.classList.add("solo-good");
      else if (c.outcome === "wrong") out.classList.add("solo-bad");
      else out.classList.add("text-white/60");
      b.append(out);
      b.addEventListener("click", function () {
        openRateSheet(c);
      });
      box.append(b);
    });
  }

  function openRateSheet(c) {
    if (!run || !rateList) return;
    $("rs-tag").textContent = c.round === "final" ? "Final Jeopardy! · " + c.category_title : clueLabel(c).replace(" · DD ", " · Daily Double · ");
    $("rs-clue").textContent = c.clue || "";
    $("rs-response").textContent = c.response || "";
    sheetRater = makeRater($("rs-rate"), run.id, c, dims || []);
    var saved = findRating(rateList.ratings, c);
    if (saved) sheetRater.restore(saved);
    show($("rate-sheet"), true, null);
  }

  function closeRateSheet() {
    var r = sheetRater;
    sheetRater = null;
    show($("rate-sheet"), false, null);
    if (r && r.dirty()) {
      saveRating(r);
      if (run && r.runId === run.id) loadRateList(); // after the save: the dot follows
    }
  }

  // ---- keypad (Daily Double + Final wagers) --------------------------------------------------

  function kpAmount() {
    return kpDigits === "" ? null : Number(kpDigits);
  }

  function renderKeypad(v) {
    var key = v.phase + ":" + (curKey(v) || v.round);
    if (kpFor !== key) {
      kpFor = key;
      kpDigits = "";
    }
    var w = v.wager || { min: 0, max: 0 };
    var amt = kpAmount();
    var bad = amt != null && (amt < w.min || amt > w.max);
    $("kp-value").textContent = amt == null ? "$—" : money(amt);
    $("kp-value").classList.toggle("solo-bad", bad);
    $("kp-value").classList.toggle("text-jeopardy-gold", !bad);
    $("kp-range").textContent =
      amt != null && amt > w.max ? "over the max (" + money(w.max) + ")" : amt != null && amt < w.min ? "minimum " + money(w.min) : money(w.min) + " – " + money(w.max);
    var quick = $("kp-quick");
    clear(quick);
    var opts;
    if (v.phase === "final_wager") opts = [0, Math.floor(w.max / 2), w.max];
    else opts = [w.min, Math.max(w.min, Math.floor(w.max / 200) * 100), w.max];
    var labels = v.phase === "final_wager" ? ["$0", "Half", "All in"] : [money(w.min), "Half", "True DD"];
    opts.forEach(function (amount, i) {
      quick.append(
        button(labels[i], "host-btn-dark py-3 text-base", function () {
          kpDigits = String(amount);
          renderKeypad(view);
          renderActions(view);
        })
      );
    });
  }

  function buildKeys() {
    var keys = $("kp-keys");
    ["1", "2", "3", "4", "5", "6", "7", "8", "9", "C", "0", "⌫"].forEach(function (k) {
      var b = el("button", "host-key", k);
      b.type = "button";
      b.addEventListener("click", function () {
        if (k === "C") kpDigits = "";
        else if (k === "⌫") kpDigits = kpDigits.slice(0, -1);
        else if (kpDigits.length < 6) kpDigits = (kpDigits + k).replace(/^0+(?=\d)/, "");
        renderKeypad(view);
        renderActions(view);
      });
      keys.append(b);
    });
  }

  // ---- actions bar ---------------------------------------------------------------------------

  function renderActions(v) {
    var bar = $("actions");
    var sec = $("secondary");
    clear(bar);
    clear(sec);
    var ph = v.phase;
    var cur = v.current;
    var add = function (b) {
      bar.append(b);
    };
    if (ph === "reveal") {
      add(button("Reveal next category", "host-btn-primary py-5 text-xl", function () {
        act("reveal_category");
      }));
      sec.append(button("Reveal all", "host-btn-dark py-3 text-base", function () {
        act("reveal_all_categories");
      }));
    }
    if (ph === "reveal" || ph === "board") {
      sec.append(button("End round…", "host-btn-dark py-3 text-base", function () {
        var next = v.round === "single" ? "Double Jeopardy!" : "Final Jeopardy!";
        ask("End this round?", "Unplayed clues are skipped and you go straight to " + next + ".", "End round", function () {
          act("end_round");
        });
      }));
    }
    if (ph === "answering" || ph === "dd_answering" || ph === "final_answering") {
      add(button("Reveal response", "host-btn-primary py-5 text-xl", function () {
        act("reveal");
      }));
    }
    var gradeable = (ph === "revealed" && cur && cur.outcome == null) || ph === "final_revealed";
    if (gradeable) {
      var row = el("div", "grid grid-cols-2 gap-2");
      row.append(
        button("✗ Wrong", "host-btn-bad py-5 text-xl", function () {
          act("grade", { correct: false });
        }),
        button("✓ Right", "host-btn-good py-5 text-xl", function () {
          act("grade", { correct: true });
        })
      );
      add(row);
    } else if (ph === "revealed") {
      add(button("Back to board", "host-btn-primary py-5 text-xl", function () {
        act("back_to_board");
      }));
    }
    if (ph === "dd_wager" || ph === "final_wager") {
      renderKeypad(v);
      var w = v.wager || { min: 0, max: 0 };
      var amt = kpAmount();
      if (ph === "final_wager" && w.max === 0) amt = 0;
      var ok = amt != null && amt >= w.min && amt <= w.max;
      var b = button(ok ? "Wager " + money(amt) : "Enter a wager", "host-btn-primary py-5 text-xl", function () {
        act("set_wager", { amount: amt });
      });
      b.disabled = !ok;
      add(b);
    }
    if (ph === "finished") {
      add(button("Back to games", "host-btn-primary py-5 text-xl", goList));
    }
    show(sec, sec.childNodes.length > 0, "grid");
  }

  // ---- clocks, buzzer, lights (every frame-ish) ------------------------------------------------

  function lights(on, frac) {
    ["light-l", "light-r"].forEach(function (id) {
      var l = $(id);
      l.classList.toggle("on", !!on);
      l.firstChild.style.transform = "scaleY(" + (on ? Math.max(0, Math.min(1, frac)) : 0) + ")";
    });
  }

  function buzzer(mode, label, big, disabled) {
    var b = $("buzz");
    b.dataset.mode = mode;
    b.disabled = !!disabled;
    b.toggleAttribute("data-big", !!big);
    $("buzz-label").textContent = label;
  }

  function buzzBar(frac, kind) {
    var bar = $("buzz-bar");
    bar.hidden = frac == null;
    if (frac == null) return;
    bar.dataset.kind = kind;
    $("buzz-bar-fill").style.width = Math.max(0, Math.min(1, frac)) * 100 + "%";
  }

  function clock(label, kind) {
    var box = $("clock");
    if (!label) return show(box, false, null);
    show(box, true, null);
    var t = view.timer;
    if (!t) {
      box.dataset.kind = "up";
      $("clock-label").textContent = "Time's up";
      $("clock-fill").style.width = "0%";
      $("clock-num").textContent = "0";
      return;
    }
    var left = timerLeft();
    box.dataset.kind = kind;
    $("clock-label").textContent = label;
    $("clock-fill").style.width = Math.max(0, Math.min(100, (left / t.duration) * 100)) + "%";
    $("clock-num").textContent = left < 10 ? left.toFixed(1) : left.toFixed(0);
  }

  function tick() {
    if (!view || !run || $("app").classList.contains("hidden")) return;
    var v = view;
    var ph = v.phase;
    var t = v.timer;
    var left = timerLeft();
    var lock = lockLeft();

    // A deadline passed locally: ask the server to settle (once per deadline; retry after 1.5 s).
    if (t && left <= 0 && (settleFor !== t.deadline || performance.now() - settleAt > 1500) && !busy) {
      settleFor = t.deadline;
      settleAt = performance.now();
      loadRun(run.id);
    }

    var wrap = $("buzz-wrap");
    var buzzPhase = ph === "reading" || ph === "open" || ph === "answering" || ph === "dd_answering";
    show(wrap, buzzPhase);
    // the `hidden` attribute, not the class: .host-btn's display:flex beats Tailwind's .hidden
    $("skip").hidden = !(ph === "reading" || ph === "open");
    $("buzz").removeAttribute("data-hurry");
    if (ph === "reading" || ph === "open") {
      if (lock > 0) {
        buzzer("penalty", "TOO EARLY", false, true);
        buzzBar(lock / ((v.settings && v.settings.early_lockout) || 1), "penalty");
      } else if (ph === "reading") {
        buzzer("idle", "WAIT", false, false);
        buzzBar(null);
      } else {
        buzzer("open", "BUZZ!", false, false);
        buzzBar(null);
      }
    } else if (ph === "answering" || ph === "dd_answering") {
      if (v.times_up || !t) {
        buzzer("won", "TIME'S UP", false, true);
        buzzBar(null);
      } else {
        var hurry = left <= 3;
        buzzer("won", String(Math.ceil(left)), true, true);
        $("buzz").toggleAttribute("data-hurry", hurry);
        buzzBar(t.duration ? left / t.duration : 0, hurry ? "hurry" : "clock");
      }
    }

    lights(ph === "open" && t && t.kind === "buzz_window", t ? left / t.duration : 0);
    if (ph === "open") clock("Buzz in", "buzz_window");
    else if (ph === "final_answering") clock("Final", "final");
    else clock(null);
  }

  // ---- buzz --------------------------------------------------------------------------------

  function buzz() {
    if (!view || (view.phase !== "reading" && view.phase !== "open")) return;
    if (!started) unlock();
    var b = $("buzz");
    b.classList.add("pressed");
    setTimeout(function () {
      b.classList.remove("pressed");
    }, 120);
    if (lockLeft() > 0) return sound("miss");
    act("buzz");
  }

  $("buzz").addEventListener("pointerdown", function (ev) {
    ev.preventDefault();
    lastBuzzAt = performance.now();
    buzz();
  });

  // "Skip to answer": a click (not pointerdown, so a thumb sliding off the buzzer can't fire it),
  // and ignored for a moment after a buzzer press.
  $("skip").addEventListener("click", function () {
    if (!view || (view.phase !== "reading" && view.phase !== "open")) return;
    if (performance.now() - lastBuzzAt < SKIP_GUARD_MS) return;
    if (!started) unlock();
    skippedKey = curKey(view);
    act("skip");
  });
  $("buzz").addEventListener("click", function (ev) {
    if (ev.detail === 0) buzz();
  });
  $("buzz").addEventListener("contextmenu", function (ev) {
    ev.preventDefault();
  });

  // ---- settings sheet ------------------------------------------------------------------------

  function fmtSetting(def, value) {
    return +Number(value).toFixed(2) + " " + def.unit;
  }

  function openSettings() {
    show($("settings"), true, null);
    api("GET", "/settings")
      .then(function (res) {
        if (res.handled) return;
        if (res.status !== 200) return toast(res.body.error || "Couldn't load settings.");
        settings = res.body;
        renderSettings();
      })
      .catch(netError);
  }

  function putSettings(patch) {
    api("PUT", "/settings", patch)
      .then(function (res) {
        if (res.handled) return;
        if (res.status !== 200) return toast(res.body.error || "Couldn't save that.");
        settings = res.body;
        renderSettings();
      })
      .catch(netError);
  }

  function renderSettings() {
    if (!settings) return;
    var rows = $("settings-rows");
    clear(rows);
    var allDefault = true;
    SETTINGS.forEach(function (def) {
      var lim = settings.limits[def.key];
      var v = settings.settings[def.key];
      if (!lim || v == null) return;
      if (v !== lim.default) allDefault = false;
      var step = function (dir) {
        var stepped = Math.round((v + dir * lim.step) / lim.step) * lim.step;
        var next = Math.min(lim.max, Math.max(lim.min, +stepped.toFixed(2)));
        if (next === v) return;
        var patch = {};
        patch[def.key] = next;
        putSettings(patch);
      };
      var r = el("div", "grid grid-cols-[3.5rem_1fr_3.5rem] items-center gap-2 rounded-2xl bg-black/25 p-2");
      var down = button("−", "host-btn-dark py-3 text-2xl", function () {
        step(-1);
      });
      down.disabled = v <= lim.min;
      down.setAttribute("aria-label", def.label + " down");
      var mid = el("div", "min-w-0 text-center");
      mid.append(el("p", "truncate text-xs font-bold uppercase tracking-wider text-white/70", def.label));
      mid.append(el("p", "font-display text-3xl tabular-nums text-jeopardy-gold", fmtSetting(def, v)));
      mid.append(el("p", "truncate text-[11px] text-white/50", def.hint + " · " + lim.min + "–" + fmtSetting(def, lim.max)));
      var up = button("+", "host-btn-dark py-3 text-2xl", function () {
        step(1);
      });
      up.disabled = v >= lim.max;
      up.setAttribute("aria-label", def.label + " up");
      r.append(down, mid, up);
      rows.append(r);
    });
    var d = $("settings-defaults");
    d.disabled = allDefault;
    d.textContent = allDefault ? "Defaults (in use)" : "Defaults";
  }

  function closeSheets() {
    closeRateSheet();
    show($("settings"), false, null);
    show($("quit-sheet"), false, null);
    show($("confirm"), false, null);
  }

  // ---- wiring --------------------------------------------------------------------------------

  $("list-settings").addEventListener("click", openSettings);
  $("run-settings").addEventListener("click", openSettings);
  $("settings-close").addEventListener("click", function () {
    show($("settings"), false, null);
  });
  $("settings-defaults").addEventListener("click", function () {
    if (!settings) return;
    var patch = {};
    Object.keys(settings.limits).forEach(function (k) {
      patch[k] = settings.limits[k].default;
    });
    putSettings(patch);
  });
  $("undo").addEventListener("click", function () {
    act("undo");
  });
  $("quit").addEventListener("click", function () {
    if (view && view.phase === "finished") return goList();
    show($("quit-sheet"), true, null);
  });
  $("quit-cancel").addEventListener("click", function () {
    show($("quit-sheet"), false, null);
  });
  $("quit-leave").addEventListener("click", goList);
  $("quit-abandon").addEventListener("click", function () {
    show($("quit-sheet"), false, null);
    ask("Abandon this run?", "It ends here at " + money(view ? view.score : 0) + " and can't be resumed.", "Abandon", function () {
      if (!run) return;
      api("POST", "/runs/" + run.id + "/abandon")
        .then(function (res) {
          if (res.handled) return;
          if (res.status !== 200) toast(res.body.error || "Couldn't abandon the run.");
          goList();
        })
        .catch(netError);
    });
  });
  $("confirm-no").addEventListener("click", function () {
    confirmAction = null;
    show($("confirm"), false, null);
  });
  $("confirm-yes").addEventListener("click", function () {
    var a = confirmAction;
    confirmAction = null;
    show($("confirm"), false, null);
    if (a) a();
  });
  $("start-btn").addEventListener("click", function () {
    unlock();
    show($("start"), false);
  });
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "visible") {
      saveRating(rater, true);
      saveRating(sheetRater, true);
      return;
    }
    try {
      MadXixSound.resume();
    } catch (e) {
      /* ignore */
    }
    keepAwake();
    if (run && routeRunId() === run.id) loadRun(run.id, true); // back from the background: settle
  });
  window.addEventListener("pagehide", function () {
    saveRating(rater, true);
    saveRating(sheetRater, true);
  });
  $("rs-done").addEventListener("click", closeRateSheet);
  window.addEventListener("hashchange", route);

  buildKeys();
  setInterval(tick, 100);

  fetch("/mad-xix/auth/me", { cache: "no-store" })
    .then(function (r) {
      return r.json();
    })
    .then(function (m) {
      me = m;
      if (!m.signed_in) gate("signed_out", "Solo play needs a sign-in.");
      else if (!m.host) gate("not_host", "Not authorized. Solo play is limited to the host's account for now.");
      else route();
    })
    .catch(function () {
      gate("error", "Couldn't check sign-in. Reload to try again.");
    });
})();
