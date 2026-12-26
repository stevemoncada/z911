// MAD XIX shared WebSocket client. Used by every game page.
//
//   const game = MadXix.connect(() => ({ type: "hello", role: "board" }), {
//     onState(state) {}, onWelcome(msg) {}, onDevices(msg) {}, onBuzz(msg) {},
//     onGames(msg) {} (authed host only),
//     onError(msg) {}, onStatus(connected) {},
//   });
//   game.send({ type: "open_buzzers" });
//
// `hello` is a function so each reconnect re-reads localStorage (team, device id); return
// null to stay connected but silent (e.g. a phone that hasn't picked a team yet).
// Reconnects automatically with backoff; the server sends full state after every hello.
//
// Timers: each state carries `timer.remaining` stamped at send time. `MadXix.timeLeft(state)`
// gives the seconds left right now (counted down locally from when the state arrived), so views
// can render a smooth countdown without trusting the device clock.
(function () {
  "use strict";

  function wsUrl() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${location.host}/ws`;
  }

  function deviceId() {
    let id = localStorage.getItem("madxix.device");
    if (!id) {
      id = (crypto.randomUUID && crypto.randomUUID()) || String(Math.random()).slice(2);
      localStorage.setItem("madxix.device", id);
    }
    return id;
  }

  // Remember when a state arrived (non-enumerable, so JSON dumps stay clean).
  function stamp(state) {
    if (state && typeof state === "object") {
      Object.defineProperty(state, "receivedAt", { value: performance.now() });
    }
    return state;
  }

  // Seconds left on the state's timer right now (0 if none/expired).
  function timeLeft(state) {
    const t = state && state.timer;
    if (!t) return 0;
    const elapsed = state.receivedAt ? (performance.now() - state.receivedAt) / 1000 : 0;
    return Math.max(0, t.remaining - elapsed);
  }

  // Color theme: rewrite the server-rendered <style id="theme"> from state.theme (slot -> #hex
  // overrides) on every state, so a changed or removed slot recolors live without a reload.
  // Values were validated server-side; re-check the shape anyway before touching the stylesheet.
  function applyTheme(theme) {
    let el = document.getElementById("theme");
    if (!el) {
      el = document.createElement("style");
      el.id = "theme";
      document.head.appendChild(el);
    }
    const decls = [];
    Object.keys(theme || {}).forEach((slot) => {
      const v = theme[slot];
      if (/^[a-z_]+$/.test(slot) && /^#[0-9a-fA-F]{6}$/.test(v)) decls.push(`--theme-${slot}:${v}`);
    });
    const css = decls.length ? `:root{${decls.join(";")}}` : "";
    if (el.textContent !== css) el.textContent = css;
  }

  // The server's client fingerprint (welcome / solo API header) vs the one this page was served
  // with (<meta name="madxix-client">): after a deploy they differ, so offer a refresh.
  function checkVersion(v) {
    if (typeof v !== "string" || !v) return;
    const meta = document.querySelector('meta[name="madxix-client"]');
    if (!meta || !meta.content || meta.content === v) return;
    if (document.getElementById("update-pill")) return;
    const b = document.createElement("button");
    b.id = "update-pill";
    b.type = "button";
    b.className = "update-pill";
    b.textContent = "Update ready \u00b7 Refresh";
    b.addEventListener("click", () => location.reload());
    document.body.appendChild(b);
  }

  function connect(hello, handlers) {
    const h = handlers || {};
    let ws = null;
    let delay = 500;
    let closed = false;

    function open() {
      ws = new WebSocket(wsUrl());
      ws.onopen = () => {
        delay = 500;
        const hi = hello();
        if (hi) ws.send(JSON.stringify(hi));
        h.onStatus && h.onStatus(true);
      };
      ws.onmessage = (ev) => {
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch (_) {
          return;
        }
        const fn = {
          state: () => {
            applyTheme(msg.state && msg.state.theme);
            h.onState && h.onState(stamp(msg.state));
          },
          welcome: () => {
            checkVersion(msg.client);
            h.onWelcome && h.onWelcome(msg);
          },
          devices: h.onDevices && (() => h.onDevices(msg)),
          games: h.onGames && (() => h.onGames(msg)),
          buzz_result: h.onBuzz && (() => h.onBuzz(msg)),
          error: h.onError && (() => h.onError(msg)),
        }[msg.type];
        fn && fn();
      };
      ws.onclose = () => {
        h.onStatus && h.onStatus(false);
        if (closed) return;
        setTimeout(open, delay);
        delay = Math.min(delay * 2, 5000);
      };
    }

    open();
    return {
      send(msg) {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify(msg));
          return true;
        }
        return false;
      },
      rehello() {
        const hi = hello();
        if (hi) this.send(hi);
      },
      close() {
        closed = true;
        ws && ws.close();
      },
    };
  }

  window.MadXix = { connect, deviceId, timeLeft, applyTheme, checkVersion };
})();
