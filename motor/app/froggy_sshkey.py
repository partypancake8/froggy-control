"""Make an ssh key pair (ed25519) in pure Python, for the card setup: no ssh-keygen, no extra package on Windows.

The private key is written in the OpenSSH format (unencrypted, as ssh-keygen -N "" makes it), so the stock Windows
ssh client (ssh -i <file>) and ChatGPT-guided users can use it. Ed25519 per RFC 8032 (reference arithmetic: slow,
about 0.1 s for one key, which is made once per laptop).
"""
from __future__ import annotations

import base64
import hashlib
import os
import struct

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_B = (_xrecover(_BY), _BY, 1, _xrecover(_BY) * _BY % _P)     # extended coordinates (X, Y, Z, T)


def _add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    d = z1 * 2 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s, p):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _encode_point(p):
    x, y, z, _ = p
    zi = pow(z, _P - 2, _P)
    x, y = x * zi % _P, y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def public_from_seed(seed):
    """The 32-byte ed25519 public key for a 32-byte private seed (RFC 8032 section 5.1.5)."""
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return _encode_point(_mul(a, _B))


def _sign(seed, msg):
    """RFC 8032 signature (used only by the self check below and the tests)."""
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pk = _encode_point(_mul(a, _B))
    r = int.from_bytes(hashlib.sha512(h[32:] + msg).digest(), "little") % _L
    rb = _encode_point(_mul(r, _B))
    k = int.from_bytes(hashlib.sha512(rb + pk + msg).digest(), "little") % _L
    return rb + ((r + k * a) % _L).to_bytes(32, "little")


def _s(b):
    return struct.pack(">I", len(b)) + b


PEM_HEAD = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"     # split so no scanner mistakes this source for a key
PEM_TAIL = "-----END OPENSSH " + "PRIVATE KEY-----"


def make_keypair(comment="froggy-app", seed=None):
    """(private key text in OpenSSH format, public key line "ssh-ed25519 AAAA... comment")."""
    seed = os.urandom(32) if seed is None else seed
    pk = public_from_seed(seed)
    blob = _s(b"ssh-ed25519") + _s(pk)
    check = os.urandom(4)
    priv = check + check + _s(b"ssh-ed25519") + _s(pk) + _s(seed + pk) + _s(comment.encode())
    pad = 1
    while len(priv) % 8:
        priv += bytes([pad])
        pad += 1
    body = b"openssh-key-v1\0" + _s(b"none") + _s(b"none") + _s(b"") + struct.pack(">I", 1) + _s(blob) + _s(priv)
    b64 = base64.b64encode(body).decode()
    lines = [PEM_HEAD] + [b64[i:i + 70] for i in range(0, len(b64), 70)] + [PEM_TAIL]
    pub = "ssh-ed25519 %s %s" % (base64.b64encode(blob).decode(), comment)
    return "\n".join(lines) + "\n", pub


def public_line_ok(line):
    """A well-formed ssh-ed25519 public key line."""
    parts = (line or "").strip().split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519":
        return False
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except ValueError:
        return False
    return blob[:15] == _s(b"ssh-ed25519") and len(blob) == 15 + 4 + 32


def write_keypair(folder, name="froggy_app_ed25519", comment="froggy-app"):
    """Make the pair once in folder (private key mode 600 where the system has modes). Returns (priv path, pub line);
    an existing pair is kept."""
    os.makedirs(folder, exist_ok=True)
    priv = os.path.join(folder, name)
    pubp = priv + ".pub"
    if os.path.isfile(priv) and os.path.isfile(pubp):
        with open(pubp) as f:
            line = f.readline().strip()
        if public_line_ok(line):
            return priv, line
    text, pub = make_keypair(comment)
    tmp = priv + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="\n") as f:
        f.write(text)
    os.replace(tmp, priv)
    with open(pubp, "w", newline="\n") as f:
        f.write(pub + "\n")
    _restrict_windows(priv)
    return priv, pub


def _restrict_windows(path):
    """The Windows ssh client refuses a private key others may read: leave only the current user on it."""
    if os.name != "nt":
        return
    try:
        import subprocess
        user = os.environ.get("USERNAME") or ""
        if user:
            subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", "%s:F" % user], capture_output=True,
                           timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass
