"""移动端 DNS 兜底：系统解析器抖动时，直接用 UDP 问公共 DNS 并缓存结果。"""
import random
import socket
import struct
import time

_SERVERS = ["223.5.5.5", "119.29.29.29", "8.8.8.8"]
_cache = {}
_TTL = 300


def _ask(server, name, timeout=3.0):
    tid = random.randint(0, 0xFFFF)
    q = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    for part in name.split("."):
        if not part:
            continue
        b = part.encode("idna")
        q += bytes([len(b)]) + b
    q += b"\x00" + struct.pack(">HH", 1, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(q, (server, 53))
        data, _ = s.recvfrom(2048)
    finally:
        s.close()
    if len(data) < 12 or data[:2] != q[:2]:
        return None
    ancount = struct.unpack(">H", data[6:8])[0]
    if not ancount:
        return None
    # 跳过问题段
    i = 12
    while i < len(data) and data[i]:
        i += data[i] + 1
    i += 5
    for _ in range(ancount):
        if i + 10 > len(data):
            break
        # 名字可能带压缩指针
        if data[i] & 0xC0 == 0xC0:
            i += 2
        else:
            while i < len(data) and data[i]:
                i += data[i] + 1
            i += 1
        rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", data[i:i + 10])
        i += 10
        if rtype == 1 and rdlen == 4:
            return socket.inet_ntoa(data[i:i + 4])
        i += rdlen
    return None


def resolve(host):
    """返回 IPv4 字符串；失败返回 None。结果缓存 5 分钟。"""
    now = time.time()
    hit = _cache.get(host)
    if hit and now - hit[1] < _TTL:
        return hit[0]
    for srv in _SERVERS:
        try:
            ip = _ask(srv, host)
        except (OSError, socket.timeout):
            continue
        if ip:
            _cache[host] = (ip, now)
            return ip
    return None


_installed = False


def install():
    """让 socket.getaddrinfo 在系统解析失败时自动回落到本模块。"""
    global _installed
    if _installed:
        return
    _installed = True
    orig = socket.getaddrinfo

    def patched(host, port, *a, **kw):
        try:
            return orig(host, port, *a, **kw)
        except socket.gaierror:
            ip = resolve(host) if isinstance(host, str) else None
            if not ip:
                raise
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    socket.getaddrinfo = patched
