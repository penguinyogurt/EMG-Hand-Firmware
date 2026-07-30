#!/usr/bin/env python3
"""Browser jog controls for the servo receiver, over USB serial.

    pip install pyserial
    python tools/motor_debug.py --port COM7      # then open http://localhost:8080

Browser -> this server -> USB serial -> receiver's "m<intent>" command. The
ESP-NOW radio is not involved, so nothing here can disturb the link between the
two boards.

MODEL: latched, and deliberately WITHOUT a safety net, so it is as responsive as
the operator's input. This is a supervised debug jog, not the prosthetic control
path.

  * press a button  -> one "m<intent>" is sent; the receiver drives and HOLDS
    at exactly that until the next command. No repeat loop, so a press moves the
    motor immediately with nothing between the button and the servo.
  * release          -> one "m0" is sent; the motor stops and stays stopped.

The ONLY thing that stops the motor is that m0. So the page sends it through
every path a release can take — button up, pointer up anywhere, a mouse move
with no button held, focus loss, tab hide, context menu — and the server sends
"m0" then "a" (hand control back to the EMG path) when it exits. There is no
firmware deadman: if every one of those failed the motor would keep running, and
that is the accepted trade for a jog that never lags behind a button.
"""
import argparse
import json
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import serial

ser = None
ser_lock = threading.Lock()
telemetry = deque(maxlen=40)

PAGE = """<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>servo jog</title>
<style>
  :root { color-scheme: light dark; --bg:#fcfcfb; --ink:#0b0b0b; --mute:#6b6a66;
          --line:#dededa; --card:#fff; --close:#eb6834; --open:#2a78d6; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#16161a; --ink:#f2f2ef; --mute:#a0a09a; --line:#2c2c31; --card:#1e1e23; }
  }
  * { box-sizing: border-box; }
  body { margin:0; padding:24px; background:var(--bg); color:var(--ink);
         font:15px/1.5 ui-sans-serif,system-ui,-apple-system,sans-serif; }
  .wrap { max-width:560px; margin:0 auto; }
  h1 { font-size:17px; margin:0 0 2px; letter-spacing:-0.01em; }
  p.sub { margin:0 0 20px; color:var(--mute); font-size:13px; }
  .row { display:flex; gap:10px; margin-bottom:14px; }
  button { flex:1; padding:26px 12px; font-size:15px; font-weight:600;
           border:1px solid var(--line); border-radius:12px; background:var(--card);
           color:var(--ink); cursor:pointer; user-select:none;
           -webkit-user-select:none; touch-action:none; transition:transform .04s; }
  button:active { transform:scale(0.98); }
  #open:active  { background:var(--open);  color:#fff; border-color:var(--open); }
  #close:active { background:var(--close); color:#fff; border-color:var(--close); }
  #stop { padding:16px; font-weight:700; }
  label { display:flex; align-items:center; gap:12px; font-size:13px;
          color:var(--mute); margin-bottom:18px; }
  input[type=range] { flex:1; accent-color:var(--close); }
  #spd { font-variant-numeric:tabular-nums; color:var(--ink); min-width:3.5em;
         text-align:right; font-weight:600; }
  pre { background:var(--card); border:1px solid var(--line); border-radius:12px;
        padding:12px; font-size:11.5px; line-height:1.45; height:190px;
        overflow:auto; margin:0; white-space:pre-wrap; word-break:break-all; }
  .hint { color:var(--mute); font-size:12px; margin:14px 0 0; }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%;
         background:#bbb; margin-right:6px; vertical-align:middle; }
  .dot.on { background:#3aa757; }
</style>
<div class="wrap">
  <h1><span class="dot" id="dot"></span>servo jog</h1>
  <p class="sub">Hold a button to drive. Release, or leave this page, and it
     stops. Supervised debug — no travel limit and no auto-stop timer.</p>
  <label>speed
    <input type="range" id="speed" min="100" max="1000" step="50" value="500">
    <span id="spd">500</span>
  </label>
  <div class="row">
    <button id="open">&#9664;&nbsp; OPEN</button>
    <button id="close">CLOSE &nbsp;&#9654;</button>
  </div>
  <div class="row"><button id="stop">STOP</button></div>
  <pre id="log">waiting for telemetry…</pre>
  <p class="hint">Keyboard: &larr; open, &rarr; close, space stop.</p>
</div>
<script>
const speed = document.getElementById('speed'), spd = document.getElementById('spd');
speed.oninput = () => { spd.textContent = speed.value; if (active) drive(); };
let active = 0;

// Fire-and-forget: one request per state change. The receiver latches it, so
// there is no repeat loop and a press reaches the servo with nothing in between.
function send(v) { fetch('/cmd?v=' + v).catch(() => {}); }
function drive() { send(active * parseInt(speed.value, 10)); }

function start(dir) {
  if (active === dir) return;
  active = dir;
  drive();
}
function halt() {
  active = 0;
  send(0);                                   // STOP is always sent, unconditionally
}

// A press starts; the RELEASE is what stops, and it is caught everywhere a
// release can hide. pointerup on the button alone is not enough — implicit
// pointer capture means a drag off the control, an interrupted touch or a
// browser gesture can swallow it — so the release is caught at the window.
document.getElementById('open').addEventListener('pointerdown', e => { e.preventDefault(); start(-1); });
document.getElementById('close').addEventListener('pointerdown', e => { e.preventDefault(); start(+1); });
document.getElementById('stop').addEventListener('pointerdown', e => { e.preventDefault(); halt(); });

['pointerup', 'pointercancel'].forEach(ev => addEventListener(ev, halt, {passive: true}));
// a mouse move with no button held means the release was missed entirely
addEventListener('pointermove', e => { if (active !== 0 && e.buttons === 0) halt(); }, {passive: true});
addEventListener('blur', halt);
addEventListener('pagehide', halt);
addEventListener('contextmenu', halt);
document.addEventListener('visibilitychange', () => { if (document.hidden) halt(); });

addEventListener('keydown', e => {
  if (e.repeat) return;
  if (e.key === 'ArrowLeft') start(-1);
  else if (e.key === 'ArrowRight') start(+1);
  else if (e.key === ' ') { e.preventDefault(); halt(); }
});
addEventListener('keyup', e => {
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') halt();
});

const log = document.getElementById('log'), dot = document.getElementById('dot');
setInterval(async () => {
  try {
    const r = await fetch('/telemetry');
    const j = await r.json();
    dot.className = 'dot' + (j.open ? ' on' : '');
    if (j.lines.length) log.textContent = j.lines.join('\\n');
  } catch (e) { dot.className = 'dot'; }
}, 500);
</script>
"""


