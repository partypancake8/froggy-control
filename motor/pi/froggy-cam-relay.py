#!/usr/bin/env python3
# froggy-cam-relay.py: the camera Pi (froggy-zero, Pi Zero W) drum camera stream.
#
# RECONSTRUCTION, written 2026-12-04 on the Mac from the documented stream facts, because the original script
# existed only on the camera Pi's SD card. Before installing this over the Pi's own copy, compare the two
# (see pi/README.txt, "Camera relay: compare before replacing"). install-zero.sh never overwrites an existing,
# different /usr/local/bin/froggy-cam-relay.py unless it is given --replace-relay.
#
# What it does: runs rpicam-vid with the hardware H.264 encoder (baseline, SPS + PPS inline before every IDR, an IDR
# every CAM_INTRA frames, no AUD or SEI) and serves the raw Annex B byte stream on TCP CAM_PORT (8554) to any number
# of clients at once (up to CAM_MAX_CLIENTS). Each new client starts at the next keyframe, so its first bytes are
# SPS, PPS, IDR. A slow client never holds up the others: when its queue passes CAM_CLIENT_MAX_KB it is dropped back
# to "wait for the next keyframe". With no camera it still accepts connections and simply sends nothing.
# If rpicam-vid exits or goes silent for CAM_STALL_S seconds it is stopped and started again (backoff up to 10 s).
# Python 3 standard library only; one reader thread, one accept thread, one small writer thread per client.
# Client budget: every client gets its own copy of the 1.8 Mbit/s stream, so the limit is the Zero W's single
# 2.4 GHz radio, not the CPU (the per-client work is one queue append per NAL and one send per wake-up).
# Expected comfortable load: 4 clients (motor Pi hub + laptop slip-detector app + 2 viewers, about 7.2 Mbit/s,
# and on the hotspot every byte to a laptop crosses the air twice, via the motor Pi). Hard cap CAM_MAX_CLIENTS (6).
#
# Settings (environment, normally from /etc/default/froggy-cam via froggy-cam.service):
#   CAM_W 640  CAM_H 480  CAM_FPS 30  CAM_BITRATE 1800000  CAM_INTRA 15  CAM_PORT 8554
#   CAM_MAX_CLIENTS 6  CAM_CLIENT_MAX_KB 1024  CAM_STALL_S 10  CAM_EXTRA "" (extra rpicam-vid arguments)
#   CAM_CMD "" (replaces the whole camera command; it must write raw Annex B H.264 to stdout)
import collections
import os
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time


def env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


W = env_int("CAM_W", 640)
H = env_int("CAM_H", 480)
FPS = env_int("CAM_FPS", 30)
BITRATE = env_int("CAM_BITRATE", 1800000)
INTRA = env_int("CAM_INTRA", 15)
PORT = env_int("CAM_PORT", 8554)
MAX_CLIENTS = env_int("CAM_MAX_CLIENTS", 6)
CLIENT_MAX = env_int("CAM_CLIENT_MAX_KB", 1024) * 1024
STALL_S = env_int("CAM_STALL_S", 10)
START = b"\x00\x00\x00\x01"

stop_ev = threading.Event()


def log(msg):
    sys.stderr.write("froggy-cam-relay: %s\n" % msg)
    sys.stderr.flush()


def camera_argv():
    custom = os.environ.get("CAM_CMD", "").strip()
    if custom:
        return shlex.split(custom)
    exe = shutil.which("rpicam-vid") or shutil.which("libcamera-vid") or "rpicam-vid"
    argv = [exe, "-t", "0", "-n", "-v", "0", "--codec", "h264",
            "--width", str(W), "--height", str(H), "--framerate", str(FPS),
            "--bitrate", str(BITRATE), "--profile", "baseline", "--intra", str(INTRA),
            "--inline", "--flush", "-o", "-"]
    argv += shlex.split(os.environ.get("CAM_EXTRA", ""))
    return argv


class Client:
    def __init__(self, sock, addr):
        self.sock, self.addr = sock, addr
        self.q = collections.deque()
        self.qbytes = 0
        self.synced = False            # true from the first keyframe on
        self.alive = True
        self.cond = threading.Condition()
        self.drops = 0

    def put(self, data):
        with self.cond:
            if not self.alive:
                return
            if self.qbytes + len(data) > CLIENT_MAX:
                # too slow: forget what it has not taken and start it again at the next keyframe
                self.q.clear()
                self.qbytes = 0
                self.synced = False
                self.drops += 1
                return
            self.q.append(data)
            self.qbytes += len(data)
            self.cond.notify()

    def writer(self):
        try:
            while not stop_ev.is_set():
                with self.cond:
                    while self.alive and not self.q and not stop_ev.is_set():
                        self.cond.wait(1.0)
                    if not self.alive or stop_ev.is_set():
                        break
                    data = b"".join(self.q)
                    self.q.clear()
                    self.qbytes = 0
                self.sock.sendall(data)
        except OSError:
            pass
        finally:
            self.close()

    def close(self):
        with self.cond:
            was = self.alive
            self.alive = False
            self.cond.notify_all()
        if was:
            try:
                self.sock.close()
            except OSError:
                pass
            log("client %s:%d gone (%d resyncs)" % (self.addr[0], self.addr[1], self.drops))


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []
        self.sps = None
        self.pps = None

    def add(self, c):
        with self.lock:
            self.clients = [x for x in self.clients if x.alive]
            if len(self.clients) >= MAX_CLIENTS:
                return False
            self.clients.append(c)
            return True

    def new_stream(self):
        """The camera (re)started: parameter sets may differ, every client waits for the next keyframe."""
        with self.lock:
            self.sps = self.pps = None
            for c in self.clients:
                with c.cond:
                    c.synced = False

    def nal(self, payload):
        t = payload[0] & 0x1F if payload else 0
        data = START + payload
        with self.lock:
            if t == 7:
                self.sps = data
            elif t == 8:
                self.pps = data
            clients = [c for c in self.clients if c.alive]
            self.clients = clients
            sps, pps = self.sps, self.pps
        for c in clients:
            if not c.synced:
                if t == 7:                                  # --inline: SPS, PPS, IDR
                    c.synced = True
                elif t == 5 and sps and pps:                 # an IDR without inline headers: send the cached ones
                    c.put(sps)
                    c.put(pps)
                    c.synced = True
                else:
                    continue
            c.put(data)


