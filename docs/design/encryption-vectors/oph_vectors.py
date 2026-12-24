#!/usr/bin/env python3
"""Reference model and test-vector generator for the OpenPhotos object format (OPHE v1).

This is the executable companion of docs/design/encryption.md. It is a specification aid,
NOT the server implementation: the encryption library (backlog OP-018) must be written
separately under server/ and must reproduce vectors.json from its own code. If the design
changes during review, change this script, regenerate vectors.json, and update the document.

Usage (Python 3.11+, `pip install cryptography`):

    python oph_vectors.py generate   # writes vectors.json next to this file
    python oph_vectors.py check      # recomputes everything and compares with vectors.json
    python oph_vectors.py bench      # rough single-core throughput on this machine

Every value is derived from fixed inputs in FIXED below. Nothing here is random, so the
output is byte-for-byte reproducible. Production code draws keys and nonces from os.urandom.

The only primitives used are AES-256-GCM, HKDF-SHA256 and SHA-256 from `cryptography` and
hashlib. Nothing cryptographic is implemented here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# --- Constants (section 4 of the design) ---------------------------------------------------

MAGIC = b"OPHE"
FORMAT_VERSION = 1
ALG_AES256GCM_HKDF_STREAM = 1
DEFAULT_LOG2_CHUNK = 16  # 64 KiB plaintext chunks; writers MUST use this in v1
MIN_LOG2_CHUNK, MAX_LOG2_CHUNK = 12, 20  # readers accept 4 KiB .. 1 MiB
TAG_LEN = 16
FIXED_HEADER_LEN = 48
HEADER_LEN = 108  # fixed header 48 + wrap nonce 12 + wrapped DEK 48
MAX_PLAINTEXT = 1 << 40  # 1 TiB per object

ROLES = {
    "original": 0x01,
    "thumb256": 0x02,
    "preview2048": 0x03,
    "video720": 0x04,
    "poster": 0x05,
    "facecrop": 0x06,
    "db_backup": 0x40,
}
KEK_LIBRARY = 0x01
KEK_SYSTEM = 0x02

L_DEK_WRAP = b"OpenPhotos/v1/dek-wrap"
L_PAYLOAD = b"OpenPhotos/v1/payload-key"
L_MK_WRAP = b"OpenPhotos/v1/master/key-wrap"
L_MK_SECRETS = b"OpenPhotos/v1/master/secrets"
L_MK_ID = b"OpenPhotos/v1/master/key-id"
L_KEK_WRAP = b"OpenPhotos/v1/kek-wrap"
L_SECRET = b"OpenPhotos/v1/secret"
L_KIT = b"OpenPhotos/v1/recovery-kit"
L_VECTOR_KEY = b"OpenPhotos/v1/vector-key"
L_VECTOR = b"OpenPhotos/v1/vector"
KIT_PREFIX = "OPK1"
WRAPPED_KEY_VERSION = 0x01
SECRET_BLOB_VERSION = 0x01


class FormatError(ValueError):
    """Structural problem: wrong magic, unknown field, non-canonical chunking, mismatch."""


class AuthError(ValueError):
    """A GCM tag did not verify: wrong key, wrong AAD, or modified bytes."""


# --- Key derivation (section 3) ------------------------------------------------------------


def hkdf(ikm: bytes, info: bytes, length: int = 32) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=info).derive(ikm)


@dataclass(frozen=True)
class MasterKeys:
    key_wrap: bytes
    secrets: bytes
    key_id: bytes  # 8 bytes, public fingerprint

    @classmethod
    def from_master(cls, mk: bytes) -> MasterKeys:
        if len(mk) != 32:
            raise ValueError("master key must be 32 bytes")
        return cls(hkdf(mk, L_MK_WRAP), hkdf(mk, L_MK_SECRETS), hkdf(mk, L_MK_ID, 8))


def _kek_wrap_aad(prefix: bytes, instance_id: bytes, kind: int, owner_id: bytes, version: int) -> bytes:
    return L_KEK_WRAP + prefix + instance_id + bytes([kind]) + owner_id + struct.pack(">I", version)


def wrap_kek(mks: MasterKeys, nonce: bytes, kek: bytes, *, instance_id: bytes, kind: int,
             owner_id: bytes, version: int) -> bytes:
    """Wrap a library key or the system key under the master key. Returns 69 bytes."""
    prefix = bytes([WRAPPED_KEY_VERSION]) + mks.key_id
    aad = _kek_wrap_aad(prefix, instance_id, kind, owner_id, version)
    return prefix + nonce + AESGCM(mks.key_wrap).encrypt(nonce, kek, aad)


def unwrap_kek(mks: MasterKeys, blob: bytes, *, instance_id: bytes, kind: int,
               owner_id: bytes, version: int) -> bytes:
    if len(blob) != 69 or blob[0] != WRAPPED_KEY_VERSION:
        raise FormatError("wrapped key: bad length or version")
    if blob[1:9] != mks.key_id:
        raise FormatError("wrapped key was made with a different master key")
    aad = _kek_wrap_aad(blob[:9], instance_id, kind, owner_id, version)
    try:
        return AESGCM(mks.key_wrap).decrypt(blob[9:21], blob[21:], aad)
    except InvalidTag as e:
        raise AuthError("wrapped key failed authentication") from e


def _secret_aad(prefix: bytes, instance_id: bytes, name: str) -> bytes:
    n = name.encode()
    return L_SECRET + prefix + instance_id + struct.pack(">H", len(n)) + n


def seal_secret(mks: MasterKeys, nonce: bytes, plaintext: bytes, *, instance_id: bytes, name: str) -> bytes:
    prefix = bytes([SECRET_BLOB_VERSION]) + mks.key_id
    return prefix + nonce + AESGCM(mks.secrets).encrypt(nonce, plaintext, _secret_aad(prefix, instance_id, name))


def open_secret(mks: MasterKeys, blob: bytes, *, instance_id: bytes, name: str) -> bytes:
    if len(blob) < 9 + 12 + TAG_LEN or blob[0] != SECRET_BLOB_VERSION or blob[1:9] != mks.key_id:
        raise FormatError("secret blob: bad version, length or master key id")
    try:
        return AESGCM(mks.secrets).decrypt(blob[9:21], blob[21:], _secret_aad(blob[:9], instance_id, name))
    except InvalidTag as e:
        raise AuthError("secret failed authentication") from e


# --- Recovery kit (section 6.2) ------------------------------------------------------------


def _vector_aad(prefix: bytes, library_id: bytes, kind: int, row_id: bytes, part: int, model: str) -> bytes:
    m = model.encode()
    return L_VECTOR + prefix + library_id + bytes([kind]) + row_id + bytes([part]) + struct.pack(">H", len(m)) + m


def seal_vector(lk: bytes, nonce: bytes, vector: bytes, *, library_id: bytes, version: int, kind: int,
                row_id: bytes, part: int, model: str) -> bytes:
    prefix = b"\x01" + struct.pack(">I", version)
    aad = _vector_aad(prefix, library_id, kind, row_id, part, model)
    return prefix + nonce + AESGCM(hkdf(lk, L_VECTOR_KEY)).encrypt(nonce, vector, aad)


def open_vector(lk: bytes, blob: bytes, *, library_id: bytes, version: int, kind: int, row_id: bytes, part: int,
                model: str) -> bytes:
    prefix = b"\x01" + struct.pack(">I", version)
    if blob[:5] != prefix:
        raise ValueError("bad version")
    aad = _vector_aad(prefix, library_id, kind, row_id, part, model)
    return AESGCM(hkdf(lk, L_VECTOR_KEY)).decrypt(blob[5:17], blob[17:], aad)


def kit_encode(mk: bytes) -> str:
    body = bytes([1]) + mk
    payload = body + hashlib.sha256(L_KIT + body).digest()[:4]
    b32 = base64.b32encode(payload).decode().rstrip("=")
    return KIT_PREFIX + "-" + "-".join(b32[i : i + 5] for i in range(0, len(b32), 5))


def kit_decode(text: str) -> bytes:
    s = "".join(text.split()).upper().replace("-", "")
    if not s.startswith(KIT_PREFIX):
        raise FormatError("not an OpenPhotos recovery kit string")
    s = s[len(KIT_PREFIX) :]
    if len(s) != 60:
        raise FormatError("recovery kit string has the wrong length")
    payload = base64.b32decode(s + "=" * 4)
    if base64.b32encode(payload).decode().rstrip("=") != s:
        raise FormatError("non-canonical base32")
    body, check = payload[:33], payload[33:]
    if body[0] != 1 or hashlib.sha256(L_KIT + body).digest()[:4] != check:
        raise FormatError("recovery kit checksum mismatch (typo?)")
    return body[1:]


# --- Object format (section 4) -------------------------------------------------------------


@dataclass(frozen=True)
class Header:
    log2_chunk: int
    role: int
    owner_id: bytes  # library id, or instance id for the system key
    object_id: bytes
    kek_version: int
    kek_kind: int
    wrap_nonce: bytes
    wrapped_dek: bytes

    def fixed(self) -> bytes:
        return (MAGIC + bytes([FORMAT_VERSION, ALG_AES256GCM_HKDF_STREAM, self.log2_chunk, self.role])
                + self.owner_id + self.object_id + struct.pack(">I", self.kek_version)
                + bytes([self.kek_kind]) + b"\x00\x00\x00")

    def encode(self) -> bytes:
        return self.fixed() + self.wrap_nonce + self.wrapped_dek

    @property
    def chunk_size(self) -> int:
        return 1 << self.log2_chunk


def parse_header(h: bytes) -> Header:
    if len(h) < HEADER_LEN:
        raise FormatError("short header")
    if h[0:4] != MAGIC:
        raise FormatError("bad magic")
    if h[4] != FORMAT_VERSION:
        raise FormatError(f"unsupported format version {h[4]}")
    if h[5] != ALG_AES256GCM_HKDF_STREAM:
        raise FormatError(f"unsupported algorithm {h[5]}")
    if not MIN_LOG2_CHUNK <= h[6] <= MAX_LOG2_CHUNK:
        raise FormatError("chunk size out of range")
    if h[7] not in ROLES.values():
        raise FormatError("unknown role")
    (kek_version,) = struct.unpack(">I", h[40:44])
    if h[44] not in (KEK_LIBRARY, KEK_SYSTEM) or h[45:48] != b"\x00\x00\x00" or kek_version == 0:
        raise FormatError("bad key fields or non-zero reserved bytes")
    return Header(h[6], h[7], h[8:24], h[24:40], kek_version, h[44], h[48:60], h[60:108])


def payload_key(dek: bytes, fixed: bytes) -> bytes:
    return hkdf(dek, L_PAYLOAD + fixed)


def chunk_nonce(index: int, final: bool) -> bytes:
    return b"\x00" * 7 + struct.pack(">I", index) + (b"\x01" if final else b"\x00")


def n_chunks(plaintext_len: int, chunk: int) -> int:
    return max(1, -(-plaintext_len // chunk))


def ciphertext_len(plaintext_len: int, chunk: int) -> int:
    return HEADER_LEN + plaintext_len + TAG_LEN * n_chunks(plaintext_len, chunk)


def plaintext_len(ct_len: int, chunk: int) -> int:
    """Inverse of ciphertext_len; raises FormatError for a length no valid object has."""
    body = ct_len - HEADER_LEN
    if body < TAG_LEN:
        raise FormatError("object shorter than header + one tag")
    n = -(-body // (chunk + TAG_LEN))
    last = body - (n - 1) * (chunk + TAG_LEN)
    if n > 1 and last <= TAG_LEN:
        raise FormatError("non-canonical: empty final chunk after a full chunk")
    return body - n * TAG_LEN


def make_header(lk: bytes, dek: bytes, wrap_nonce: bytes, *, role: str, owner_id: bytes,
                object_id: bytes, kek_version: int, kek_kind: int = KEK_LIBRARY,
                log2_chunk: int = DEFAULT_LOG2_CHUNK) -> Header:
    h = Header(log2_chunk, ROLES[role], owner_id, object_id, kek_version, kek_kind, wrap_nonce, b"")
    wrapped = AESGCM(lk).encrypt(wrap_nonce, dek, L_DEK_WRAP + h.fixed())
    return Header(log2_chunk, ROLES[role], owner_id, object_id, kek_version, kek_kind, wrap_nonce, wrapped)


def unwrap_dek(lk: bytes, h: Header) -> bytes:
    try:
        return AESGCM(lk).decrypt(h.wrap_nonce, h.wrapped_dek, L_DEK_WRAP + h.fixed())
    except InvalidTag as e:
        raise AuthError("data key failed to unwrap: wrong library key or modified header") from e


def encrypt_chunks(h: Header, dek: bytes, plaintext: bytes) -> list[bytes]:
    c = h.chunk_size
    if len(plaintext) > MAX_PLAINTEXT:
        raise FormatError("object too large")
    pk = AESGCM(payload_key(dek, h.fixed()))
    hb = h.encode()
    n = n_chunks(len(plaintext), c)
    return [pk.encrypt(chunk_nonce(i, i == n - 1), plaintext[i * c : (i + 1) * c], hb) for i in range(n)]


def encrypt_object(h: Header, dek: bytes, plaintext: bytes) -> bytes:
    return h.encode() + b"".join(encrypt_chunks(h, dek, plaintext))


@dataclass(frozen=True)
class Expect:
    """What the caller (database row or bucket key) says this object must be."""

    role: str
    owner_id: bytes
    object_id: bytes
    kek_version: int
    kek_kind: int = KEK_LIBRARY


def check_expectation(h: Header, e: Expect) -> None:
    if (h.role, h.owner_id, h.object_id, h.kek_version, h.kek_kind) != (
        ROLES[e.role], e.owner_id, e.object_id, e.kek_version, e.kek_kind,
    ):
        raise FormatError("header does not match the object that was requested")


def decrypt_object(lk: bytes, ct: bytes, expect: Expect) -> bytes:
    h = parse_header(ct[:HEADER_LEN])
    check_expectation(h, expect)
    c = h.chunk_size
    pt_len = plaintext_len(len(ct), c)
    n = n_chunks(pt_len, c)
    pk = AESGCM(payload_key(unwrap_dek(lk, h), h.fixed()))
    hb = h.encode()
    out = []
    for i in range(n):
        start = HEADER_LEN + i * (c + TAG_LEN)
        try:
            out.append(pk.decrypt(chunk_nonce(i, i == n - 1), ct[start : start + c + TAG_LEN], hb))
        except InvalidTag as e:
            raise AuthError(f"chunk {i} failed authentication") from e
    return b"".join(out)


@dataclass(frozen=True)
class RangePlan:
    first_chunk: int
    last_chunk: int
    ct_start: int  # inclusive byte offset in the stored object
    ct_end: int  # inclusive
    skip: int  # plaintext bytes to drop from the first decrypted chunk
    length: int  # plaintext bytes to return


def plan_range(a: int, b: int, pt_len: int, log2_chunk: int) -> RangePlan:
    """Map an inclusive plaintext byte range to the ciphertext bytes to fetch."""
    if not 0 <= a <= b < pt_len:
        raise ValueError("unsatisfiable range")
    c = 1 << log2_chunk
    i0, i1 = a // c, b // c
    ct_start = HEADER_LEN + i0 * (c + TAG_LEN)
    ct_end = min(HEADER_LEN + (i1 + 1) * (c + TAG_LEN), ciphertext_len(pt_len, c)) - 1
    return RangePlan(i0, i1, ct_start, ct_end, a - i0 * c, b - a + 1)


def decrypt_range(lk: bytes, header: bytes, fetched: bytes, plan: RangePlan, pt_len: int) -> bytes:
    """Decrypt only the fetched chunks. `header` comes from the database, not the bucket."""
    h = parse_header(header)
    c = h.chunk_size
    n = n_chunks(pt_len, c)
    pk = AESGCM(payload_key(unwrap_dek(lk, h), h.fixed()))
    out = []
    for k, i in enumerate(range(plan.first_chunk, plan.last_chunk + 1)):
        piece = fetched[k * (c + TAG_LEN) : (k + 1) * (c + TAG_LEN)]
        try:
            out.append(pk.decrypt(chunk_nonce(i, i == n - 1), piece, h.encode()))
        except InvalidTag as e:
            raise AuthError(f"chunk {i} failed authentication") from e
    return b"".join(out)[plan.skip : plan.skip + plan.length]


# --- Fixed inputs for the vectors ----------------------------------------------------------


def hx(s: str) -> bytes:
    return bytes.fromhex(s.replace(" ", ""))


def uid(s: str) -> bytes:
    return uuid.UUID(s).bytes


FIXED = {
    "master_key": hx("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"),
    "instance_id": uid("01940000-0000-7000-8000-000000000001"),
    "library_id": uid("01940000-0000-7000-8000-0000000000a1"),
    "other_library_id": uid("01940000-0000-7000-8000-0000000000a2"),
    "library_key_v1": hx("a0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebf"),
    "library_key_v2": hx("c0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedf"),
    "system_key_v1": hx("e0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"),
    "kek_wrap_nonce": hx("101112131415161718191a1b"),
    "secret_nonce": hx("202122232425262728292a2b"),
    "storage_config_id": "01940000-0000-7000-8000-0000000000c1",
    "credentials_json": b'{"access_key_id":"AKIAEXAMPLEEXAMPLE","secret_access_key":"example/not-a-real-secret"}',
}


def obj_id(n: int) -> bytes:
    return uid(f"01940000-0000-7000-8000-{n:012x}")


def dek_for(n: int) -> bytes:
    return hashlib.sha256(b"test DEK %d" % n).digest()  # test only; production uses os.urandom(32)


def wrap_nonce_for(n: int) -> bytes:
    return hashlib.sha256(b"test wrap nonce %d" % n).digest()[:12]


def pattern(length: int) -> bytes:
    return bytes(i % 251 for i in range(length))


OBJECT_CASES = [
    # (name, object n, role, plaintext, log2_chunk, full_hex)
    ("empty", 1, "thumb256", b"", 16, True),
    ("short", 2, "original", b"OpenPhotos test vector: hello, bucket.", 16, True),
    ("small-chunks-3", 3, "preview2048", pattern(2 * 4096 + 100), 12, True),
    ("exact-2-chunks", 4, "original", pattern(2 * 65536), 16, False),
    ("three-chunks", 5, "video720", pattern(2 * 65536 + 1000), 16, False),
]


def build_object(case):
    name, n, role, pt, log2, _ = case
    lk = FIXED["library_key_v1"]
    h = make_header(lk, dek_for(n), wrap_nonce_for(n), role=role, owner_id=FIXED["library_id"],
                    object_id=obj_id(n), kek_version=1, log2_chunk=log2)
    return h, encrypt_object(h, dek_for(n), pt)


def expect_for(case) -> Expect:
    return Expect(case[2], FIXED["library_id"], obj_id(case[1]), 1)


# --- Vector generation ---------------------------------------------------------------------


def generate() -> dict:
    mk = FIXED["master_key"]
    mks = MasterKeys.from_master(mk)
    inst, lib = FIXED["instance_id"], FIXED["library_id"]
    v: dict = {
        "_comment": "Generated by oph_vectors.py. Reference vectors for OPHE v1. The OP-018 "
        "implementation must reproduce every value from its own code; regenerate after any "
        "design change.",
        "format": "OPHE v1",
        "inputs": {
            "master_key": mk.hex(),
            "instance_id": inst.hex(),
            "library_id": lib.hex(),
            "library_key_v1": FIXED["library_key_v1"].hex(),
            "library_key_v2": FIXED["library_key_v2"].hex(),
            "system_key_v1": FIXED["system_key_v1"].hex(),
            "kek_wrap_nonce": FIXED["kek_wrap_nonce"].hex(),
            "secret_nonce": FIXED["secret_nonce"].hex(),
            "dek_rule": "SHA-256('test DEK %d' % n)",
            "wrap_nonce_rule": "SHA-256('test wrap nonce %d' % n)[:12]",
            "object_id_rule": "UUID 01940000-0000-7000-8000-<n as 12 hex digits>",
            "pattern_rule": "byte i = i mod 251",
        },
    }
    v["master"] = {
        "key_wrap_subkey": mks.key_wrap.hex(),
        "secrets_subkey": mks.secrets.hex(),
        "master_key_id": mks.key_id.hex(),
        "recovery_kit": kit_encode(mk),
    }
    lk_wrapped = wrap_kek(mks, FIXED["kek_wrap_nonce"], FIXED["library_key_v1"], instance_id=inst,
                          kind=KEK_LIBRARY, owner_id=lib, version=1)
    sk_wrapped = wrap_kek(mks, FIXED["kek_wrap_nonce"], FIXED["system_key_v1"], instance_id=inst,
                          kind=KEK_SYSTEM, owner_id=inst, version=1)
    v["wrapped_keys"] = {"library_key_v1": lk_wrapped.hex(), "system_key_v1": sk_wrapped.hex()}
    sc_name = "storage_config.credentials:" + FIXED["storage_config_id"]
    sealed = seal_secret(mks, FIXED["secret_nonce"], FIXED["credentials_json"], instance_id=inst, name=sc_name)
    v["secret"] = {"name": sc_name, "plaintext": FIXED["credentials_json"].decode(), "blob": sealed.hex()}

    objs = []
    for case in OBJECT_CASES:
        name, n, role, pt, log2, full = case
        h, ct = build_object(case)
        c = 1 << log2
        nch = n_chunks(len(pt), c)
        assert decrypt_object(FIXED["library_key_v1"], ct, expect_for(case)) == pt
        entry = {
            "name": name,
            "role": role,
            "object_id": str(uuid.UUID(bytes=obj_id(n))),
            "log2_chunk": log2,
            "dek": dek_for(n).hex(),
            "plaintext_len": len(pt),
            "plaintext_sha256": hashlib.sha256(pt).hexdigest(),
            "header": h.encode().hex(),
            "payload_key": payload_key(dek_for(n), h.fixed()).hex(),
            "chunks": nch,
            "ciphertext_len": len(ct),
            "ciphertext_sha256": hashlib.sha256(ct).hexdigest(),
            "chunk_tags": [
                ct[HEADER_LEN + i * (c + TAG_LEN) : HEADER_LEN + i * (c + TAG_LEN) + min(c, len(pt) - i * c) + TAG_LEN][-TAG_LEN:].hex()
                for i in range(nch)
            ],
        }
        if full:
            entry["plaintext"] = pt.hex()
            entry["ciphertext"] = ct.hex()
        objs.append(entry)
    v["objects"] = objs

    # A range read across the chunk 0 / chunk 1 boundary of "three-chunks".
    case = OBJECT_CASES[4]
    h, ct = build_object(case)
    pt = case[3]
    plan = plan_range(65530, 65545, len(pt), 16)
    got = decrypt_range(FIXED["library_key_v1"], h.encode(), ct[plan.ct_start : plan.ct_end + 1], plan, len(pt))
    assert got == pt[65530:65546]
    v["range"] = {
        "object": "three-chunks",
        "plaintext_range": "bytes=65530-65545",
        "first_chunk": plan.first_chunk,
        "last_chunk": plan.last_chunk,
        "ciphertext_range": f"bytes={plan.ct_start}-{plan.ct_end}",
        "skip": plan.skip,
        "length": plan.length,
        "plaintext": got.hex(),
    }
    tail = plan_range(len(pt) - 10, len(pt) - 1, len(pt), 16)
    v["range_tail"] = {
        "object": "three-chunks",
        "plaintext_range": f"bytes={len(pt) - 10}-{len(pt) - 1}",
        "ciphertext_range": f"bytes={tail.ct_start}-{tail.ct_end}",
        "first_chunk": tail.first_chunk,
        "skip": tail.skip,
    }
    v["vectors"] = vector_cases()
    v["negative"] = run_negative()
    return v


VECTOR_CASES = [
    # (name, library key, version, kind (1 asset, 2 face), row n, part, model, floats)
    ("photo", "library_key_v1", 1, 1, 11, 0, "test-image-model", (1.0, 0.0, -0.5, 0.25)),
    ("video-frame-2", "library_key_v2", 2, 1, 12, 2, "test-image-model", (0.0, -1.0)),
    ("face", "library_key_v1", 1, 2, 13, 0, "test-face-model", (0.6, 0.8)),
]


def vector_cases() -> list[dict]:
    out = []
    for name, key, version, kind, n, part, model, floats in VECTOR_CASES:
        plain = struct.pack(f"<{len(floats)}e", *floats)
        nonce = wrap_nonce_for(n)
        where = dict(library_id=FIXED["library_id"], version=version, kind=kind, row_id=obj_id(n), part=part,
                     model=model)
        sealed = seal_vector(FIXED[key], nonce, plain, **where)
        assert open_vector(FIXED[key], sealed, **where) == plain
        for moved in ({"row_id": obj_id(99)}, {"part": part + 1}, {"kind": 3 - kind}, {"model": model + "2"},
                      {"library_id": FIXED["instance_id"]}):
            try:
                open_vector(FIXED[key], sealed, **{**where, **moved})
            except InvalidTag:
                continue
            raise AssertionError(f"{name}: opened with another {moved}")
        out.append({"name": name, "library_key": key, "version": version, "kind": kind,
                    "row_id": str(uuid.UUID(bytes=obj_id(n))), "part": part, "model": model,
                    "nonce": nonce.hex(), "subkey": hkdf(FIXED[key], L_VECTOR_KEY).hex(),
                    "plaintext": plain.hex(), "sealed": sealed.hex()})
    return out


# --- Negative tests ------------------------------------------------------------------------


def _flip(b: bytes, i: int) -> bytes:
    a = bytearray(b)
    a[i] ^= 0x01
    return bytes(a)


def run_negative() -> list[dict]:
    lk1, lk2 = FIXED["library_key_v1"], FIXED["library_key_v2"]
    case3 = OBJECT_CASES[4]  # three chunks of 64 KiB, last one partial
    case2 = OBJECT_CASES[3]  # exactly two full chunks
    h3, ct3 = build_object(case3)
    h2, ct2 = build_object(case2)
    e3, e2 = expect_for(case3), expect_for(case2)
    c = 65536 + TAG_LEN
    ch = [ct3[HEADER_LEN + i * c : HEADER_LEN + (i + 1) * c] for i in range(3)]

    # Another object under the same library key, for splicing.
    other_case = ("other", 6, "video720", pattern(2 * 65536 + 1000)[::-1], 16, False)
    ho, cto = build_object(other_case)

    # A non-canonical encoding: two full non-final chunks plus an empty final chunk,
    # produced by a deliberately wrong encoder. Tags verify; the structure must not.
    pk2 = AESGCM(payload_key(dek_for(4), h2.fixed()))
    pt2 = case2[3]
    bad_tail = h2.encode() + b"".join(
        [pk2.encrypt(chunk_nonce(0, False), pt2[:65536], h2.encode()),
         pk2.encrypt(chunk_nonce(1, False), pt2[65536:], h2.encode()),
         pk2.encrypt(chunk_nonce(2, True), b"", h2.encode())])

    # Chunk 0 marked final in a two-chunk object.
    bad_flag = h2.encode() + b"".join(
        [pk2.encrypt(chunk_nonce(0, True), pt2[:65536], h2.encode()),
         pk2.encrypt(chunk_nonce(1, True), pt2[65536:], h2.encode())])

    # Same object id re-encrypted later under library key v2 (lazy re-key); an attacker
    # serves the old v1 ciphertext. The database header (v2) must reject it.
    h3v2 = make_header(lk2, dek_for(55), wrap_nonce_for(55), role="video720",
                       owner_id=FIXED["library_id"], object_id=obj_id(5), kek_version=2)

    def header_with(**kw) -> bytes:
        fields = dict(log2_chunk=h3.log2_chunk, role=h3.role, owner_id=h3.owner_id,
                      object_id=h3.object_id, kek_version=h3.kek_version, kek_kind=h3.kek_kind,
                      wrap_nonce=h3.wrap_nonce, wrapped_dek=h3.wrapped_dek)
        fields.update(kw)
        return Header(**fields).encode()

    cases = [
        ("bit flip in fixed header (role byte)", lambda: decrypt_object(lk1, _flip(ct3, 7), e3)),
        ("role changed to another valid role", lambda: decrypt_object(
            lk1, header_with(role=ROLES["original"]) + ct3[HEADER_LEN:], Expect("original", e3.owner_id, e3.object_id, 1))),
        ("object id changed in header", lambda: decrypt_object(
            lk1, header_with(object_id=obj_id(99)) + ct3[HEADER_LEN:], Expect("video720", e3.owner_id, obj_id(99), 1))),
        ("library id changed in header", lambda: decrypt_object(
            lk1, header_with(owner_id=FIXED["other_library_id"]) + ct3[HEADER_LEN:],
            Expect("video720", FIXED["other_library_id"], e3.object_id, 1))),
        ("key version changed in header", lambda: decrypt_object(
            lk1, header_with(kek_version=2) + ct3[HEADER_LEN:], Expect("video720", e3.owner_id, e3.object_id, 2))),
        ("bit flip in wrapped data key", lambda: decrypt_object(lk1, _flip(ct3, 70), e3)),
        ("wrong library key (v2 for a v1 object)", lambda: decrypt_object(lk2, ct3, e3)),
        ("non-zero reserved byte", lambda: decrypt_object(lk1, _flip(ct3, 46), e3)),
        ("bad magic", lambda: decrypt_object(lk1, _flip(ct3, 0), e3)),
        ("bit flip in chunk 1 body", lambda: decrypt_object(lk1, _flip(ct3, HEADER_LEN + c + 10), e3)),
        ("bit flip in final tag", lambda: decrypt_object(lk1, _flip(ct3, len(ct3) - 1), e3)),
        ("truncate: drop final chunk", lambda: decrypt_object(lk1, ct3[: HEADER_LEN + 2 * c], e3)),
        ("truncate: inside final chunk", lambda: decrypt_object(lk1, ct3[:-100], e3)),
        ("truncate: exact two-chunk object to one chunk", lambda: decrypt_object(lk1, ct2[: HEADER_LEN + c], e2)),
        ("truncate: header only", lambda: decrypt_object(lk1, ct3[:HEADER_LEN], e3)),
        ("reorder: swap chunks 0 and 1", lambda: decrypt_object(lk1, h3.encode() + ch[1] + ch[0] + ch[2], e3)),
        ("extend: duplicate chunk 1", lambda: decrypt_object(lk1, h3.encode() + ch[0] + ch[1] + ch[1] + ch[2], e3)),
        ("splice: chunk 1 from another object", lambda: decrypt_object(
            lk1, h3.encode() + ch[0] + cto[HEADER_LEN + c : HEADER_LEN + 2 * c] + ch[2], e3)),
        ("swap: other object served under this object's key", lambda: decrypt_object(lk1, cto, e3)),
        ("swap with database header: chunks of another object", lambda: decrypt_range(
            lk1, h3.encode(), cto[HEADER_LEN:], plan_range(0, len(case3[3]) - 1, len(case3[3]), 16), len(case3[3]))),
        ("non-canonical: extra empty final chunk", lambda: decrypt_object(lk1, bad_tail, e2)),
        ("chunk 0 marked final in a two-chunk object", lambda: decrypt_object(lk1, bad_flag, e2)),
        ("rollback: old v1 ciphertext against the v2 database header", lambda: decrypt_range(
            lk2, h3v2.encode(), ct3[HEADER_LEN:], plan_range(0, 9, len(case3[3]), 16), len(case3[3]))),
        ("wrong AAD: decrypt chunk 0 with the header of another object", lambda: AESGCM(
            payload_key(dek_for(5), h3.fixed())).decrypt(chunk_nonce(0, False), ch[0], ho.encode())),
        ("recovery kit with one character changed", lambda: kit_decode(
            kit_encode(FIXED["master_key"])[:10] + ("A" if kit_encode(FIXED["master_key"])[10] != "A" else "B")
            + kit_encode(FIXED["master_key"])[11:])),
        ("library key unwrapped for the wrong library id", lambda: unwrap_kek(
            MasterKeys.from_master(FIXED["master_key"]),
            wrap_kek(MasterKeys.from_master(FIXED["master_key"]), FIXED["kek_wrap_nonce"], lk1,
                     instance_id=FIXED["instance_id"], kind=KEK_LIBRARY, owner_id=FIXED["library_id"], version=1),
            instance_id=FIXED["instance_id"], kind=KEK_LIBRARY, owner_id=FIXED["other_library_id"], version=1)),
        ("secret opened under another name", lambda: open_secret(
            MasterKeys.from_master(FIXED["master_key"]),
            seal_secret(MasterKeys.from_master(FIXED["master_key"]), FIXED["secret_nonce"], b"x",
                        instance_id=FIXED["instance_id"], name="a"),
            instance_id=FIXED["instance_id"], name="b")),
        ("wrong master key", lambda: unwrap_kek(
            MasterKeys.from_master(bytes(32)), bytes([1]) + MasterKeys.from_master(bytes(32)).key_id
            + wrap_kek(MasterKeys.from_master(FIXED["master_key"]), FIXED["kek_wrap_nonce"], lk1,
                       instance_id=FIXED["instance_id"], kind=KEK_LIBRARY, owner_id=FIXED["library_id"], version=1)[9:],
            instance_id=FIXED["instance_id"], kind=KEK_LIBRARY, owner_id=FIXED["library_id"], version=1)),
    ]
    results = []
    for name, fn in cases:
        try:
            fn()
        except (FormatError, AuthError, InvalidTag) as e:
            results.append({"case": name, "rejected_by": type(e).__name__})
            continue
        raise SystemExit(f"NEGATIVE TEST ACCEPTED (design bug): {name}")
    return results


# --- Benchmark -----------------------------------------------------------------------------


def bench() -> None:
    total = 256 * 1024 * 1024
    for log2 in (12, 16, 20):
        c = 1 << log2
        pt = pattern(c)
        g = AESGCM(bytes(32))
        hb = bytes(HEADER_LEN)
        n = total // c
        t0 = time.perf_counter()
        last = b""
        for i in range(n):
            last = g.encrypt(chunk_nonce(i, False), pt, hb)
        t1 = time.perf_counter()
        for i in range(min(n, 2048)):
            g.decrypt(chunk_nonce(n - 1, False), last, hb)
        t2 = time.perf_counter()
        dec_n = min(n, 2048)
        print(f"chunk {c:>8} B: encrypt {total / (t1 - t0) / 1e6:8.0f} MB/s, "
              f"decrypt {dec_n * c / (t2 - t1) / 1e6:8.0f} MB/s, "
              f"per-chunk decrypt {(t2 - t1) / dec_n * 1e6:7.1f} us")


def main() -> None:
    here = Path(__file__).resolve().parent
    out = here / "vectors.json"
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "generate":
        out.write_text(json.dumps(generate(), indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {out}")
    elif cmd == "check":
        want = json.loads(out.read_text(encoding="utf-8"))
        got = json.loads(json.dumps(generate()))
        if got != want:
            raise SystemExit("vectors.json does not match the reference model")
        print(f"OK: {len(got['objects'])} object vectors, {len(got['negative'])} negative cases")
    elif cmd == "bench":
        bench()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
