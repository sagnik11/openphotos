"""UUIDv7 generation (03 section 8: primary keys are UUIDv7).

Python 3.11 and 3.12 have no ``uuid.uuid7``; 3.14 does. This follows RFC 9562:
48-bit Unix millisecond timestamp, version 7, 74 random bits, variant 10.
"""

import os
import time
import uuid


def uuid7() -> uuid.UUID:
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")  # 80 bits
    value = (ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= ((rand >> 68) & 0xFFF) << 64  # rand_a (12 bits)
    value |= 0b10 << 62
    value |= rand & ((1 << 62) - 1)  # rand_b (62 bits)
    return uuid.UUID(int=value)