def split_nals(buf, scan_from):
    """Complete NAL payloads in buf (Annex B), the unconsumed rest (starting at a start code) and where to resume
    the search in that rest. The last NAL stays in the rest until the next start code shows its end."""
    nals = []
    starts = []                       # (start code begins, payload begins)
    i = max(0, scan_from)
    while True:
        p = buf.find(b"\x00\x00\x01", i)
        if p < 0:
            break
        begin = p - 1 if p > 0 and buf[p - 1] == 0 else p
        starts.append((begin, p + 3))
        i = p + 3
    if not starts:
        return nals, buf, max(0, len(buf) - 3)
    if scan_from > 0 and buf.startswith(b"\x00\x00"):
        # buf already begins with the pending NAL's start code: keep it as the first start
        first = 4 if buf.startswith(START) else 3
        starts.insert(0, (0, first))
    for (b0, p0), (b1, _) in zip(starts, starts[1:]):
        if b1 > p0:
            nals.append(bytes(buf[p0:b1]))
    last_begin = starts[-1][0]
    rest = buf[last_begin:]
    return nals, rest, max(0, len(rest) - 3)


def camera_loop(hub):
    backoff = 1.0
    while not stop_ev.is_set():
        argv = camera_argv()
        log("starting camera: %s" % " ".join(argv))
        hub.new_stream()
        t0 = time.monotonic()
        got = 0
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0)
        except OSError as e:
            log("cannot run the camera: %s" % e)
            proc = None
        if proc is not None:
            fd = proc.stdout.fileno()
            buf = b""
            scan = 0
            last = time.monotonic()
            while not stop_ev.is_set():
                r, _, _ = select.select([fd], [], [], 1.0)
                if not r:
                    if time.monotonic() - last > STALL_S:
                        log("camera silent for %d s: restarting it" % STALL_S)
                        break
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                last = time.monotonic()
                got += len(chunk)
                buf += chunk
                if not buf.startswith(b"\x00\x00") and scan == 0 and b"\x00\x00\x01" not in buf:
                    buf = buf[-3:]                            # junk before the first start code
                    continue
                nals, buf, scan = split_nals(buf, scan)
                for n in nals:
                    hub.nal(n)
                if len(buf) > 4 * 1024 * 1024:               # no start code in 4 MB: not H.264, start over
                    log("no NAL boundary in 4 MB: dropping the buffer")
                    buf, scan = b"", 0
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            log("camera stopped (exit %s, %d bytes)" % (proc.returncode, got))
        if stop_ev.is_set():
            return
        if got > 0 and time.monotonic() - t0 > 30:
            backoff = 1.0
        if stop_ev.wait(backoff):
            return
        backoff = min(backoff * 2, 10.0)


def accept_loop(hub, srv):
    while not stop_ev.is_set():
        try:
            s, addr = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            if stop_ev.is_set():
                return
            time.sleep(0.5)
            continue
        try:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            s.settimeout(10.0)                     # a send that cannot move for 10 s ends that client only
        except OSError:
            pass
        c = Client(s, addr)
        if not hub.add(c):
            log("refusing %s: already %d clients" % (addr[0], MAX_CLIENTS))
            try:
                s.close()
            except OSError:
                pass
            continue
        log("client %s:%d connected" % addr[:2])
        threading.Thread(target=c.writer, daemon=True).start()


def main():
    signal.signal(signal.SIGTERM, lambda *_: stop_ev.set())
    signal.signal(signal.SIGINT, lambda *_: stop_ev.set())
    hub = Hub()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT))
    srv.listen(8)
    srv.settimeout(1.0)
    log("serving raw H.264 on tcp port %d (%dx%d, %d fps, %d bit/s, IDR every %d)" % (PORT, W, H, FPS, BITRATE, INTRA))
    threading.Thread(target=accept_loop, args=(hub, srv), daemon=True).start()
    camera_loop(hub)
    try:
        srv.close()
    except OSError:
        pass
    log("stopped")


if __name__ == "__main__":
    main()
