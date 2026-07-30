"""Self-check for the motor jog server + the receiver's command parser.

    python tools/test_motor_debug.py

Runs the real HTTP server against a fake serial port, and a Python model of the
receiver's pollSerial() latching logic against the same bytes. Nothing here
touches hardware.
"""
import json
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, __import__("os").path.dirname(__file__))


class FakeSerial:
    """Just enough pyserial to run the server."""

    def __init__(self):
        self.written = bytearray()
        self.is_open = True
        self.in_waiting = 0

    def write(self, b):
        self.written += b
        return len(b)

    def read(self, n):
        return b""

    def reset_input_buffer(self):
        pass

    def close(self):
        self.is_open = False


# ---- model of the receiver's parser (firmware/servo-receiver) ----
# Manual jog is LATCHED: a command holds until the next one. There is no deadman.
DEADBAND, SPEED_SPAN, STOP_US = 20, 400, 1500


class Receiver:
    def __init__(self):
        self.buf = ""
        self.bad = False
        self.intent = 0
        self.active = False          # manualActive: latched by any m, cleared by a

    def feed(self, data):
        for c in data.decode():
            if c in "\n\r":
                if not self.bad and len(self.buf) >= 1:
                    b = self.buf
                    if b[0] == "m" and len(b) >= 2:
                        try:
                            self.intent = max(-1000, min(1000, int(b[1:])))
                            self.active = True
                        except ValueError:
                            pass         # non-numeric payload: ignore, stay put
                    elif len(b) == 1 and b == "a":
                        self.active = False
                        self.intent = 0
                self.buf = ""
                self.bad = False
            elif self.bad:
                pass                     # poisoned line: discard up to the newline
            elif len(self.buf) < 15:
                self.buf += c
            else:
                self.bad = True
        return self

    def us(self):
        if not self.active:              # EMG path (modelled here as stopped)
            return STOP_US
        if abs(self.intent) < DEADBAND:
            return STOP_US
        return STOP_US + int(self.intent * SPEED_SPAN / 1000)


def main():
    import motor_debug as M

    M.ser = FakeSerial()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), M.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    get = lambda p: urllib.request.urlopen(base + p, timeout=3).read()

    # ---- server: one request -> one serial command, latched ----
    assert b"servo jog" in get("/"), "page must render"

    assert json.loads(get("/cmd?v=600"))["v"] == 600
    assert M.ser.written.endswith(b"m600\n"), M.ser.written
    get("/cmd?v=-600"); assert M.ser.written.endswith(b"m-600\n")
    get("/cmd?v=0");    assert M.ser.written.endswith(b"m0\n")

    # clamping and junk must never produce an out-of-range command
    assert json.loads(get("/cmd?v=99999"))["v"] == 1000
    assert json.loads(get("/cmd?v=-99999"))["v"] == -1000
    assert json.loads(get("/cmd?v=abc"))["v"] == 0
    assert json.loads(get("/cmd"))["v"] == 0

    t = json.loads(get("/telemetry"))
    assert t["open"] is True and isinstance(t["lines"], list)
    assert M.Handler.protocol_version == "HTTP/1.1", "keep-alive must be on"

    # ---- receiver: latched, no deadman ----
    rx = Receiver()
    rx.feed(b"m600\n")
    assert rx.us() > STOP_US, "a command must drive"
    assert rx.us() > STOP_US, "and HOLD indefinitely — no deadman"
    rx.feed(b"m0\n")
    assert rx.us() == STOP_US, "m0 must stop"

    rx.feed(b"m-600\n")
    assert rx.us() < STOP_US, "reverse drives the other way"
    rx.feed(b"a\n")                       # hand back to the EMG path
    assert rx.us() == STOP_US, "'a' must release manual"

    # garbage from a serial monitor must never move the motor
    rx2 = Receiver()
    for junk in (b"hello\n", b"\n", b"m\n", b"xyz600\n", b"600\n", b"abc\n"):
        rx2.feed(junk)
    assert rx2.us() == STOP_US and not rx2.active, "junk must not drive or latch"

    # overlong garbage must not wrap into a valid command...
    rx3 = Receiver()
    rx3.feed(b"m" + b"9" * 40 + b"\n")
    assert rx3.us() == STOP_US, "overlong payload must be dropped"

    # ...nor resync mid-line into one
    rx4 = Receiver()
    rx4.feed(b"x" * 20 + b"m600\n")
    assert rx4.us() == STOP_US, "a poisoned line must be discarded entirely"
    rx4.feed(b"m600\n")                   # but the NEXT line still works
    assert rx4.us() > STOP_US, "recovery after a poisoned line"

    srv.shutdown()
    print("ok")


if __name__ == "__main__":
    main()
