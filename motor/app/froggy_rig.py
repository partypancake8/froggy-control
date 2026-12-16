"""Reach the Froggy machine after the card setup, with no address typed: join the "froggy" Wi-Fi, find the Pis,
read their setup status.

Ways in, tried in order by find_rig():
  1. the "froggy" Wi-Fi: http://10.42.0.1 (the motor Pi makes it, way 1 or 2 with the password, way 3 open)
  2. the Ethernet jack of the motor Pi (a cable straight to the laptop): froggy.local through mDNS, answered by the
     motor Pi's avahi on its link-local address (169.254.x.x), no DHCP needed
  3. the last address that worked
Windows joins the Wi-Fi through netsh: a profile written from the password the app made (connectionMode manual, so
Windows never joins it by itself later), then "netsh wlan connect". The scan list is not needed (Windows 11 hides it
from programs without location permission), so the join is simply tried and judged by reaching 10.42.0.1.

Status: each Pi serves /status.json on port 7899 (froggy-setup-www): which Wi-Fi way works, whether video arrives,
the fix-up's steps and its first failed step.
"""
from __future__ import annotations

import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from xml.sax.saxutils import escape

SSID = "froggy"
MOTOR_IP = "10.42.0.1"
CAMERA_IP = "10.42.0.2"
STATUS_PORT = 7899
_no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(argv, timeout=20):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, creationflags=_NOWIN)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def get_json(url, timeout=2.0):
    try:
        with _no_proxy.open(urllib.request.Request(url, headers={"User-Agent": "froggy-detector"}), timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except Exception:
        return None


# ------------------------------------------------------------------------------------------------------------------
# Windows Wi-Fi
# ------------------------------------------------------------------------------------------------------------------
def wlan_profile_xml(ssid, psk=None, name=None):
    """A Windows WLAN profile: WPA2-Personal AES with the password, or open (psk None). connectionMode manual."""
    name = name or ssid
    hexssid = ssid.encode().hex().upper()
    if psk:
        sec = ("<authEncryption><authentication>WPA2PSK</authentication><encryption>AES</encryption>"
               "<useOneX>false</useOneX></authEncryption><sharedKey><keyType>passPhrase</keyType>"
               "<protected>false</protected><keyMaterial>%s</keyMaterial></sharedKey>" % escape(psk))
    else:
        sec = ("<authEncryption><authentication>open</authentication><encryption>none</encryption>"
               "<useOneX>false</useOneX></authEncryption>")
    return ('<?xml version="1.0"?>\n<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
            "<name>%s</name><SSIDConfig><SSID><hex>%s</hex><name>%s</name></SSID></SSIDConfig>"
            "<connectionType>ESS</connectionType><connectionMode>manual</connectionMode>"
            "<MSM><security>%s</security></MSM></WLANProfile>\n" % (escape(name), hexssid, escape(ssid), sec))


def wlan_interfaces():
    """netsh wlan show interfaces, parsed: [{"name", "state", "ssid", "mac"}] (English and most locales: by key)."""
    if not sys.platform.startswith("win"):
        return []
    rc, out = _run(["netsh", "wlan", "show", "interfaces"])
    ifs, cur = [], None
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        k, v = k.strip().lower(), v.strip()
        if k == "name":
            cur = {"name": v, "state": "", "ssid": "", "mac": ""}
            ifs.append(cur)
        elif cur is not None:
            if k == "state":
                cur["state"] = v
            elif k == "ssid":
                cur["ssid"] = v
            elif re.fullmatch(r"([0-9a-f]{2}[:-]){5}[0-9a-f]{2}", v.lower()) and not cur["mac"] and "bssid" not in k:
                cur["mac"] = v.lower().replace("-", ":")
    return ifs


def laptop_macs():
    """This laptop's Wi-Fi addresses (the open way gives them an address first). Empty when unknown."""
    return [i["mac"] for i in wlan_interfaces() if i.get("mac")]


def on_froggy():
    return any(i.get("ssid") == SSID for i in wlan_interfaces())


def join_froggy(psk, log=print, wait_s=25.0, reach=None):
    """Join "froggy" on Windows: the password way first, then the open way. True when 10.42.0.1 answers.
    The profile file holds the password for a moment in the app's temp folder and is deleted right after."""
    reach = reach or (lambda: rig_reachable(MOTOR_IP))
    if reach():
        return True
    if not sys.platform.startswith("win"):
        log("joining the froggy Wi-Fi by itself works on Windows only: join it by hand")
        return False
    for name, key in ((SSID, psk), (SSID + "-open", None)):
        if key is None and not psk:
            continue
        fd, path = tempfile.mkstemp(prefix="froggy-wlan-", suffix=".xml")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(wlan_profile_xml(SSID, key, name))
            rc, out = _run(["netsh", "wlan", "add", "profile", "filename=" + path, "user=current"])
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        if rc != 0:
            log("Windows would not add the Wi-Fi profile %s (%s)" % (name, out.strip()[:120]))
            continue
        _run(["netsh", "wlan", "connect", "name=" + name, "ssid=" + SSID])
        log("joining the Wi-Fi froggy (%s)" % ("password" if key else "open"))
        t_end = time.time() + wait_s
        while time.time() < t_end:
            if reach():
                log("on the Wi-Fi froggy: the machine answers")
                return True
            time.sleep(1.0)
    return False


# ------------------------------------------------------------------------------------------------------------------
# finding the Pis
# ------------------------------------------------------------------------------------------------------------------
def rig_reachable(host, timeout=1.5):
    for port in (7895, 80, STATUS_PORT):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def mdns_query(name="froggy.local", timeout=1.5):
    """IPv4 addresses for name.local from a plain multicast DNS question (unicast reply asked), any interface.
    Windows answers .local itself only on some versions; this works on all, including a bare Ethernet cable."""
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.rstrip(".").split(".")) + b"\0"
    tid = random.randint(0, 0xFFFF)
    pkt = struct.pack(">HHHHHH", tid, 0, 1, 0, 0, 0) + qname + struct.pack(">HH", 1, 0x8001)
    found = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        s.settimeout(timeout)
        s.bind(("", 0))
        s.sendto(pkt, ("224.0.0.251", 5353))
        t_end = time.time() + timeout
        while time.time() < t_end:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                break
            for ip in _parse_a_records(data, name):
                if ip not in found:
                    found.append(ip)
            if found:
                break
    except OSError:
        pass
    finally:
        s.close()
    return found


