// MAD XIX shared WebSocket client. Used by every game page.
//
//   const game = MadXix.connect(() => ({ type: "hello", role: "board" }), {
//     onState(state) {}, onWelcome(msg) {}, onDevices(msg) {}, onBuzz(msg) {},
//     onError(msg) {}, onStatus(connected) {},
//   });
//   game.send({ type: "open_buzzers" });
//
// `hello` is a function so each reconnect re-reads localStorage (PIN, team, device id); return
// null to stay connected but silent (e.g. a phone that hasn't picked a team yet).
// Reconnects automatically with backoff; the server sends full state after every hello.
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
          state: h.onState && (() => h.onState(msg.state)),
          welcome: h.onWelcome && (() => h.onWelcome(msg)),
          devices: h.onDevices && (() => h.onDevices(msg)),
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

  window.MadXix = { connect, deviceId };
})();