def write_cmd(text):
    """One serial write, serialised against the reader."""
    try:
        with ser_lock:
            ser.write(text.encode())
        return True
    except Exception:
        return False


def reader():
    """Drain the receiver's telemetry so the port never backs up."""
    buf = b""
    while True:
        try:
            with ser_lock:
                n = ser.in_waiting
                chunk = ser.read(n) if n else b""
            if chunk:
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    s = ln.decode("ascii", "ignore").strip()
                    if s:
                        telemetry.append(s)
            else:
                time.sleep(0.02)
        except Exception:
            time.sleep(0.2)


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 so the browser reuses one connection. On 1.0 it opened a fresh TCP
    # connection for every request, which was most of where the jog lag came from.
    protocol_version = "HTTP/1.1"

    def _send(self, body, ctype="text/html; charset=utf-8"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._send(PAGE)
        q = parse_qs(u.query)

        if u.path == "/cmd":
            try:
                v = int(q.get("v", ["0"])[0])
            except ValueError:
                v = 0
            v = max(-1000, min(1000, v))
            write_cmd(f"m{v}\n")            # latched by the receiver; no repeat
            return self._send(json.dumps({"ok": True, "v": v}), "application/json")

        if u.path == "/telemetry":
            return self._send(json.dumps({
                "lines": list(telemetry)[-12:],
                "open": bool(ser and ser.is_open),
            }), "application/json")
        self.send_error(404)

    def log_message(self, *a):
        pass            # jog requests are frequent; don't spam the console


def main():
    global ser
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True, help="receiver's serial port, e.g. COM7")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--http", type=int, default=8080)
    args = ap.parse_args()

    ser = serial.Serial(args.port, args.baud, timeout=0.1)
    time.sleep(2.0)             # ESP32 auto-resets when the port opens
    ser.reset_input_buffer()
    threading.Thread(target=reader, daemon=True).start()

    srv = ThreadingHTTPServer(("127.0.0.1", args.http), Handler)
    print(f"serial {args.port} @ {args.baud}")
    print(f"open   http://localhost:{args.http}")
    print("ctrl-c to stop")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            ser.write(b"m0\na\n")   # stop, then hand control back to the EMG path
            ser.close()
        except Exception:
            pass
        print("\nstopped")


if __name__ == "__main__":
    main()