def _read_name(data, off):
    labels, jumped, end = [], False, off
    for _ in range(64):
        n = data[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            ptr = ((n & 0x3F) << 8) | data[off + 1]
            if not jumped:
                end = off + 2
            jumped, off = True, ptr
            continue
        labels.append(data[off + 1:off + 1 + n].decode("utf-8", "replace"))
        off += 1 + n
    return ".".join(labels), (end if jumped else off)


def _parse_a_records(data, name):
    out = []
    try:
        _, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", data[:12])
        off = 12
        for _ in range(qd):
            _, off = _read_name(data, off)
            off += 4
        for _ in range(an + ns + ar):
            rname, off = _read_name(data, off)
            rtype, _, _, rdlen = struct.unpack(">HHIH", data[off:off + 10])
            off += 10
            if rtype == 1 and rdlen == 4 and rname.lower().rstrip(".") == name.lower().rstrip("."):
                out.append(socket.inet_ntoa(data[off:off + 4]))
            off += rdlen
    except (struct.error, IndexError):
        pass
    return out


def mdns_candidates():
    """Page addresses from an mDNS answer for froggy.local (the Ethernet door), or [] when nobody answers."""
    c = []
    for ip in mdns_query("froggy.local"):
        c += ["http://%s" % ip, "http://%s:7895" % ip]
    return c


def candidates(last=None):
    """Machine page addresses to try, best first (the app's finder probes them all at once)."""
    c = ["http://%s" % MOTOR_IP, "http://%s:7895" % MOTOR_IP]
    for ip in mdns_query("froggy.local"):
        c += ["http://%s" % ip, "http://%s:7895" % ip]
    c += ["http://froggy.local", "http://froggy.local:7895"]
    if last and last not in c:
        c.append(last)
    return c


def setup_status(host=MOTOR_IP, timeout=2.0):
    """A Pi's card setup status (froggy-setup-www on port 7899), or None."""
    j = get_json("http://%s:%d/status.json" % (host, STATUS_PORT), timeout)
    return j if isinstance(j, dict) else None


def text_file(host, name, timeout=3.0):
    try:
        with _no_proxy.open("http://%s:%d/%s" % (host, STATUS_PORT, name), timeout=timeout) as r:
            return r.read(400000).decode("utf-8", "replace")
    except Exception:
        return ""


def describe(motor, camera):
    """The plain-words progress line for the page, from the two status files (either may be None)."""
    if motor is None and camera is None:
        return {"stage": "waiting", "line": "Waiting for the machine (it needs about 3 minutes after power on)."}
    fx = (motor or {}).get("fixup") or {}
    if fx.get("result") == "failed":
        return {"stage": "failed", "line": "The motor box setup did not finish: %s." % (fx.get("failed_step") or "?"),
                "step": fx.get("failed_step"), "detail": fx.get("failed_detail")}
    cfx = (camera or {}).get("fixup") or {}
    if cfx.get("result") == "failed":
        return {"stage": "failed", "line": "The camera setup did not finish: %s." % (cfx.get("failed_step") or "?"),
                "step": cfx.get("failed_step"), "detail": cfx.get("failed_detail")}
    link = (motor or {}).get("link") or {}
    st = link.get("state")
    if st in ("connected",) and link.get("video"):
        return {"stage": "video", "line": "Everything is set up: the camera video arrives (%s)." % link.get("way_name")}
    if st == "no_video":
        return {"stage": "failed", "line": "The camera never sent video, after trying all three Wi-Fi ways.",
                "step": "camera-video", "detail": link.get("detail")}
    if st in ("trying", "starting", "connected_no_video"):
        return {"stage": "warming", "line": "Camera warming up: %s." % (link.get("detail") or "trying the Wi-Fi ways")}
    return {"stage": "warming", "line": "Camera warming up."}
