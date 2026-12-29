"""二维码生成（自己写的，不加第三方库）。字节模式、纠错等级 M、版本 1~15，够放 WiFi 名和密码。

按 ISO/IEC 18004 的标准做：数据编码 → Reed-Solomon 纠错 → 交错 → 放进矩阵 → 选罚分最低的掩码。
"""
from __future__ import annotations

from ..i18n import tr

# 纠错等级 M：版本 → (每块纠错码字数, [(块数, 每块数据码字数), ...])
_M = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]), 11: (30, [(1, 50), (4, 51)]), 12: (22, [(6, 36), (2, 37)]),
    13: (22, [(8, 37), (1, 38)]), 14: (24, [(4, 40), (5, 41)]), 15: (24, [(5, 41), (5, 42)]),
}
_ALIGN = {
    1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
    9: [6, 26, 46], 10: [6, 28, 50], 11: [6, 30, 54], 12: [6, 32, 58], 13: [6, 34, 62], 14: [6, 26, 46, 66],
    15: [6, 26, 48, 70],
}

# GF(256)，本原多项式 0x11D
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gmul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _gmul(g, _EXP[i])
        gen = nxt
    rem = [0] * n
    for d in data:
        f = d ^ rem[0]
        rem = rem[1:] + [0]
        for j in range(n):
            rem[j] ^= _gmul(gen[j + 1], f)
    return rem


def _bch(value: int, poly: int, bits: int) -> int:
    v = value << bits
    plen = poly.bit_length()
    while v.bit_length() >= plen:
        v ^= poly << (v.bit_length() - plen)
    return (value << bits) | v


def _codewords(data: bytes, ver: int) -> list[int]:
    ecn, groups = _M[ver]
    cap = sum(c * k for c, k in groups)
    bits = []

    def put(v, n):
        bits.extend((v >> (n - 1 - i)) & 1 for i in range(n))
    put(0b0100, 4)
    put(len(data), 8 if ver < 10 else 16)
    for b in data:
        put(b, 8)
    put(0, min(4, cap * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = [0xEC, 0x11]
    while len(cw) < cap:
        cw.append(pad[(len(cw) - len(bits) // 8) % 2])
    blocks, i = [], 0
    for c, k in groups:
        for _ in range(c):
            blocks.append(cw[i:i + k])
            i += k
    ecs = [_rs(b, ecn) for b in blocks]
    out = []
    for j in range(max(len(b) for b in blocks)):
        out += [b[j] for b in blocks if j < len(b)]
    for j in range(ecn):
        out += [e[j] for e in ecs]
    return out


def _capacity(ver):
    _, groups = _M[ver]
    return sum(c * k for c, k in groups) - (2 if ver < 10 else 3)


_MASKS = [
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0, lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]


def _base(ver):
    n = ver * 4 + 17
    m = [[None] * n for _ in range(n)]

    def finder(r, c):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = r + dr, c + dc
                if 0 <= rr < n and 0 <= cc < n:
                    m[rr][cc] = (0 <= dr <= 6 and dc in (0, 6)) or (0 <= dc <= 6 and dr in (0, 6)) or \
                        (2 <= dr <= 4 and 2 <= dc <= 4)
    finder(0, 0)
    finder(0, n - 7)
    finder(n - 7, 0)
    for i in range(8, n - 8):
        m[6][i] = m[i][6] = i % 2 == 0
    pos = _ALIGN[ver]
    for r in pos:
        for c in pos:
            if (r, c) in ((pos[0], pos[0]), (pos[0], pos[-1]), (pos[-1], pos[0])):
                continue  # 和三个大方块重叠的位置不放
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    m[r + dr][c + dc] = max(abs(dr), abs(dc)) != 1
    m[n - 8][8] = True  # 固定的黑点
    # 先占住格式信息和版本信息的位置
    for i in range(9):
        if m[8][i] is None:
            m[8][i] = False
        if m[i][8] is None:
            m[i][8] = False
    for i in range(8):
        m[8][n - 1 - i] = False
        if m[n - 1 - i][8] is None:
            m[n - 1 - i][8] = False
    if ver >= 7:
        for i in range(6):
            for j in range(3):
                m[i][n - 11 + j] = m[n - 11 + j][i] = False
    return m


def _place(m, cw, ver):
    n = len(m)
    bits = [(b >> (7 - i)) & 1 for b in cw for i in range(8)]
    fixed = [[v is not None for v in row] for row in m]
    k = 0
    c = n - 1
    up = True
    while c > 0:
        if c == 6:
            c -= 1
        for i in range(n):
            r = n - 1 - i if up else i
            for cc in (c, c - 1):
                if not fixed[r][cc]:
                    m[r][cc] = bool(bits[k]) if k < len(bits) else False
                    k += 1
        up = not up
        c -= 2
    return fixed


def _format(m, mask, ver):
    n = len(m)
    f = _bch((0b00 << 3) | mask, 0b10100110111, 10) ^ 0b101010000010010  # M 级的指示位是 00

    def bit(i):
        return bool((f >> i) & 1)
    for i in range(6):
        m[i][8] = bit(i)
    m[7][8] = bit(6)
    m[8][8] = bit(7)
    m[8][7] = bit(8)
    for i in range(9, 15):
        m[8][14 - i] = bit(i)
    for i in range(8):
        m[8][n - 1 - i] = bit(i)
    for i in range(8, 15):
        m[n - 15 + i][8] = bit(i)
    m[n - 8][8] = True
    if ver >= 7:
        v = _bch(ver, 0b1111100100101, 12)
        for i in range(18):
            b = bool((v >> i) & 1)
            r, c = i // 3, n - 11 + i % 3
            m[r][c] = m[c][r] = b


def _penalty(m):
    n = len(m)
    p = 0
    for grid in (m, [list(x) for x in zip(*m)]):
        for row in grid:
            run, last = 0, None
            for v in row:
                if v == last:
                    run += 1
                else:
                    if run >= 5:
                        p += run - 2
                    run, last = 1, v
            if run >= 5:
                p += run - 2
            s = "".join("1" if v else "0" for v in row)
            p += 40 * (s.count("10111010000") + s.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            v = m[r][c]
            if v == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                p += 3
    dark = sum(v for row in m for v in row)
    p += abs(dark * 20 // (n * n) - 10) * 10
    return p


def encode(text: str, mask: int | None = None) -> list[list[bool]]:
    """文字 → 二维码矩阵（True 是黑）。太长放不下抛 ValueError。"""
    data = text.encode("utf-8")
    ver = next((v for v in _M if len(data) <= _capacity(v)), None)
    if ver is None:
        raise ValueError(tr("modules.qr.1"))
    cw = _codewords(data, ver)
    best = None
    for k in ([mask] if mask is not None else range(8)):
        m = _base(ver)
        fixed = _place(m, cw, ver)
        fn = _MASKS[k]
        for r in range(len(m)):
            for c in range(len(m)):
                if not fixed[r][c] and fn(r, c):
                    m[r][c] = not m[r][c]
        _format(m, k, ver)
        sc = _penalty(m)
        if best is None or sc < best[0]:
            best = (sc, m)
    return best[1]


def svg(text: str, scale: int = 8, border: int = 4) -> str:
    m = encode(text)
    n = len(m)
    size = (n + border * 2) * scale
    path = "".join(f"M{(c + border) * scale},{(r + border) * scale}h{scale}v{scale}h-{scale}z"
                   for r in range(n) for c in range(n) if m[r][c])
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}" '
            f'shape-rendering="crispEdges"><rect width="100%" height="100%" fill="#fff"/>'
            f'<path d="{path}" fill="#000"/></svg>')
