"""ThumbHash encoder (https://evanw.github.io/thumbhash/, public domain / MIT).

A ThumbHash is a 20-30 byte blurry placeholder that keeps the average colour, a few low
frequency components and the alpha channel; the client decodes it to a small image while the
real thumbnail loads. This is a straight port of the reference encoder: the input is an RGBA
image of at most 100 x 100 pixels, the output is the byte string stored in ``assets.thumbhash``.
Pure Python (about 40 ms for 100 x 100), no dependencies.
"""

import math

MAX_SIDE = 100


def _round(value: float) -> int:
    return math.floor(value + 0.5)  # JavaScript's Math.round, not banker's rounding


def _encode_channel(
    channel: list[float], nx: int, ny: int, w: int, h: int
) -> tuple[float, list[float], float]:
    dc = 0.0
    ac: list[float] = []
    scale = 0.0
    fx = [0.0] * w
    for cy in range(ny):
        cx = 0
        while cx * ny < nx * (ny - cy):
            for x in range(w):
                fx[x] = math.cos(math.pi / w * cx * (x + 0.5))
            f = 0.0
            for y in range(h):
                fy = math.cos(math.pi / h * cy * (y + 0.5))
                row = y * w
                for x in range(w):
                    f += channel[row + x] * fx[x] * fy
            f /= w * h
            if cx or cy:
                ac.append(f)
                scale = max(scale, abs(f))
            else:
                dc = f
            cx += 1
    if scale:
        ac = [0.5 + 0.5 / scale * f for f in ac]
    return dc, ac, scale


def rgba_to_thumbhash(w: int, h: int, rgba: bytes) -> bytes:
    if not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE) or len(rgba) != w * h * 4:
        raise ValueError("thumbhash input must be RGBA, at most 100 x 100")
    n = w * h
    avg_r = avg_g = avg_b = avg_a = 0.0
    for i in range(n):
        alpha = rgba[i * 4 + 3] / 255
        avg_r += alpha / 255 * rgba[i * 4]
        avg_g += alpha / 255 * rgba[i * 4 + 1]
        avg_b += alpha / 255 * rgba[i * 4 + 2]
        avg_a += alpha
    if avg_a:
        avg_r, avg_g, avg_b = avg_r / avg_a, avg_g / avg_a, avg_b / avg_a
    has_alpha = avg_a < n
    l_limit = 5 if has_alpha else 7
    lx = max(1, _round(l_limit * w / max(w, h)))
    ly = max(1, _round(l_limit * h / max(w, h)))
    lum: list[float] = []
    p: list[float] = []
    q: list[float] = []
    a: list[float] = []
    for i in range(n):
        alpha = rgba[i * 4 + 3] / 255
        r = avg_r * (1 - alpha) + alpha / 255 * rgba[i * 4]
        g = avg_g * (1 - alpha) + alpha / 255 * rgba[i * 4 + 1]
        b = avg_b * (1 - alpha) + alpha / 255 * rgba[i * 4 + 2]
        lum.append((r + g + b) / 3)
        p.append((r + g) / 2 - b)
        q.append(r - g)
        a.append(alpha)
    l_dc, l_ac, l_scale = _encode_channel(lum, max(3, lx), max(3, ly), w, h)
    p_dc, p_ac, p_scale = _encode_channel(p, 3, 3, w, h)
    q_dc, q_ac, q_scale = _encode_channel(q, 3, 3, w, h)
    a_dc, a_ac, a_scale = _encode_channel(a, 5, 5, w, h) if has_alpha else (1.0, [], 1.0)

    is_landscape = w > h
    header24 = (
        _round(63 * l_dc)
        | (_round(31.5 + 31.5 * p_dc) << 6)
        | (_round(31.5 + 31.5 * q_dc) << 12)
        | (_round(31 * l_scale) << 18)
        | (int(has_alpha) << 23)
    )
    header16 = (
        (ly if is_landscape else lx)
        | (_round(63 * p_scale) << 3)
        | (_round(63 * q_scale) << 9)
        | (int(is_landscape) << 15)
    )
    out = bytearray([header24 & 255, (header24 >> 8) & 255, header24 >> 16])
    out += bytes([header16 & 255, header16 >> 8])
    if has_alpha:
        out.append(_round(15 * a_dc) | (_round(15 * a_scale) << 4))
    nibbles = [_round(15 * f) for ac in (l_ac, p_ac, q_ac, a_ac if has_alpha else []) for f in ac]
    for i in range(0, len(nibbles), 2):
        low = nibbles[i]
        high = nibbles[i + 1] if i + 1 < len(nibbles) else 0
        out.append(low | (high << 4))
    return bytes(out)


def thumbhash_average_rgba(thumbhash: bytes) -> tuple[float, float, float, float]:
    """The average colour a hash encodes, each channel 0..1 (as in the reference decoder)."""
    header = thumbhash[0] | (thumbhash[1] << 8) | (thumbhash[2] << 16)
    lum = (header & 63) / 63
    p = ((header >> 6) & 63) / 31.5 - 1
    q = ((header >> 12) & 63) / 31.5 - 1
    has_alpha = bool(header >> 23)
    alpha = (thumbhash[5] & 15) / 15 if has_alpha else 1.0
    b = lum - 2 / 3 * p
    r = (3 * lum - b + q) / 2
    g = r - q
    return max(0.0, min(1.0, r)), max(0.0, min(1.0, g)), max(0.0, min(1.0, b)), alpha
