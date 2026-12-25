# Encryption at rest: design

| | |
|---|---|
| Status | **Draft, not independently reviewed.** Written for backlog [OP-017](../product-plan/10-backlog.md#op-017--encryption-design-document-and-external-review) and roadmap row S5 ([08](../product-plan/08-roadmap.md)). |
| Implements | [OP-018](../product-plan/10-backlog.md#op-018--envelope-encryption-library) (library), [OP-019](../product-plan/10-backlog.md#op-019--key-lifecycle-and-encrypted-database-backups) (key lifecycle and backups), parts of OP-016, OP-023 and OP-029 |
| Source of truth | [11-decisions.md](../product-plan/11-decisions.md) Q3: objects are encrypted before they reach the user's bucket; the self-hosted server holds the keys and decrypts in memory. This is encryption at rest. It is **not end-to-end encryption** and must never be described as such. |
| Builds on | [03 section 5](../product-plan/03-architecture.md#5-encryption-at-rest). Where this document differs from 03, this document is the proposal; section 11 lists the differences. |
| Executable companion | [`encryption-vectors/oph_vectors.py`](./encryption-vectors/oph_vectors.py) (reference model, vector generator, negative tests, benchmark) and [`encryption-vectors/vectors.json`](./encryption-vectors/vectors.json) |
| Reviewer | To be named ([09 Q26](../product-plan/09-risks-and-open-questions.md#22-open)). Findings go in [section 14](#14-review-log). |

**How to review this document.** Sections 2 and 3 are the cryptographic core: key hierarchy, wrapping, derivation, the object format and its nonce scheme. Section 1 says what the design is meant to achieve, and section 10 lists the questions where an outside opinion is most wanted. Everything here can be checked against the reference model: run `python oph_vectors.py check` to reproduce the vectors and the 28 negative cases.

Conventions: integers are unsigned big-endian. `‖` is concatenation. UUIDs are 16 bytes in RFC 9562 network order (Python `uuid.UUID.bytes`). Labels such as `"OpenPhotos/v1/dek-wrap"` are ASCII with no terminator. "MUST", "MUST NOT" and "SHOULD" are used as in RFC 2119. Statements written from general knowledge that need checking against current sources are marked **(verify)** and collected in [section 10.2](#102-verify-items).

---

## 1. Goals, non-goals and threat model

### 1.1 Goals

1. **The storage provider cannot read the library.** Every object holding user content is encrypted on the server before any byte of it leaves for the bucket. This covers originals, derivatives (thumbnails, previews, video proxies, posters, face crops) and database backups.
2. **Tampering is detected.** Modifying, truncating, extending, reordering or splicing ciphertext, swapping one object for another, or serving an old version of an object makes decryption fail. Nothing unauthenticated is ever returned to a caller.
3. **Video seeking works.** A `Range` request decrypts only the chunks that cover the requested bytes.
4. **The bucket plus the master key is enough to recover every file**, even if the database is lost ([03 section 5.2](../product-plan/03-architecture.md#52-key-hierarchy)).
5. **Rotation is cheap where it can be.** Rotating the master key rewraps a handful of keys and touches no photo objects.
6. **No new primitives.** Only AES-256-GCM, HKDF-SHA256 and SHA-256, from `cryptography` (Apache-2.0 OR BSD-3-Clause) and `hashlib`. The construction is a known one (STREAM with per-object derived keys, as in Tink's streaming AEAD and in age), not an invention.
7. **Fail closed.** A missing, wrong or damaged key stops the server with an explanation. The server never writes under a key it has not verified, and never quietly generates a new master key for an instance that already has one.

### 1.2 Non-goals

1. **End-to-end encryption.** The server holds every key and decrypts in memory for ML, thumbnails, transcoding and serving. Anyone who controls the server can read everything. A true end-to-end mode is a possible later design ([09 Q21](../product-plan/09-risks-and-open-questions.md#22-open)). The format reserves room for it (a version byte and a key-kind byte) but builds nothing for it now.
2. **Protecting the database.** Postgres holds file names, dates, GPS coordinates, tags and people names in plaintext, because filters and search need them ([section 4.2](#42-what-stays-plaintext-and-why)). (Vectors of pictures and faces are sealed: [section 2.6](#26-vectors-of-pictures-and-faces-and-text-in-photos).) Protecting them is the operator's job (disk encryption), not this design's.
3. **Hiding sizes, counts and access patterns from the provider.** Ciphertext length reveals plaintext length to within a few bytes. No padding in v1 ([open question 7](#101-open-questions-for-the-reviewer)).
4. **Availability against the bucket holder.** Anyone with write access to the bucket can delete objects. The design detects this; it cannot prevent it.
5. **Protection from a compromised server host or a malicious operator.** Out of scope by construction.
6. **Key escrow or project-side recovery.** If the master key and the recovery kit are both lost, the library is gone. Nobody can recover it, not even the project.
7. **External KMS or HSM in v1.0.** Handing the master key to the bucket provider's KMS would give that provider the means to read the bucket. A KMS at a different provider or a hardware token is a possible later key source ([03 section 5.5](../product-plan/03-architecture.md#55-key-management-backup-and-rotation)).

### 1.3 Attackers and assets

| Attacker | What they get |
|---|---|
| **A1. Storage provider, or anyone holding a copy of the bucket** (a leak, a public-bucket mistake, a legal demand served on the provider, a provider insider) | Every object in the bucket, its size, its write time and the times it is read. Read-only. |
| **A2. Holder of stolen bucket credentials** | Read, write and delete on the bucket, and the same view as A1. |
| **A3. Thief of an encrypted database backup** taken from `backups/` | One ciphertext object (a special case of A1). |
| **A4. Thief of a plaintext database copy**: the Postgres volume, an operator-made `pg_dump`, a host backup | Every table: metadata, embeddings, face vectors, wrapped keys, sealed bucket credentials. **Without** the master key file. |
| **A5. Thief of a powered-off server disk** | The Docker volumes and the key file, unless the disk is encrypted. |
| **A6. Attacker in control of the running server host** (root, a container escape, a malicious dependency) | Process memory, the key file, the database, the bucket credentials. |
| **A7. Malicious operator or instance owner** | Everything A6 has, by right. |
| **A8. Another member of the same instance** | An ordinary account. Access control is enforced by the application, not by cryptography. |
| **A9. Finder of a recovery kit** (paper or photo) | The master key. |
| **A10. No attacker: the master key is lost** | Availability problem only. |

Assets: **content** (pixels and audio of originals and derivatives), **metadata** (names, dates, places, captions, tags, people, raw EXIF, the content hash), **vectors** (image embeddings, face embeddings; face vectors are biometric data), **bucket credentials**, **integrity** (the server never accepts modified content as genuine), **availability**.

| Attacker | Content | Metadata | Vectors | Bucket credentials | Integrity | Availability |
|---|---|---|---|---|---|---|
| A1 Provider or bucket copy | **Protected**. Sizes, counts and timings leak. | **Protected**: not in the bucket except inside encrypted backups | **Protected** | n/a | **Detected**. Changes, swaps, truncation and rollback fail decryption. | Not protected |
| A2 Stolen bucket credentials | **Protected** | **Protected** | **Protected** | n/a (they have them) | **Detected** | **Not protected**: objects can be deleted. Detected by the daily check against `stored_objects`. |
| A3 Encrypted DB backup | **Protected** | **Protected** | **Protected** | **Protected** | **Detected** | n/a |
| A4 Plaintext DB copy, no key file | **Protected**: keys are wrapped and the content is in the bucket | **Not protected** | **Not protected** | **Protected**: sealed under the master key | n/a | n/a |
| A4 + key file in the same backup | Not protected (with bucket access) | Not protected | Not protected | Not protected | Not protected | n/a |
| A5 Powered-off disk, full-disk encryption on | **Protected** | **Protected** | **Protected** | **Protected** | n/a | n/a |
| A5 Powered-off disk, no disk encryption | Not protected (with bucket access, which the credentials on the same disk give) | Not protected | Not protected | Not protected | n/a | n/a |
| A6 Compromised running host | Not protected | Not protected | Not protected | Not protected | Not protected | Not protected |
| A7 Malicious operator | Not protected | Not protected | Not protected | Not protected | Not protected | Not protected |
| A8 Another member | Application access control only. Not a cryptographic boundary: every library's key sits on the same server. | Same | Same | Owner-only pages | Same | Same |
| A9 Recovery kit finder | Not protected if they can also read the bucket. The kit alone reveals nothing. | Protected: not in the kit or the bucket (a DB copy exposes it with or without the kit) | Protected, as metadata | Protected, unless they also hold a DB copy | n/a | n/a |
| A10 Lost master key, no kit | **Lost permanently**: bucket objects can never be decrypted | Survives in Postgres while the host lives | Survives | Lost (re-enter them) | n/a | **Total loss of content** |

What this design does protect, in one line: **the provider and anyone who obtains the bucket or its credentials cannot read photos, videos, thumbnails or backups, and cannot change them without detection.** Everything on the server host is protected only by the host's own security and its disk encryption.

Traffic between the server and the bucket uses TLS. If TLS failed, an on-path attacker would see only what A1 sees. Traffic between the browser and the server is plaintext inside HTTPS. That is ordinary web security, covered by [03 section 7](../product-plan/03-architecture.md#7-authentication-and-users) and the Phase 1 threat model (OP-021), not by this document.

### 1.4 Assumptions

1. `os.urandom` (`getrandom(2)` on Linux) returns unpredictable bytes after boot. Containers share the host kernel CSPRNG.
2. AES-256 is a secure PRP, GCM is a secure AEAD under unique nonces, and HKDF-SHA256 is a secure KDF/PRF.
3. The server runs the code it was built from. Supply-chain risks are handled in R23 and OP-021.
4. The database is not written by an attacker who lacks the key file. An attacker who can write to Postgres can already redirect the application, so the design trusts the database for *which* object to read, while authenticating *what* is read.

---

## 2. Key hierarchy

```mermaid
flowchart TD
  MK["Master key MK (32 bytes)<br/>key file on the host + recovery kit"]
  KW["K_wrap = HKDF(MK, 'master/key-wrap')"]
  KS["K_secrets = HKDF(MK, 'master/secrets')"]
  KID["MKID = HKDF(MK, 'master/key-id', 8 bytes)<br/>public fingerprint"]
  LK["Library key LK(lib, v) (32 bytes)<br/>one per library and version"]
  SK["System key SK(v) (32 bytes)<br/>one per instance: backups"]
  DEK["Data key DEK (32 bytes)<br/>fresh for every object write"]
  PK["Payload key = HKDF(DEK, 'payload-key' ‖ fixed header)"]
  CH["Chunks: AES-256-GCM, 64 KiB"]
  CRED["Bucket credentials and other instance secrets"]

  MK --> KW
  MK --> KS
  MK --> KID
  KW -- "AES-256-GCM wrap" --> LK
  KW -- "AES-256-GCM wrap" --> SK
  KS -- "AES-256-GCM seal" --> CRED
  LK -- "AES-256-GCM wrap (in object header)" --> DEK
  SK -- "AES-256-GCM wrap (backup objects)" --> DEK
  DEK --> PK --> CH
```

### 2.1 Master key (MK)

| Property | Design |
|---|---|
| Size | 32 bytes from `os.urandom(32)` |
| Generated | Once, on the first start of an empty instance ([section 5.1](#51-first-run)). Never generated when the database already records an instance. |
| Used for | Nothing directly. Three subkeys are derived with HKDF-SHA256 (salt empty, which RFC 5869 treats as 32 zero bytes): `K_wrap` (info `"OpenPhotos/v1/master/key-wrap"`, 32 bytes), `K_secrets` (info `"OpenPhotos/v1/master/secrets"`, 32 bytes) and `MKID` (info `"OpenPhotos/v1/master/key-id"`, 8 bytes). |
| `MKID` | A public 64-bit fingerprint. It identifies which master key wrapped something and lets startup recognise the wrong key before any decryption is attempted. It is a PRF output and reveals nothing useful about MK. It may appear in logs, `meta/instance.json` and the recovery kit. |
| Stored | **Only** on the server host and in the owner's recovery kit. Never in Postgres, never in the bucket, never in logs, never in an API response after setup. |
| Host storage, preferred | A file at `OPENPHOTOS_MASTER_KEY_FILE`, mounted into the `api` and `worker` containers as a compose secret. The file holds the recovery-kit string ([section 5.2](#52-recovery-kit)) on one line; blank lines and lines starting with `#` are ignored. Text was chosen over raw bytes so that the file and the paper kit are the same thing, and so the checksum catches a damaged file. Mode 0600 when the server creates it. |
| Host storage, alternative | The same string in `OPENPHOTOS_MASTER_KEY`. For platforms with a secret store and no persistent disk (Cloudflare Containers: "external key mode", made with `openphotos keys init`, see [cloudflare-native.md](./cloudflare-native.md) section 4). On a host with a disk prefer the file: environment variables show up in `docker inspect`, `/proc/<pid>/environ` and crash reports. Setting both variables is a startup error. |
| Passphrase mode | Optional, off by default ([03 section 5.5](../product-plan/03-architecture.md#55-key-management-backup-and-rotation)): the key file holds MK sealed with a key derived by Argon2id (available in `cryptography`; parameters to be set in OP-019) and the server starts locked. Not specified further here; it does not change anything below the master key. |

### 2.2 Library keys (LK) and the system key (SK)

- Every library has one **active** library key, `LK(library_id, version)`, 32 bytes from `os.urandom`. `libraries.key_version` points at the active version. Older versions stay readable while objects still use them ([section 5.6](#56-library-key-rotation-lazy-re-encryption)).
- The instance has one **system key**, `SK(version)`, which plays the role of a library key for objects that belong to no library: database backups. It is wrapped and rotated exactly like a library key. With a separate system key, old backups stay readable after a master-key rotation, because rotation rewraps SK rather than orphaning backups made under the old MK.
- Both are called **KEKs** (key-encryption keys) below. A KEK is identified by `(kind, owner_id, version)`: kind 1 is a library key whose owner is the library id; kind 2 is the system key whose owner is the instance id.

**Wrapping a KEK under the master key** (69 bytes):

```
wrapped_kek = 0x01 ‖ MKID (8) ‖ nonce (12) ‖ AES-256-GCM(K_wrap, nonce, KEK, AAD) (32 + 16)
AAD         = "OpenPhotos/v1/kek-wrap" ‖ 0x01 ‖ MKID ‖ instance_id (16) ‖ kind (1) ‖ owner_id (16) ‖ version (u32)
```

`nonce` is 12 random bytes. Fewer than a few thousand KEK wraps ever happen per master key, so random nonces are far inside the 2^32-invocation guidance for random-nonce GCM in NIST SP 800-38D.

Each wrapped KEK is stored in two places:

1. Postgres, `library_keys` and `system_keys` ([section 8](#8-schema-alignment-and-required-changes)).
2. The bucket, as `keys/lib/<library_id>/v<version>.<MKID hex>.json` or `keys/sys/v<version>.<MKID hex>.json`:

   ```json
   {"format": 1, "kind": "library", "instance_id": "…", "owner_id": "…", "version": 1,
    "master_key_id": "3c63b88bbee5fdbc", "wrapped": "<base64 of the 69 bytes>"}
   ```

   The bucket copies are what make recovery without the database possible. They reveal nothing without MK. The JSON fields are not trusted: the values that matter are bound into the AAD.

### 2.3 Data keys (DEK)

- Every object write uses a **fresh DEK** from `os.urandom(32)`. "Write" includes re-encryption during re-keying. Objects are write-once: changing an object means writing a new one under a new object id ([section 3.7](#37-immutability-and-object-ids)).
- The DEK is wrapped under the object's KEK and stored **in the object header** (so the bucket is self-describing) and, as part of the full header, **in Postgres** (so a range read needs no extra round trip). It is never stored unwrapped.
- The DEK is never used as an AES key directly. The chunk key, the **payload key**, is derived from it ([section 3.4](#34-payload-key-nonces-and-chunk-encryption)).

### 2.4 Instance secrets

Bucket credentials (`storage_config.credentials_enc`) and any other instance-level secret are sealed under `K_secrets`:

```
sealed = 0x01 ‖ MKID (8) ‖ nonce (12) ‖ AES-256-GCM(K_secrets, nonce, plaintext, AAD)
AAD    = "OpenPhotos/v1/secret" ‖ 0x01 ‖ MKID ‖ instance_id (16) ‖ len(name) (u16) ‖ name (UTF-8)
name   = "storage_config.credentials:<storage_config.id>"
```

The name binding stops a sealed value from being moved into another column or row and still opening. The plaintext is the provider's credential JSON. Sessions and passkeys need nothing here: the server stores only hashes of session tokens, and passkey public keys are not secret. The "passkey and session secrets" box in the diagram in 03 section 5.2 is therefore empty in v1.

### 2.5 What binds what

Every field that identifies an object or a key is authenticated in at least one place, so that no swap goes unnoticed:

| Field | Bound by | Defeats |
|---|---|---|
| Magic, format version, algorithm id, chunk size | Fixed header `F`: DEK-wrap AAD, payload-key HKDF info, and every chunk's AAD | Downgrade, mis-chunking |
| Role (original, thumb256, …) | `F` | Serving a thumbnail as an original, or the reverse |
| Library id (or instance id) | `F` | Moving an object between libraries |
| Object id | `F`, and checked against the bucket key and `stored_objects.id` before decryption | Swapping two objects; serving object A at object B's key |
| KEK version and kind | `F` | Rollback to an object written under a retired key version |
| Wrap nonce and wrapped DEK | Every chunk's AAD (the full 108-byte header) | Pairing chunks with a different header |
| Chunk index | The GCM nonce (`… ‖ index ‖ flag`), which the tag authenticates | Reordering, duplicating or dropping middle chunks |
| Final-chunk flag | The GCM nonce | Truncation at a chunk boundary, and extension |
| Library id, KEK version, kind, instance id, MKID | KEK-wrap AAD | Moving a wrapped library key to another library, version or instance |
| Secret name, instance id, MKID | Secret AAD | Moving sealed credentials to another row |

The chunk index and the final flag are bound through the nonce rather than repeated in the chunk AAD. GCM's tag depends on the nonce, so a chunk decrypted at the wrong index or with the wrong flag fails exactly as one with the wrong AAD would. This is how the STREAM construction (Hoang, Reyhanitabar, Rogaway and Vizár, CRYPTO 2015), Tink and age bind position.

### 2.6 Vectors of pictures and faces, and text in photos

Smart search and people ([search-and-people.md](./search-and-people.md)) store a vector for each picture and each face. A vector of a face is biometric data, and one of a picture can be partly turned back into a rough image, so none is ever in plaintext in the database, a log, an export or an API answer. The server opens them only in memory, to compare them. That is why pgvector is not used. The text that was read in a photo can hold bank details or the number of a passport, so it is sealed in the same way, and there is no index of its words in the database either.

```
K_vectors = HKDF-SHA256(LK, salt = empty, info = "OpenPhotos/v1/vector-key"), 32 bytes
sealed    = 0x01 ‖ v (u32) ‖ nonce (12, random) ‖ AES-256-GCM(K_vectors, nonce, vector, AAD)
AAD       = "OpenPhotos/v1/vector" ‖ 0x01 ‖ v (u32) ‖ library id (16) ‖ kind (1) ‖ row id (16)
            ‖ part (1) ‖ len(model) (u16) ‖ model (UTF-8)
```

| Field | Value |
|---|---|
| LK, `v` | The library key and its version. The key derived from it is used for vectors and nothing else |
| kind, row id | `0x01`: a picture, asset id. `0x02`: a face, face id. `0x03`: the text in a picture, asset id |
| part | Which frame of a video (0 to 2), else 0 |
| model | The name in `ml/manifest.json`, so vectors of two models are never mixed up |
| vector | Normalised, float16, little endian; of kind `0x03` the text in UTF-8. The format above does not depend on it |

Integers are big-endian, like everywhere here. Columns: `asset_vectors.vector_enc`, `face_vectors.vector_enc` and `asset_texts.text_enc`, 33 bytes longer than what is in them. So the length of a text can be told from the database, and whether there is one. A value that was moved to another photo, face, library, part or model does not open.

* **Nonces.** One key seals a few million vectors at most, far below the limit of 2³² for random 96-bit nonces.
* **Master-key rotation** only wraps the library keys anew: nothing changes here.
* **Library-key rotation.** New vectors use the new version, and old ones still open while the old key is kept. Before a version is retired ([5.6](#56-library-key-rotation-lazy-re-encryption), step 4) the vectors sealed under it are deleted; the backfill makes them again.
* **Backups** hold the structure of the three tables and no rows. After a restore the vectors and texts are made again.
* **Test vectors:** `vectors` in [`vectors.json`](./encryption-vectors/vectors.json).

---

## 3. Object format (OPHE v1)

### 3.1 Layout

```
object = header (108 bytes) ‖ chunk_0 ‖ chunk_1 ‖ … ‖ chunk_{n-1}
chunk_i = AES-256-GCM(payload_key, nonce_i, plaintext_i, AAD = header)   # ciphertext ‖ 16-byte tag
```

**Header, byte by byte.** The first 48 bytes are the **fixed header** `F`.

| Offset | Length | Field | v1 value and rules |
|---|---|---|---|
| 0 | 4 | Magic | `4F 50 48 45` (`"OPHE"`, OpenPhotos Encrypted) |
| 4 | 1 | Format version | `0x01`. A reader MUST reject versions it does not know. |
| 5 | 1 | Algorithm id | `0x01` = AES-256-GCM chunks, HKDF-SHA256 payload key, STREAM nonce, DEK wrapped with AES-256-GCM. Any other value: reject. |
| 6 | 1 | log2(chunk size) | Writers MUST use `0x10` (64 KiB). Readers accept `0x0C`–`0x14` (4 KiB to 1 MiB) so that the size can change later without a new format version; the test vectors use `0x0C` for one compact case. |
| 7 | 1 | Role | `0x01` original, `0x02` thumb256, `0x03` preview2048, `0x04` video720, `0x05` poster, `0x06` facecrop, `0x07` thumb_s, `0x08` thumb_m (the sized thumbnails, short edge 200 and 400 px; added after the first draft), `0x09` tiles (a photo's deep-zoom tile pack, OP-039; one object per photo, its index in `asset_tiles`), `0x40` db_backup. Anything else: reject. |
| 8 | 16 | Owner id | Library id (KEK kind 1) or instance id (KEK kind 2) |
| 24 | 16 | Object id | `stored_objects.id` (or the backup id). Equals the UUID in the bucket key. |
| 40 | 4 | KEK version | u32, at least 1 |
| 44 | 1 | KEK kind | `0x01` library key, `0x02` system key. Values from `0x80` up are reserved for a possible later end-to-end mode. |
| 45 | 3 | Reserved | `00 00 00`. Non-zero: reject. |
| 48 | 12 | Wrap nonce | 12 random bytes |
| 60 | 48 | Wrapped DEK | `AES-256-GCM(KEK, wrap_nonce, DEK, AAD = "OpenPhotos/v1/dek-wrap" ‖ F)`: 32 bytes of ciphertext and a 16-byte tag |
| 108 | | Chunks | See below |

The header is the same length in every v1 object (`H = 108`), so chunk offsets can be computed without reading it.

**Why the wrapped DEK is embedded rather than referenced.** An embedded DEK makes every object self-describing, so `openphotos recover` works from the bucket and the master key alone ([goal 4](#11-goals)). A reference to a key stored elsewhere would make the database, or a second object, a single point of failure. The cost is 60 bytes per object.

### 3.2 Chunking

- Plaintext is split into chunks of `C = 2^log2` bytes (64 KiB in v1). There are `n = max(1, ⌈L / C⌉)` chunks for a plaintext of `L` bytes. Every chunk except the last holds exactly `C` bytes. The last holds `L − (n−1)·C` bytes, which is between 1 and `C`, or 0 only when `L = 0`.
- **Canonical encoding.** An empty final chunk is allowed only when the whole plaintext is empty. A plaintext that is an exact multiple of `C` ends with a *full* final chunk, never with a full non-final chunk followed by an empty one. Readers MUST reject the non-canonical form even when its tags verify (negative case "non-canonical: extra empty final chunk"). age uses the same rule.
- Ciphertext length: `len(object) = 108 + L + 16·n`. The inverse is unique: with `B = len − 108`, `n = ⌈B / (C + 16)⌉`, `L = B − 16·n`. It is valid only if `B ≥ 16` and, when `n > 1`, the last chunk is longer than 16 bytes.

**Why 64 KiB.** [03](../product-plan/03-architecture.md#53-object-format) proposed 1 MiB. This design picks 64 KiB:

| Factor | 4 KiB | **64 KiB** | 1 MiB |
|---|---|---|---|
| Tag overhead | 0.39% | 0.024% | 0.0015% |
| Overhead on a 3.5 MB photo (54 chunks at 64 KiB) | 13.7 kB | 972 B | 172 B |
| Bytes a reader must fetch and verify before the first plaintext byte | 4 KiB | 64 KiB | 1 MiB |
| Read amplification for a small range (up to two partial chunks) | ≤ 8 KiB | ≤ 128 KiB | ≤ 2 MiB |
| Time to fetch one chunk from a cloud bucket at 100 Mbit/s | 0.3 ms | 5 ms | 84 ms |
| Measured single-core throughput, `cryptography` 51.0.1 with OpenSSL 4.1.1, Intel laptop CPU (`oph_vectors.py bench`) | ≈ 0.75 GB/s (per-call overhead dominates) | **≈ 1.6 GB/s encrypt, 1.8 GB/s decrypt** | ≈ 0.7 GB/s (cache and allocation effects) |
| Upload alignment | Divides 8 MiB parts | **Divides 8 MiB parts: 128 chunks per part** | Divides 8 MiB parts |
| Prior art | Tink `AES256_GCM_HKDF_4KB` | age payload chunks | Tink `AES256_GCM_HKDF_1MB` |

64 KiB keeps overhead negligible, keeps video seek latency low on home uplinks, bounds per-stream memory, and was the fastest of the three sizes in Python. It is a power of two, so it divides the 8 MiB upload part size ([section 7.1](#71-uploads)). The chunk count does not drive the number of bucket requests: a range read fetches every covering chunk in one ranged GET.

### 3.3 Limits

| Limit | Value | Reason |
|---|---|---|
| Maximum plaintext per object | 2^40 bytes (1 TiB), so at most 2^24 chunks of 64 KiB | Keeps the per-key data volume well inside the GCM bounds below. Bigger than any original this product expects. The 5 TiB S3 object limit (verify) is never reached. |
| Chunk counter | 32 bits | 2^24 chunks needed; 2^32 available |
| GCM plaintext per invocation | 64 KiB, against NIST's limit of 2^39 − 256 bits (about 64 GiB) | |
| Data per payload key | ≤ 2^36 AES blocks | The birthday-bound distinguishing advantage for CTR mode is about σ²/2^129, so 2^−57 for a 1 TiB object and about 2^−93 for a typical 3.5 MB photo (verify against draft-irtf-cfrg-aead-limits). Each object has its own payload key, so the bound applies per object. |
| Forgery probability per attempt | About ℓ/2^128, with ℓ ≈ 2^12 blocks per chunk, so about 2^−116 | Same source (verify) |
| DEK wraps per KEK, random 96-bit nonces | q wraps give a nonce-collision probability of about q²/2^97: 2^−49 at 16 million objects | A household library will not get near 2^32 writes under one key version. There is no counter in v1; see [open question 2](#101-open-questions-for-the-reviewer). |
| Many keys | One payload key per object | AES-256 has ample multi-user margin: a key-guessing attacker gains at most a factor of the number of keys (verify the exact multi-user GCM bound). |

### 3.4 Payload key, nonces and chunk encryption

```
payload_key = HKDF-SHA256(IKM = DEK, salt = empty, info = "OpenPhotos/v1/payload-key" ‖ F, L = 32)
nonce_i     = 0x00 × 7 ‖ u32(i) ‖ (0x01 if i = n−1 else 0x00)          # 12 bytes
chunk_i     = AES-256-GCM-Encrypt(payload_key, nonce_i, plaintext_i, AAD = header)  # |plaintext_i| + 16 bytes
```

**Nonce uniqueness argument.**

1. Within one object, `(i, final)` is unique for every chunk, so nonces never repeat under that object's payload key.
2. Across objects, payload keys differ. Each DEK is 32 fresh random bytes, so two DEKs collide with negligible probability. And even if a bug reused a DEK, the HKDF info includes `F`, which contains the object id, and object ids are never reused. So a reused DEK still gives a different payload key for each object.
3. The only way left to reuse a nonce is to encrypt *different* plaintext for the *same* object and chunk index under the *same* DEK. That is the resumable-upload hazard, and [section 7.1](#71-uploads) rules it out with a write-ahead part hash.

**Why deterministic nonces and not random ones.** Random 96-bit nonces under one long-lived key are limited to about 2^32 messages. Per-object keys with counter nonces have no such budget, and need no nonce bytes in the ciphertext. Tink adds a 7-byte random prefix because its keys are long-lived; here the payload key already changes for every object, so the prefix is zero.

**Decryption** (`decrypt_object` in the reference model):

1. Parse the header. Check magic, version, algorithm, chunk-size range, role, KEK kind, reserved bytes and `version ≥ 1`. Any failure is a `FormatError`.
2. Check that role, owner id, object id, KEK version and kind equal what the caller expected: the database row, or for recovery the bucket key. A mismatch is a `FormatError` and happens **before** any key is touched.
3. Compute `L` and `n` from the object length (or take `L` from `stored_objects.plaintext_bytes`) and apply the canonical-encoding rule.
4. Unwrap the DEK with the expected KEK and `F` as AAD. Failure is an `AuthError`: wrong key, or a modified header.
5. Derive the payload key. Decrypt chunk 0 through chunk n−1 with `final` set only on chunk n−1. Release each chunk's plaintext only after its tag verifies.
6. Any failure aborts the operation. **Streaming caveat:** a streaming reader may already have released the verified plaintext of earlier chunks when it finds that a later chunk is missing or modified. That is inherent to online AEAD and it is safe, since every released byte is authentic, but consumers that need the whole object must discard their output on error: worker stages, export, recovery and backup restore. HTTP responses are aborted (connection reset), never ended cleanly, so a browser cannot mistake a cut-off response for a complete file.

### 3.5 Range reads

For an inclusive plaintext range `[a, b]` of an object with plaintext length `L`:

```
i0 = ⌊a / C⌋,  i1 = ⌊b / C⌋
fetch ciphertext bytes [108 + i0·(C+16),  min(108 + (i1+1)·(C+16), len(object)) − 1]
decrypt chunks i0..i1 with nonce_i (final iff i = n−1) and AAD = header from Postgres
return plaintext[(a − i0·C) .. (a − i0·C) + (b − a)]
```

- The header used as AAD comes from `stored_objects.crypto_header`, not from the bucket. A range read in the middle of an object therefore needs one bucket request, and a header swapped in the bucket is simply never trusted. If the fetched range starts at chunk 0 the server also reads the stored header and compares the two; a mismatch is logged as an integrity error.
- `n` comes from `stored_objects.plaintext_bytes`. A truncated object either fails to supply the bytes of chunk n−1, or supplies a chunk that was not encrypted as final, and its tag fails.
- Example from the vectors: plaintext `bytes=65530-65545` of the three-chunk object maps to chunks 0–1, ciphertext `bytes=108-131211`, skip 65530 bytes, return 16.
- Suffix ranges (`bytes=-N`) and open-ended ranges (`bytes=X-`) are converted to `[a, b]` first. Open-ended ranges are streamed in windows of 64 chunks (4 MiB) with one window of read-ahead, so memory stays bounded. Multi-range requests are answered with `200` and the full body; RFC 9110 lets a server ignore `Range`, and no target browser needs multipart byte ranges for media.

### 3.6 Choice of construction: Tink, age, or a small construction on `cryptography`

| | Tink streaming AEAD (`AES256_GCM_HKDF_*`) | age v1 | **OPHE v1 (this design)** |
|---|---|---|---|
| Cipher | AES-GCM | ChaCha20-Poly1305 | AES-256-GCM |
| Per-stream key | HKDF(key, salt = 32 random header bytes, info = associated data) | HKDF(file key, salt = 16-byte nonce, `"payload"`) | HKDF(DEK, info = label ‖ fixed header); the DEK is fresh per object |
| Nonce | 7-byte random prefix ‖ u32 segment ‖ last-segment byte | 11-byte counter ‖ last-chunk byte | 7 zero bytes ‖ u32 chunk ‖ final byte |
| Segment size | 4 KiB or 1 MiB *ciphertext* segments; the first segment is shorter by the header length | 64 KiB plaintext chunks | 64 KiB plaintext chunks, header outside the chunk grid |
| Header authentication | Through key derivation | HMAC over the text header | Wrap tag (over `F`), key derivation (over `F`) and every chunk's AAD (over the full header) |
| Key wrapping | Tink keysets and KMS envelope (protobuf) | X25519 or scrypt recipient stanzas | AES-256-GCM wrap under a library key, AAD-bound |
| Random access | Java (`newSeekableDecryptingChannel`) and C++ (`NewDecryptingRandomAccessStream`) (verify) | Possible with the format; not in the reference tools (verify) | Yes, by design |
| Python | `tink` 1.16.1 wheels exist, but the Python API offers **only sequential streams** (see below) | Not in `cryptography`; would need ChaCha20-Poly1305 plus our own framing | `AESGCM` and `HKDF` from `cryptography`, already a planned dependency |

**Checked on 2026-12-20 (this resolves the verify item in [09 section 4](../product-plan/09-risks-and-open-questions.md#4-facts-flagged-verify)):** the published `tink-1.16.1-cp311-cp311-win_amd64.whl` exposes `StreamingAead.new_encrypting_stream` and `new_decrypting_stream` only. Their docstrings say the returned streams are "readable but not seekable" and "writable but not seekable". The Python package has no random-access decrypting stream. A Tink-based design would therefore need our own segment arithmetic over Tink's raw primitives, which takes most of the value away.

**Decision: a small construction on `cryptography`'s `AESGCM` and `HKDF`, modelled on Tink's AES-GCM-HKDF streaming AEAD and age's chunking rules.** Reasons:

1. **Random access is a hard requirement** (video seeking, goal 3), and Python Tink does not provide it.
2. **The construction is not new.** It is STREAM with a per-object derived key and a final-chunk flag in the nonce, the same structure as Tink's streaming AEAD and age's payload. The only differences are deliberate simplifications that follow from a fresh key per object: a zero nonce prefix, and plaintext-sized chunks with the header outside the chunk grid.
3. **Upload alignment.** Tink's first segment is shorter by the header length and its segment size counts ciphertext, so 8 MiB client parts would not map onto whole segments. Resumable uploads then need state carried across requests ([section 7.1](#71-uploads)). Our chunk grid is plaintext-aligned.
4. **Key management stays ours.** Tink's keyset and KMS model would sit awkwardly beside the recovery kit and per-library rotation, and it brings `protobuf`, `absl-py` and native code into the server image. That matters for arm64 builds and the licence notices.
5. **One primitive, one library.** `cryptography` is already required. Nothing cryptographic is implemented in this repository ([09 R2](../product-plan/09-risks-and-open-questions.md#1-risk-register)).

The price of not using Tink is that our framing code has to be right. The mitigations are the test vectors, the 28 negative cases, an independent second implementation in the test suite ([section 9.1](#91-test-vectors)), property tests, and the outside review.

### 3.7 Immutability and object ids

- Bucket keys are `o/<2 hex>/<object id>` (originals) and `d/<2 hex>/<object id>` (derivatives), as in [03 section 4.4](../product-plan/03-architecture.md#44-bucket-layout). The object id is a UUIDv7 generated by the server. The two-hex prefix SHOULD come from the random tail of the UUID, because the leading digits of a UUIDv7 are a timestamp and would cluster. A UUIDv7 reveals its creation time to the millisecond, which the provider learns anyway from the write time.
- **An object id is written once.** Re-encryption (re-keying), replacing a derivative and re-uploading all produce a new object id, a new DEK and a new `stored_objects` row. Old objects are deleted after a grace period. So the provider cannot roll an object back to an earlier version: every earlier version has a different id, or a different KEK version in a header that no longer matches the database.

---

## 4. What gets encrypted

### 4.1 Encrypted

| Data | Where | How |
|---|---|---|
| Originals: photos, RAW, video | Bucket `o/` | OPHE, role 0x01, KEK = library key |
| Thumbnails (256 px), previews (2048 px), video proxies (720p), posters | Bucket `d/` | OPHE, roles 0x02–0x05. A thumbnail *is* the photo. |
| Face crops | Bucket `d/` | OPHE, role 0x06. Biometric source material. |
| Database backups (`pg_dump -Fc`) | Bucket `backups/<backup id>` | OPHE, role 0x40, KEK = system key, owner id = instance id |
| Library keys and the system key | Postgres and bucket `keys/` | Wrapped under `K_wrap` ([section 2.2](#22-library-keys-lk-and-the-system-key-sk)) |
| Bucket credentials | `storage_config.credentials_enc` | Sealed under `K_secrets` ([section 2.4](#24-instance-secrets)) |
| Vectors of pictures and faces | Postgres, `asset_vectors` and `face_vectors` | Sealed under a key derived from the library key ([section 2.6](#26-vectors-of-pictures-and-faces-and-text-in-photos)). Not in backups |
| Server thumbnail cache | Local disk | Stores ciphertext exactly as fetched from the bucket; decrypted per request |

No object metadata is sent to the provider: no `x-amz-meta-*` or `x-goog-meta-*` headers, `Content-Type: application/octet-stream`, and no plaintext checksum headers. Upload integrity checksums (`Content-MD5`, `x-amz-checksum-*`), if an adapter sends them, are computed over the ciphertext.

### 4.2 What stays plaintext, and why

| Data | Where | Why it is not encrypted by the application |
|---|---|---|
| File names, dates, GPS, place names, captions, tags, people names, album names | Postgres | Filters, facets, sorting and search run in SQL |
| Raw ExifTool JSON (`asset_metadata.raw`) | Postgres | Lets fields be re-derived without bucket reads. **Requirement:** ExifTool MUST NOT be run with binary extraction (`-b`) for this column, so embedded preview images and thumbnails never land in Postgres. |
| `phash`, `dominant_color`, `thumbhash` | Postgres | Near-duplicate search and placeholders. Low resolution, but derived from content. |
| Where faces are (`faces.box`, scores, which person) | Postgres | Grouping and the API read them. The vectors and the face pictures are sealed |
| Content SHA-256 | Postgres | Exact-duplicate detection ([section 6](#6-deduplication-and-hashing)) |
| Map tiles (PMTiles) | Bucket `tiles/` | Public OpenStreetMap data. Range reads reveal roughly which regions are viewed; operators who mind keep tiles on local disk ([07](../product-plan/07-map-and-places.md#42-where-the-tiles-come-from)). |
| `meta/instance.json` | Bucket | Instance id, format version, creation date and MKID. Nothing personal. |
| `keys/*.json` envelopes | Bucket | The wrapped key inside is encrypted; the surrounding JSON is not. |
| Model files | Bucket `models/<sha256>` | Public files of smart search, people and text in photos, checked against a pinned size and SHA-256 at every load. Not personal data |
| Tile cache | Local disk | Not personal data |

Column-level encryption of the Postgres data is not planned. It would break filtering and search, and its key would sit on the same host as the database ([03 section 5.6](../product-plan/03-architecture.md#56-the-postgres-volume)).

### 4.3 Operator duties that follow

The design moves the problem of protecting the most sensitive searchable data to the server host. The "Operator responsibilities" page ([03 section 12.3](../product-plan/03-architecture.md#123-operator-duties)) MUST say:

1. **Put the Postgres volume, the scratch directory, swap and the key file on an encrypted disk** (LUKS, FileVault, BitLocker). The admin page shows a reminder until the owner ticks "this host uses disk encryption". The server cannot verify it.
2. **Keep the key file out of the same backup as the database**, unless that backup is itself encrypted with a different secret. A host backup with both, plus the bucket, is everything.
3. **Keep the recovery kit offline**, for example on paper or in a password manager, and never in the bucket.
4. **Do not publish the database port**, and prefer a VPN-only deployment.
5. Plaintext `pg_dump` files the operator makes by hand are not encrypted. The built-in backup is.

---

## 5. Key lifecycle

### 5.1 First run

1. On start the server looks for a master key (file or environment) and reads `instance.id` and `crypto.master_key_id` from `settings`.
2. **Only if both are absent**, meaning a brand-new database with no instance, it generates MK, writes the kit string to `OPENPHOTOS_MASTER_KEY_FILE` (create with `O_EXCL`, mode 0600, `fsync` the file and its directory), generates `instance.id`, and stores `crypto.master_key_id = MKID`. It then generates SK v1 and stores it wrapped.
3. The setup wizard ([OP-020](../product-plan/10-backlog.md#op-020--web-client-api-client-sign-in-and-setup-wizard)) shows the recovery kit. **Until the kit is confirmed, no bucket is connected, no library key is created and nothing is uploaded.** `crypto.kit_confirmed_at` is null and every route except setup returns `409 setup_incomplete`.
4. After confirmation the owner connects the bucket (OP-016). The server writes `meta/instance.json` (with MKID) and the `keys/` envelopes, then creates the owner's library with LK v1.

Whatever the order (the owner's library may exist before the bucket, a member's comes later), no upload is accepted under a library key whose envelope has not been read back from the bucket, and the worker confirms all of them every 15 minutes ([server/README.md](../../server/README.md#key-copies-in-the-bucket)).

### 5.2 Recovery kit

**Kit string.**

```
payload = 0x01 ‖ MK (32) ‖ SHA-256("OpenPhotos/v1/recovery-kit" ‖ 0x01 ‖ MK)[0..4]     # 37 bytes
kit     = "OPK1-" ‖ groups of 5 of Base32(payload)                                    # RFC 4648 alphabet, no padding
```

That is 60 Base32 characters in 12 groups, for example (the test key from the vectors):

```
OPK1-AEAAC-AQDAQ-CQMBY-IBEFA-WDANB-YHRAE-ISCMK-BKFQX-DAMRU-GY4DU-PB6YA-XN2TA
```

Parsing ignores case, spaces and hyphens, requires canonical Base32, and checks the version and the 32-bit checksum. The checksum catches typing errors (a wrong key slips through with probability 2^−32); the correct key is then confirmed by its MKID and by unwrapping SK. The RFC 4648 alphabet is uppercase letters and digits, so the string fits the QR alphanumeric mode.

**Kit contents** (a printable page rendered by the web client; the browser's print dialog produces paper or PDF, so the server needs no PDF library):

1. The heading "OpenPhotos recovery kit", the instance URL, instance id, creation date and MKID.
2. The kit string, large, in a monospace font, in 12 groups.
3. A QR code of the same string (error correction level M). It is generated in the browser by a small MIT-licensed library or server-side with `segno` (BSD); pick one and verify its licence in OP-020.
4. Bucket provider, bucket name, region and endpoint. **No credentials.**
5. This text, word for word: "Anyone who has this key and can read your storage bucket can see your photos. If you lose this key and your server, nobody can recover your photos: not you, not the OpenPhotos project, not your storage provider."
6. Restore instructions: `openphotos restore --key-file <file> --bucket …` and a link to the docs.

The page is served with `Cache-Control: no-store`. The kit is shown **only** during setup and during a master-key rotation. There is no "show my key again" button: a stolen owner session must not become a permanent offline key to the bucket. An owner who has lost the kit rotates the master key ([section 5.4](#54-master-key-rotation)), which takes seconds and produces a new kit.

**Confirming the kit.** Before setup continues, the owner types two groups the wizard picks at random, one from groups 1–5 and one from groups 6–10. This differs from OP-019's "type back the last eight characters": the last eight characters are mostly the checksum (bytes 33–36 of the payload fall in characters 53–60), so typing them back proves the owner copied the end of the string, not the key. Owners are reminded every 6 months to confirm they still have the kit (OP-019), by typing two random groups again.

### 5.3 Startup checks (fail closed)

Both `api` and `worker` run these checks before touching the bucket or any key-dependent table.

| Condition | Behaviour | Message (shortened) |
|---|---|---|
| No instance in the DB, no key | First run ([5.1](#51-first-run)) | |
| Instance in the DB, no key configured or the file is missing | **Refuse.** Never generate a key. | "The master key file was not found at `<path>`. This instance uses key `<MKID>`. Restore the file from your recovery kit (`openphotos key restore`). Without it your photos cannot be read." |
| Both `OPENPHOTOS_MASTER_KEY` and `_FILE` set | Refuse | "Set only one of …" |
| File not parseable, or the checksum fails | Refuse | "The master key file is damaged (checksum mismatch). Restore it from your recovery kit." |
| File writable by group or others | Refuse | "Fix permissions: `chmod 600 <path>`" |
| File readable by others | Warn; still start (compose secrets are often mounted 0444; verify) | |
| MKID ≠ `crypto.master_key_id` | Refuse, unless a rotation is pending (below) | "This key (`<id>`) is not the key this instance uses (`<id>`). Did you restore the wrong kit?" |
| MKID matches but SK fails to unwrap | Refuse | "The key is right but the stored keys fail authentication: the database may be damaged or modified. Restore from backup." |
| Bucket `meta/instance.json` has another instance id or MKID | Refuse to use the bucket (OP-016 instance-marker check) | |

"Refuse" means the `api` process starts in a **key-error mode**: it serves only the static client and `/api/health`, which returns `503` with a machine-readable code (`master_key_missing`, `master_key_damaged`, `master_key_mismatch`, `keystore_auth_failed`). The client shows the explanation and the fix. The `worker` exits non-zero with the same message. No route reads or writes user data in this mode. These conditions are the startup canary from [03 section 5.5](../product-plan/03-architecture.md#55-key-management-backup-and-rotation): unwrapping SK *is* the canary, so no separate canary value is stored.

**Setup is complete only at `ready`.** Between key setup and the kit confirmation the master key is loaded (`kit_unconfirmed`) but no library key exists yet (they are created by the first confirmation) and every route that reads or writes encrypted data answers 409 `setup_incomplete`. The worker therefore claims no job before `ready`. A long-running process learns of key changes made by another through `NOTIFY openphotos_keys`, sent in the transaction of setup, the kit confirmation, a master or library key rotation and a restored key file (payload: the event name, never key material), and re-checks periodically as a backstop for changes outside the database (a key file replaced or removed). If its status leaves `ready` it stops using keys until it is back. A job that fails because the keys are not ready is put back without counting the attempt, so a slow confirmation never dead-letters work.

### 5.4 Master-key rotation

Rotation rewraps the KEKs and reseals the instance secrets. It rewrites no photo objects. Use it when an administrator leaves, when the host is rebuilt, or when the kit has been lost (but not stolen).

State machine (`crypto.rotation` in `settings`, code: `openphotos.keys.rotation`). The rule behind the order: at every moment, whatever crashes, each live KEK has a copy **in the bucket** that a **confirmed** kit opens.

1. **prepared.** The new key MK′ exists, and the owner types two groups of its kit. With a key file the server makes MK′, writes `<keyfile>.next` (0600, `fsync`) and shows the kit once. With an external key the owner makes it with `openphotos keys init` and adds it as a second secret, `OPENPHOTOS_MASTER_KEY_NEXT`. Nothing else has changed; abandoning is safe.
2. **copy.** Every non-retired KEK is wrapped under MK′, written to `keys/` beside the old copy, and read back. So is every KEK that only the bucket has and MK opens: after an older copy of the database was put back, those are the keys of people who joined since, and neither their photos nor a backup that knows them would open without a copy under MK′. The old copies and the marker stay. If the bucket does not answer, or holds another version of a key (`envelope_conflict`), the rotation stops here and the old key goes on.
3. **committed.** In **one database transaction**: insert the KEKs wrapped under MK′ (rows keyed by `master_key_id`), reseal `credentials_enc`, set `crypto.master_key_id = MKID′` and the confirmed kit's key id. The old wraps stay.
4. **switch.** Key file: rename `<keyfile>` to `<keyfile>.prev` and `<keyfile>.next` to `<keyfile>`. External key: a process that has both secrets uses the one the database names, and the owner then makes MK′ the main secret and deletes the second one. `meta/instance.json` names MKID′. From commit until step 5 **both kits** open everything in the bucket.
5. **finished.** Check once more that the confirmed kit is MK′'s and that every live KEK's copy under MK′ reads back and opens. Then delete the old copies and the old wraps (of a KEK the database does not know, only if a copy under MK′ opens). From now on every backup, however old, is restored with MK′'s kit and only with it. This is the only step that cannot be undone. With a key file it follows at once (or at the next check of the copies, every 15 minutes, if the bucket did not answer). With an external key the owner starts it, and it is refused until the api and the worker were both started with MK′ alone.

With a key file, `<keyfile>.prev` is deleted when the owner says that the new kit is stored.

Crash recovery needs no special step: with `prepared` the old key still applies, and the rotation goes on waiting for the owner, also over a restart: a kit the owner has just saved must not silently stop working (only if `<keyfile>.next` is gone, as after a restore, does the next start of the api void it); with `committed` the next start uses MK′ and goes on with step 4. A process that missed the commit cannot wrap anything new with the old key: every transaction that wraps or seals takes the key lock and compares its key with `crypto.master_key_id` first (`master_key_changed`).

**A database restored outside OpenPhotos.** If the database host puts back a copy from before a rotation, that copy names the old key and holds the old wraps, while the server has only MK′: `master_key_mismatch`. The bucket has every KEK under MK′. The error page, or `openphotos keys repair`, offers the owner to put those into the database, in one transaction, if the bucket's marker names this instance and this server's key and every copy opens. The bucket is only read. The time since that copy is kept as after a restore, so photos uploaded since then are not taken for orphans.

**What rotation does not do.** An attacker who already had the old MK *and* an old wrapped KEK (from the bucket, a database copy or an old backup) can still unwrap that KEK, and therefore every object written under it. Rotation helps when the old key is *lost*. When it may have been *copied*, the response is re-keying ([section 5.7](#57-compromise-response)). The old kit stays sensitive until every backup made before the rotation has expired (about 8 weeks with the default retention), because those dumps contain KEKs wrapped under the old MK.

### 5.5 Backups and restore

**Nightly database backup.** `pg_dump -Fc` streams through the OPHE encryptor (role 0x40, KEK = SK, owner id = instance id, object id = backup id, a UUIDv7) into a multipart upload at `backups/<backup id>`. Plaintext never touches the disk. The default retention is 14 daily and 8 weekly copies. The worker makes one a day; Admin > Storage shows the last success and any failure, and warns after 48 hours (OP-019). The dump contains wrapped KEKs and sealed credentials, never MK.

**Restore** (`openphotos restore`, OP-019), needing only the bucket credentials and the kit:

1. Read `meta/instance.json`.
2. List `backups/`, pick the newest backup (or `--backup <id>`), and unwrap its SK from `keys/sys/v<n>.<MKID>.json`. Any kit with such a copy works, so both do until a rotation is finished. A kit without one is refused (`master_key_mismatch`).
3. Decrypt the dump as a stream into `pg_restore` on an empty database. Any authentication failure aborts the restore.
4. **Reconcile keys.** If the dump's `crypto.master_key_id` differs from the kit's (the dump predates a rotation), replace the dump's wrapped KEK rows with the `keys/` envelopes for the current MKID. The bucket envelopes are authoritative for the current master key.
5. Start normally. The startup checks in 5.3 must pass.

**Recovery of the files alone** (`openphotos recover`, OP-065, [03 section 5.5](../product-plan/03-architecture.md#55-key-management-backup-and-rotation)), with or without a backup, needing only read access to the bucket and the kit. It writes nothing to the bucket. Another tool can do the same with these steps:

1. Decode the kit to MK and compute its MKID (5.1). List `keys/lib/` and `keys/sys/` and unwrap every envelope for this MKID with the instance id in it. `meta/instance.json` holds the MKID in use, for a clear message when the kit is wrong; it is not needed for decryption.
2. List `backups/`, newest first (the names are UUIDv7, so the last in order is the newest). Decrypt each as in "Restore" until one is good. It is a `pg_dump` custom-format archive: `pg_restore --data-only --file=-` turns it into text without a database. `assets` has the names, dates and SHA-256; `stored_objects` ties them to the keys under `o/`; `libraries` and `users` say whose they are. Its `crypto_header` and `library_keys` are second copies of the object headers and wrapped library keys.
3. List `o/`. For each object, read the 108-byte header, check that its role is 0x01 and its object id equals the key name, take the library key for its owner id and key version, unwrap the DEK, and decrypt chunk by chunk (sections 3 and 4). Only a stream whose last chunk is authenticated is complete: write to a temporary name first.
4. Compare the SHA-256 of the plaintext with the backup's. Without a backup there is nothing to compare with, but the chunks are authenticated.

Without a backup, names, albums, tags and hand edits are lost, and nobody can tell whether an object is missing; the files are not lost.

**Restore drill.** CI runs the full drill (OP-019): create an instance, upload the fixture library, back up, destroy the database, restore from bucket plus kit, compare. The release checklist repeats it by hand.

### 5.6 Library-key rotation (lazy re-encryption)

1. Create LK v+1, wrap it, insert it as `active`, set `libraries.key_version = v+1`, mark v as `retiring`, and write the `keys/` envelope. From that moment new objects use v+1.
2. A `rekey` background job walks `stored_objects WHERE library_id = L AND library_key_version < v+1`, in id order, in batches. For each object it reads the ciphertext, decrypts and verifies the whole object, encrypts under a new object id and a new DEK, and writes the new object. Then, in one transaction, it inserts the new `stored_objects` row and deletes the old one. The old bucket object is deleted after a 24-hour grace period, so in-flight range reads and cache entries drain.
3. **Routine rotation** runs the job at the lowest priority with a daily byte budget, which is what makes it lazy: old objects are re-encrypted over days or weeks. **Compromise re-keying** runs the same job at high priority. In both cases the UI shows the bytes to read and write and an egress estimate before starting ([03 section 4.6](../product-plan/03-architecture.md#46-cost-and-egress)). The job can be paused and resumes after restarts.
4. When no object references v, delete the vectors sealed under it (they are made again, [2.6](#26-vectors-of-pictures-and-faces-and-text-in-photos)), mark v `retired`, null its wrapped key in Postgres and delete its `keys/` envelope. Retired versions are never reused.

Media URLs name the asset and role, not the object id, and the decrypted bytes do not change, so browser caches stay valid across re-encryption.

### 5.7 Compromise response

| What may have leaked | Do this | Not needed |
|---|---|---|
| Bucket credentials | Revoke them at the provider; enter new ones; run the storage check; compare the bucket listing with `stored_objects` for deletions | Any key change: content stays confidential |
| An encrypted backup or bucket copy | Nothing cryptographic. Consider rotating bucket credentials. | Key changes |
| A plaintext database copy without the key file | Treat metadata, embeddings and face vectors as disclosed (this may oblige the operator to tell people). Rotate bucket credentials as a precaution. | Re-keying: keys in the copy are wrapped |
| The key file or the recovery kit | **Master-key rotation, then re-key every library** (high priority), then rotate bucket credentials. Until re-keying finishes, objects under old KEKs remain readable by whoever has the old MK plus old wrapped keys. | |
| A library key (for example from a memory dump) | Re-key that library | Master rotation |
| The running host | Rebuild the host from clean images. Then rotate the master key, re-key all libraries, rotate bucket credentials, revoke all sessions, reset passwords and passkeys, and treat all metadata as disclosed. | |
| A malicious operator | No technical remedy. Members should assume the operator can read everything ([09 R11](../product-plan/09-risks-and-open-questions.md#1-risk-register)). | |

Every key operation (generation, kit confirmation, rotation steps, re-key start and finish, restore) is written to the audit log with the actor and the MKID or key version. Key material never is.

### 5.8 Handling key material in the process

- Keys live in small objects whose `__repr__` and `__str__` print a fingerprint, never bytes. Exceptions carry ids and versions, never key bytes. OP-018's test greps captured logs for the test keys.
- MK is read once at startup. Derived subkeys and unwrapped KEKs are cached in process memory. DEKs and payload keys live only for the duration of an operation.
- Python cannot reliably wipe memory, and `mlock` is not attempted. Containers SHOULD run with core dumps disabled (`ulimit -c 0`), because core dumps would contain keys. Swap is covered by the disk-encryption duty.

---

## 6. Deduplication and hashing

- `assets.sha256` is the SHA-256 of the **plaintext** original, stored in Postgres and unique per library (as in the current schema). It is computed while the upload streams through the server ([section 7.1](#71-uploads)). It never goes to the bucket: object names are random, and no plaintext checksum header is sent.
- Deduplication is **per library**. The same file in two libraries is stored twice, under different DEKs and different ciphertexts.

**What leaks, and to whom:**

| Party | Learns |
|---|---|
| Provider (A1, A2) | Nothing from the hash: it never sees it. It does see that two objects have the same size. |
| Database thief (A4) | Equality between files, and confirmation that the library holds a specific known file (hash the candidate and look it up) |
| An authenticated member | Whether a file is already in *their own* library (`POST /uploads/check`). That is the point of the feature. |

This is acceptable for v1 because the database thief already has file names, dates, GPS, captions, tags, people names, image embeddings and face vectors. File-confirmation adds little to that. The plain hash is also useful in its own right: users can verify exports with ordinary tools, and the client can pre-check a file it hashed with WebCrypto.

A keyed alternative is cheap and keeps the client pre-check working: store `HMAC-SHA256(K_dedupe(library), SHA-256(plaintext))`, where the client still sends a plain SHA-256 and the server applies the HMAC. It would hide file confirmation from a database thief, at the cost of a less useful hash column. Raised as [open question 6](#101-open-questions-for-the-reviewer).

---

## 7. Uploads, streaming, caching and performance

### 7.1 Uploads

The upload API is specified in OP-023 and [03 section 9.1](../product-plan/03-architecture.md#91-upload). The rules below are what the encryption requires of it.

1. **Session creation** (`POST /api/uploads` with the declared size `L`). The server allocates the object id, generates the DEK, builds the header, and stores the **header** (which contains the wrapped DEK) in the `uploads` row. The plaintext DEK is never stored. `n` and the index of the final chunk follow from `L`.
2. **Part size.** The server picks the part size: a multiple of 64 KiB, 8 MiB by default, raised for files over about 78 GiB so the S3 limit of 10,000 parts holds (verify). Every part except the last covers whole chunks, so each part encrypts on its own with no state carried between requests. The ciphertext of a full 8 MiB part is X = 128 × 65,552 = 8,390,656 bytes; part 1 also carries the 108-byte header. Both are above the 5 MiB S3 minimum part size.
   - **The bucket's parts are cut to one size.** Cloudflare R2 assembles a multipart upload only if all parts but the last have the same size and the last is not larger ([R2: upload objects](https://developers.cloudflare.com/r2/objects/upload-objects/)); it answers `InvalidPart` otherwise. With the header in front, the client's parts give X + 108, X, X, … bytes, which R2 refuses from three parts on. So an upload of three or more parts is cut every X bytes of ciphertext: bucket part 1 is the header and part 1 without its last 108 bytes, and bucket part p is the last 108 bytes of part p−1's ciphertext (its *carry*) followed by part p without its own. If more than X bytes are left for the last one, the rest (at most 108 bytes) is one more bucket part, sent at completion; the part size is chosen so that this stays within 10,000.
   - The object is byte for byte the same, and nothing is encrypted for the cut: only finished ciphertext moves, so the nonce argument in 3.3 is untouched. A carry depends on its own part alone, and a part sent again gives the same one. It is kept in the API process's memory from the moment the part is encrypted, and in `upload_parts.carry` once the part is in the bucket; it is ciphertext, which the bucket holds as well.
   - A part therefore needs the one before it to have been encrypted. Sent together, they wait for each other for a moment (up to 20 seconds, without holding a place other parts need); after that the answer is `503 previous_part_missing` and the client sends the part again. `uploads.bucket_layout` records the cut: sessions from before it (1) keep theirs, and when the bucket refuses to assemble them they fail and the client starts again.
3. **Write-ahead part hash.** For each part the server buffers the full plaintext part in memory (bounded by the part size) and checks its length. It **records the part's plaintext SHA-256 in the database before** sending any ciphertext to the bucket. Only then does it encrypt (chunks `128·(p−1)` to `128·p − 1`, the final flag only on chunk n−1) and upload the bucket part.
4. **Retries.**
   - Server to bucket failed: re-encrypt the same plaintext. Same key, nonces and plaintext give identical ciphertext, so the provider learns nothing new.
   - Client re-sends a part that has a recorded hash. If the hash matches, accept it as a no-op (or resend identical ciphertext). **If it differs** (the file changed on disk, or a client bug), reject with `409 part_mismatch` and invalidate the session. The client starts again with a new session, which means a new object id and a new DEK.
   - Why this matters: encrypting two different plaintexts under the same payload key and nonce gives the provider the XOR of the two, and enough to recover GCM's authentication key and forge chunks. The provider can see an aborted or replaced multipart part, so "the second upload overwrote the first" is no defence.
5. **Completion.** The server checks the received total against `L`, finishes the multipart upload, and inserts `stored_objects` with `crypto_header`, `bytes` (ciphertext length), `plaintext_bytes` and `library_key_version`. A size mismatch aborts.
6. **Whole-file SHA-256.** The running hash state lives in the memory of the API process handling the session (`hashlib` state cannot be serialised). If a later part lands on a different process, or the process restarted, the completion step recomputes the hash by streaming the object back from the bucket and decrypting it. That costs one read. The alternative is session affinity; OP-023 decides.
7. **Google Cloud Storage.** GCS resumable uploads require every chunk except the last to be a multiple of 256 KiB (verify). The 8,390,656-byte ciphertext parts are not, so the GCS adapter carries a remainder of less than 256 KiB of **ciphertext** between parts in the `uploads` row. Storing ciphertext is harmless. The alternative is GCS's XML multipart API (verify) (OP-015).

Derivatives written by the worker (thumbnails, previews, proxies) are small enough to encrypt in one pass, or are streamed through the same encryptor without resumability.

### 7.2 Serving: streaming decryption

1. The endpoint (OP-029) checks the session and library, loads `stored_objects` (header, `plaintext_bytes`, key) and computes the range plan ([section 3.5](#35-range-reads)).
2. Headers: `Content-Length` (plaintext), `Accept-Ranges: bytes`, a strong `ETag` of `"<object id>"` (objects are write-once, so the id identifies the bytes; it also makes `If-Range` work), and `206` with `Content-Range` for range requests.
3. One ranged GET goes to the bucket (or the cache). Chunks are decrypted as they arrive, and each chunk's plaintext is written to the response only after its tag verifies.
4. On any authentication failure after the headers are sent, the connection is **reset**, not closed cleanly, and the object is logged as an integrity error and flagged in Settings › Storage.

### 7.3 Caching

| Cache | Contents | Rules |
|---|---|---|
| Server ciphertext cache (local disk, LRU, `OPENPHOTOS_CIPHERTEXT_CACHE_BYTES`, **default 2 GiB** (amended from the 5 GB of the first draft); off while `OPENPHOTOS_CIPHERTEXT_CACHE_DIR` is unset, on in the compose stack) | Complete ciphertext of derivatives (thumbnails, small previews, posters) of at most 512 KiB, keyed by a hash of the object key; **never originals** (only keys under `d/` are accepted, and the caller only offers derivatives) | The file is the OPHE object byte for byte, as the bucket has it. Decrypted and verified on every hit; a 12 kB thumbnail costs about 10 µs. Objects are write-once and a regenerated derivative has a new object id and key, so nothing needs invalidating, but **purges must delete cache entries too** (`CiphertextCache.evict`): "delete all face data" and emptying the trash remove cached face crops and derivatives. A cached file that fails verification is evicted and the object is read from the bucket again. Written to a temporary name and renamed, so a file is never partial; concurrent requests for one object share a single bucket read. Plaintext is never cached on the server: what is on this disk is exactly as protected as the bucket, so the rule above is unchanged. The directory is mode 0700 and belongs on the same encrypted volume as the rest of the server state (section 4.3). **Deep-zoom tiles (OP-039):** a photo's tile pack is one object, too large to cache whole, so the cache keeps the *window of chunks* a tile was read from (the ciphertext bytes of one ranged GET, keyed `<pack key>#<first byte>-<last byte>`, at most 512 KiB). Same rules: ciphertext only, decrypted and verified on every hit (with the header from Postgres), evicted on purge (`library.purge.tile_window_keys` names them), optional for correctness. |
| Worker scratch | Decrypted media for decoders | Decrypted bytes stay in memory where possible: photos (OP-026) go to the decoder child over a pipe and no file is written. **Video (OP-028, amended from the first draft of this row).** ffmpeg must seek in its input (an iPhone file has its index at the end) and must write a seekable output (`-movflags +faststart` rewrites the file), and a one-hour clip is gigabytes, so the `video` stage writes the decrypted original and the proxy to `OPENPHOTOS_SCRATCH_DIR` (default: the system temp directory under `openphotos-scratch`). The first draft proposed a loopback range server so that the *input* never touches a file; that is not built. It needs `-protocol_whitelist` to allow `http,tcp` (ffmpeg could then reach any host, the hole the whitelist `file,pipe` closes), a token server in the worker, and ffmpeg's HTTP seeking is slow for an index at the end. The scratch file is the smaller risk. Rules: one directory per job, mode 0700, files 0600, a fixed name for the input (nothing user-supplied reaches the file system), free space checked first, removed in a `finally` on success, failure, timeout and cancellation, leftovers of a crashed worker removed by the next job after two days, the job log says `tmpfs` or `disk`. **Operator duty:** the directory must be a tmpfs (`tmpfs` mount or `shm_size`, sized for the largest video, `video_max_original_bytes` plus the proxy) or live on the encrypted volume, like swap and the Postgres volume (section 4.3); the default temp directory is neither in a container. Tools that need no seeking (LibRaw, OP-027) still read from memory. **Clips and pictures from large videos** (server/README.md) need no file for an MP4 or MOV with an ordinary index. Other files of up to 300 MB are packed again in the api's scratch directory, by the same rules. Falling back to disk is allowed only on the encrypted volume. |
| Browser HTTP cache | **Decrypted** thumbnails and previews (`Cache-Control: private, max-age=31536000, immutable`), video proxies (`private, max-age=86400`), originals (`private, no-cache`) | Never `public`, so no shared proxy may store them. Share-link responses are `private` with a short max-age. Sign-out offers "also clear cached photos on this device", which sends `Clear-Site-Data: "cache"` (verify Safari support). The service worker caches the app shell only, never media. |

Decrypted thumbnails in a browser cache are a deliberate trade-off ([03 section 6](../product-plan/03-architecture.md#6-serving-bytes-signed-urls-versus-encryption)): they protect nothing from the provider's point of view and are needed for a fast timeline. Protecting the device is the device owner's job.

### 7.4 Performance targets

Measured with `oph_vectors.py bench` on the machine that wrote this draft (Intel laptop CPU, Family 6 Model 142, one core, Windows, `cryptography` 51.0.1, OpenSSL 4.1.1): 64 KiB chunks encrypt at about 1.6 GB/s and decrypt at about 1.8 GB/s, about 36 µs per chunk. These are indicative numbers only, not targets.

| Target for OP-018 and OP-029 | Value |
|---|---|
| Streaming encrypt and decrypt, one core of the reference server (4-core x86-64, AES-NI), including Python framing | ≥ 500 MB/s |
| Same on arm64 (for example a Raspberry Pi 5, ARMv8 crypto extensions, verify) | ≥ 150 MB/s |
| Server CPU added to a warm thumbnail request | ≤ 0.5 ms (whole request ≤ 30 ms, OP-029) |
| Server CPU for a range read of up to 1 MiB, excluding bucket latency | ≤ 2 ms |
| Memory per download stream | ≤ 2 windows (8 MiB) |
| Memory per upload | ≤ 2 parts (16 MiB) |
| Read amplification for a range | ≤ 2 partial chunks (128 KiB) plus nothing for the header (it comes from Postgres) |

Encryption must never be the bottleneck. Home uplinks and bucket egress (≤ 125 MB/s at 1 Gbit/s) are slower than one core of AES-GCM.

---

## 8. Schema alignment and required changes

Against `server/src/openphotos/db/models.py` on `main`:

| Current column | Status | Change for OP-018/OP-019 |
|---|---|---|
| `libraries.key_version` (int, default 1) | **Keep.** Pointer to the active library-key version. | None |
| `libraries.wrapped_key` (bytea, nullable) | **Replace.** Lazy rotation needs several versions readable at once, and master rotation needs two wrapped copies at once. | Move to a new table `library_keys` and drop the column in the same migration |
| `storage_config.credentials_enc` (bytea) | **Keep.** Format defined in [section 2.4](#24-instance-secrets). | None. The MKID is inside the blob. |
| `stored_objects.wrapped_data_key` (bytea, nullable) | **Replace** with `crypto_header bytea NOT NULL` holding the full 108-byte header (which includes the wrapped DEK). Range reads need the whole header as AAD. | Rename and retype; `CHECK (length(crypto_header) = 108)` while `format_version = 1` |
| `stored_objects.library_key_version` | **Keep**; MUST equal the header's KEK version. Make it `NOT NULL`. | Index `(library_id, library_key_version)` for the re-key job |
| `stored_objects.format_version` | **Keep** (equals header byte 4) | None |
| `stored_objects.bytes` | **Clarify**: the ciphertext length in the bucket (storage accounting) | Comment |
| none | **Add** `stored_objects.plaintext_bytes bigint NOT NULL` | Needed for `Content-Length` and the final-chunk index without a bucket read |
| `stored_objects.role` CHECK | **Keep**; role codes map one-to-one onto header byte 7 | Backups do not go in this table (it requires `library_id`) |
| `uploads` | **Add** `object_id uuid`, `crypto_header bytea`, `part_size int`, `part_hashes jsonb` (part number to plaintext SHA-256), `gcs_remainder bytea` (ciphertext) | For the write-ahead part hash and resumability |

New tables:

```
library_keys(library_id uuid FK libraries ON DELETE CASCADE, version int, master_key_id bytea(8),
             wrapped_key bytea NULL /* 69 bytes; NULL once retired */, state text CHECK IN
             ('active','retiring','retired'), created_at, retired_at,
             PRIMARY KEY (library_id, version, master_key_id))
system_keys(version int, master_key_id bytea(8), wrapped_key bytea NULL, state text, created_at, retired_at,
            PRIMARY KEY (version, master_key_id))
db_backups(id uuid PK /* = object id */, key text UNIQUE, bytes bigint, plaintext_bytes bigint,
           crypto_header bytea, created_at, kind text CHECK IN ('daily','weekly'))
```

`master_key_id` is part of the key so that rotation step 2 can insert the new wraps beside the old ones in one transaction. New `settings` keys: `instance.id`, `crypto.master_key_id`, `crypto.kit_confirmed_at`, `crypto.kit_reminded_at`, `crypto.rotation`, `crypto.disk_encryption_ack`. `db_backups` is a convenience index: restore never depends on it, because it lists `backups/` in the bucket.

---

## 9. Test plan

### 9.1 Test vectors

[`encryption-vectors/vectors.json`](./encryption-vectors/vectors.json) is generated by [`encryption-vectors/oph_vectors.py`](./encryption-vectors/oph_vectors.py) from fixed inputs (no randomness), and `python oph_vectors.py check` reproduces it exactly. **These vectors come from the reference model in this directory. OP-018's implementation MUST reproduce them from its own code, independently, and both MUST be regenerated together if review changes the design.** A test in `server/tests` loads `vectors.json` and checks every field.

Inputs (all test-only):

| Input | Value |
|---|---|
| MK | `000102…1e1f` (bytes 0x00–0x1f) |
| instance id | `01940000-0000-7000-8000-000000000001` |
| library id | `01940000-0000-7000-8000-0000000000a1` |
| LK v1 | `a0a1…bebf` |
| SK v1 | `e0e1…feff` |
| KEK-wrap nonce | `101112131415161718191a1b` |
| Object `n` | id `01940000-0000-7000-8000-<n as 12 hex digits>`, DEK = SHA-256(`"test DEK n"`), wrap nonce = SHA-256(`"test wrap nonce n"`)[0..12] |

Master-key derivations:

| Value | Hex |
|---|---|
| `K_wrap` | `958ab23d159c7e20019d113c854bc5a93e50140f4c6141f0b8e117f90d9df3dd` |
| `K_secrets` | `ad3e0bd1a36cdea5be24d6ce00667d77b8e7ddd83dd83af83ad7d9bb82a074af` |
| `MKID` | `3c63b88bbee5fdbc` |
| Kit | `OPK1-AEAAC-AQDAQ-CQMBY-IBEFA-WDANB-YHRAE-ISCMK-BKFQX-DAMRU-GY4DU-PB6YA-XN2TA` |
| LK v1 wrapped (library `…a1`, version 1) | `013c63b88bbee5fdbc101112131415161718191a1ba441461686368d2825342f972adacb276d8216a0cece288794998f2cf21a006e32fdcc6ba410cb13d79a61009120aca3` |

Object vector 1: **empty plaintext**, role thumb256, object 1, 64 KiB chunks. One final chunk that is only a tag.

```
DEK         84d93751b81b6c356c3775ca628f76ca6437303f55ef9e6d96fadc3f09b8892b
payload key a6a885f2c2c5880f1e2c957c2d31b55684f2c7b33891c55e22da708ef5eb3699
object (124 bytes) =
  4f504845 01 01 10 02                          magic, version, alg, log2 chunk = 16, role = thumb256
  019400000000700080000000000000a1              library id
  01940000000070008000000000000001              object id
  00000001 01 000000                            KEK version 1, KEK kind library, reserved
  692eae1c97627678bb6492c7                      wrap nonce
  6a59b17cbd719c9b82f443a2aa96b505378a4231a3c61a05df3f3f14cd1d81d7
  27e582e379cf3c106f9738c995678665              wrapped DEK (32 + 16)
  d93c7116c072609ee7b0756a91563e93              chunk 0 (final): tag only
```

Object vector 2: **short plaintext**, role original, object 2. The plaintext is the ASCII string `OpenPhotos test vector: hello, bucket.` (38 bytes).

```
DEK         414cd93c36e836d170ebf3d176b3c488eb729436a2fa3499f479b7f9f79b718d
payload key 63ffc380bcdf8e20ced812bd6997df2f456075658ab687d674bd7c85ed467d35
object (162 bytes) =
  4f50484501011001019400000000700080000000000000a1019400000000700080000000000000020000000101000000
  f81186b1049ced0213882c36
  2afb7cc568a93b3525b7c76cf4b2b1ff4a4a0a2cea2aeb48f0bb714f1d76856bc677a57159133b073ce2772b2032a664
  74b512a32b4490c32d4e271a99af3fe0a6d1d6fcc5e56fb660997dfb54f70cb1af37faca1921      chunk 0 ciphertext
  1bdd8561ff672cdd46bb204d6b6d0a94                                                  chunk 0 tag (final)
```

Multi-chunk vectors (full hex in `vectors.json` where marked; for the others the plaintext follows the rule `byte i = i mod 251`):

| Name | Role | log2 C | Plaintext bytes | Chunks | Ciphertext bytes | Ciphertext SHA-256 | Full hex in JSON |
|---|---|---|---|---|---|---|---|
| small-chunks-3 | preview2048 | 12 | 8,292 | 3 | 8,448 | `8613bade0f33c0465ed4a29bf61999b5ea049ef6ab23716dfb1f3e566650fdf9` | yes |
| exact-2-chunks | original | 16 | 131,072 | 2 (last full and final) | 131,212 | `a48365fbfda7d8483faea44422fe583be8ae662837c663b421f0c4195df43d8e` | no |
| three-chunks | video720 | 16 | 132,072 | 3 | 132,228 | `76227a522b4b1834a1292cce8b5f49fbe7110570414d5a865f7e9e313ed3a306` | no |

Each entry also gives the header, the payload key and every chunk's tag. Two range vectors are included: `bytes=65530-65545` maps to ciphertext `bytes=108-131211` and returns `131415161718191a1b1c1d1e1f202122`; `bytes=132062-132071` maps to `bytes=131212-132227` with a skip of 990. There is also a sealed-credentials vector.

**Second implementation.** OP-018 adds a small independent decoder written in TypeScript on Node's WebCrypto (AES-GCM and HKDF are both available there) to the test tooling, and CI runs it over every vector. Two implementations in two languages agreeing on the vectors is the cheapest check that the specification, rather than one implementation's quirks, is what got tested.

### 9.2 Negative tests

`oph_vectors.py` runs these 28 cases against the reference model and fails if any is accepted. OP-018 MUST have a test for each one against the real library, and each must fail with the stated class of error (`FormatError` for structure, `AuthError` for a failed tag):

| Group | Cases |
|---|---|
| Header tampering | bit flip in the role byte; role changed to another valid role (with a matching expectation, so only cryptography catches it); object id changed; library id changed; KEK version changed; bit flip in the wrapped DEK; non-zero reserved byte; bad magic |
| Wrong keys | library key v2 used for a v1 object; KEK unwrapped under the wrong library id; wrong master key; secret opened under a different name |
| Chunk tampering | bit flip in a chunk body; bit flip in the final tag |
| Truncation | drop the final chunk; cut inside the final chunk; cut an exact two-chunk object to one chunk; header only |
| Reordering and extension | swap chunks 0 and 1; duplicate a chunk |
| Splicing and swapping | chunk from another object under the same library key; another whole object served under this object's key; chunks of another object decrypted with this object's database header |
| Wrong AAD | decrypt a chunk with another object's header |
| Encoding rules | extra empty final chunk after full chunks (tags valid, structure invalid); chunk 0 marked final in a two-chunk object |
| Rollback | old v1 ciphertext served against the v2 database header after re-keying |
| Kit | one character changed in the recovery-kit string |

Further required tests (OP-018/OP-019): property tests over random sizes (0, 1, C−1, C, C+1, k·C, random up to 8 MiB) and random ranges, comparing with the plaintext; encrypting two objects with the same plaintext gives different ciphertexts; memory stays bounded while encrypting a 6 GB stream; no key bytes in captured logs or exception text; every startup state in [section 5.3](#53-startup-checks-fail-closed); crash injection at each rotation step; a retried upload part with different bytes is rejected (`409 part_mismatch`).

### 9.3 "The bucket contains no plaintext"

An integration test in CI (MinIO) and in the scheduled provider runs:

1. Build a fixture library in which every input carries unique 16-byte **canary markers**: in JPEG comments, EXIF fields, XMP, a video metadata tag and file names. Include JPEG, HEIC, PNG, a RAW file and an MP4. Record each file's SHA-256.
2. Upload it all, let every pipeline stage run (thumbnails, previews, proxies, posters, face crops with faces on), run a database backup, and connect a second library.
3. **Dump the bucket** (list everything and download every object, with its metadata headers).
4. Assert:
   - Every object under `o/`, `d/` and `backups/` starts with `OPHE`, parses, has an object id equal to its key name, and decrypts with the instance keys.
   - No object outside `tiles/` and `models/` contains any canary marker, file name, plaintext SHA-256 (hex or raw), test key or kit string, or the credential strings.
   - No object outside `tiles/` and `models/` contains magic numbers of plaintext formats at any offset where they would be meaningful: `FF D8 FF` at offset 0, `ftyp` at offset 4, `Exif\0\0`, `PGDMP`, `RIFF…WEBP`, `\x89PNG`.
   - The bytes after each header pass a simple randomness check (byte-frequency chi-square), which catches an accidental plaintext or null-key path.
   - No object has user metadata headers; `Content-Type` is `application/octet-stream`.
   - Object names match `^(o|d)/[0-9a-f]{2}/<uuid>$`, `^backups/<uuid>$`, `^keys/…\.json$`, `^tiles/…`, `^models/[0-9a-f]{64}$`, or `meta/instance.json`, and nothing else.
5. The same test greps a plaintext `pg_dump` of the test database for MK, the kit string and unwrapped key bytes, and finds none.

---

## 10. Open questions and verify items

### 10.1 Open questions for the reviewer

1. **Is the zero nonce prefix sound** given per-object payload keys derived from a fresh DEK *and* the object id? Tink uses a random 7-byte prefix as well as a per-stream salt. We believe the prefix adds nothing when the key changes for every object; please confirm.
2. **Random-nonce AES-GCM for DEK wraps.** q wraps per library key give a collision probability of about q²/2^97. Should wraps use AES-256-GCM-SIV (RFC 8452, available as `AESGCMSIV` in `cryptography`; it worked in the 51.0.1 wheel tested here), or AES-KWP (RFC 5649) with the AAD moved into the HKDF info, so that the question disappears? Or is a documented budget with no counter enough?
3. **HKDF with an empty salt** for the master subkeys and the payload key. The IKM is uniformly random in both cases, so we use HKDF as a PRF with domain-separated `info`. Is anything gained by a salt (for example the instance id)?
4. **Authenticating the full header as every chunk's AAD**, in addition to binding `F` in the payload-key derivation. Redundant but cheap. Any reason to prefer one mechanism only?
5. **Streaming release of verified chunks** before the end of the object is reached ([section 3.4](#34-payload-key-nonces-and-chunk-encryption), step 6). Is aborting the HTTP connection enough for browser consumers, or should originals be fully verified before the first byte is sent (which costs latency on large files)?
6. **Plain or keyed content hash** in Postgres ([section 6](#6-deduplication-and-hashing))?
7. **Size padding.** Should originals be padded (for example Padmé) to reduce what sizes reveal to the provider? It costs storage and egress. We lean towards no for v1.
8. **Kit checksum.** Is a 32-bit truncated SHA-256 checksum the right choice, or would a checksum that can also locate a mistyped group help users more?
9. **Rollback model.** We rely on the database (which object id, which KEK version) to defeat rollback and swapping. An attacker who can write to Postgres is out of scope (assumption 4). Is that the right line?
10. **Object deletion by a bucket-credential holder** is detected, not prevented. Object Lock or retention would prevent it, but would conflict with "delete all face data" and trash purges. Is there a better middle ground?
11. **Multi-user GCM bounds** with many per-object keys: is anything needed beyond 256-bit keys?

### 10.2 Verify items

Resolved while writing this draft (the encryption row in [09 section 4](../product-plan/09-risks-and-open-questions.md#4-facts-flagged-verify)):

| Item | Result |
|---|---|
| Does Tink's Python streaming AEAD support random-access reads? | **No.** `tink` 1.16.1 (published wheel inspected on 2026-12-20) exposes only `new_encrypting_stream` and `new_decrypting_stream`, documented as not seekable. Re-check if a later release adds it; the decision in 3.6 has other reasons too. |
| `cryptography` licence | **Apache-2.0 OR BSD-3-Clause** (package metadata of `cryptography` 51.0.1). Compatible with AGPL-3.0 distribution; keep the notice. |
| AES-GCM chunk and nonce limits for the chosen chunk size | Worked out in [section 3.3](#33-limits). The formulas still need checking against the source (below). |

Still to verify:

| # | Item | Where |
|---|---|---|
| V1 | The GCM confidentiality and integrity bound formulas in section 3.3 against draft-irtf-cfrg-aead-limits (current revision) and NIST SP 800-38D | 3.3 |
| V2 | Multi-user security bound for AES-256-GCM with many independent keys | 3.3, Q11 |
| V3 | Tink's streaming AEAD wire format as summarised in 3.6 (header, HKDF inputs, nonce layout, first-segment offset), and random access in Tink Java and C++ | 3.6 |
| V4 | age v1 payload format as summarised in 3.6 (16-byte nonce, HKDF `"payload"`, 64 KiB chunks, 11-byte counter and last flag, empty final chunk only for empty payloads) | 3.2, 3.6 |
| V5 | `AESGCMSIV` and `Argon2id` availability in the `cryptography` wheels for linux/amd64 and linux/arm64 in the server image (both worked on Windows 51.0.1) | Q2, 2.1 |
| V6 | S3 limits: 5 TiB maximum object, 10,000 parts, 5 MiB minimum part; and the same for each S3-compatible provider on the tested list. **Cloudflare R2, from its documentation**: 10,000 parts, 5 MiB minimum, and all parts but the last of one size, which 7.1 item 2 follows and the bucket check tries with three real parts. Still open for the other providers | 3.3, 7.1 |
| V7 | GCS resumable upload chunk granularity (256 KiB multiples) and whether the GCS XML multipart API is a better fit | 7.1 |
| V8 | ffmpeg and ffprobe seeking over HTTP input from a loopback range server, for MP4/MOV with the index at the end, and LibRaw's input options. **Closed for ffmpeg by OP-028**: the loopback server is not built; ffmpeg reads a scratch file (7.3). Still open for LibRaw (OP-027). | 7.3 |
| V9 | `Clear-Site-Data: "cache"` support in Safari 17+ and iOS | 7.3 |
| V10 | File mode of compose secrets on the target Docker and Podman versions (affects the permission check in 5.3) | 5.3 |
| V11 | ARMv8 crypto-extension AES-GCM throughput through `cryptography` on a Raspberry Pi 5 | 7.4 |
| V12 | Licence and maintenance of the QR library chosen for the kit page (a JS library or `segno`) | 5.2 |

---

## 11. Differences from 03 and follow-ups

| 03 section 5 says | This design | Follow-up |
|---|---|---|
| Chunks of 1 MiB | **64 KiB** ([3.2](#32-chunking)) | Update 03 section 5.2 and the diagram after review |
| Magic `"OPH1"` plus a version byte | Magic `"OPHE"` plus a version byte, so the magic does not change between versions | 03 section 5.3 |
| Random 7-byte nonce prefix in the header | Zero prefix; the payload key is unique per object ([3.4](#34-payload-key-nonces-and-chunk-encryption)) | 03 section 5.3; review question 1 |
| Master key encrypts "passkey and session secrets" | Nothing needs it in v1; instance secrets are sealed under `K_secrets` | 03 diagram |
| Kit: type back the last eight characters | Type two random groups from the key part ([5.2](#52-recovery-kit)) | Amend OP-019 |
| Backups "through the same envelope format" | Same format, under a **system key** wrapped by the master key, so backups survive master rotation | 03 section 5.5, OP-019 |
| "A known canary" checked at startup | Unwrapping the system key is the canary; MKID gives an early, readable mismatch message | OP-019 |
| `libraries.wrapped_key` | `library_keys` table with versions and per-MKID rows ([8](#8-schema-alignment-and-required-changes)) | OP-018 migration |
| `stored_objects.wrapped_data_key` | `crypto_header` (full header) plus `plaintext_bytes` | OP-018 migration |
| Upload: "encrypts it chunk by chunk" | Plus the write-ahead part hash and the part-mismatch rule ([7.1](#71-uploads)) | OP-023 acceptance criteria |

---

## 12. Glossary

| Term | Meaning here |
|---|---|
| **AAD** (associated data) | Bytes that an AEAD authenticates but does not encrypt. Decryption fails if they differ. |
| **AEAD** | Authenticated encryption with associated data: confidentiality and integrity in one primitive. |
| **AES-256-GCM** | AES with a 256-bit key in Galois/Counter Mode. 12-byte nonce, 16-byte tag. |
| **At rest** | While stored, here in the bucket. The opposite of "in use" (in server memory) and "in transit" (on the network). |
| **Chunk** | A 64 KiB slice of plaintext, encrypted on its own with its own tag. |
| **DEK** (data key) | A random 256-bit key made for one object write. Stored only wrapped. |
| **End-to-end encryption (E2EE)** | Encryption where only users' own devices hold the keys and no server can decrypt. **OpenPhotos does not do this.** |
| **Envelope encryption** | Encrypting data with a data key and storing that key wrapped by another key. |
| **Fail closed** | When a key check fails, stop rather than carry on with reduced protection. |
| **Final flag** | The last byte of a chunk's nonce: 1 for the object's last chunk, 0 otherwise. Defeats truncation. |
| **Fixed header (`F`)** | The first 48 bytes of the object header: everything except the wrapped DEK. |
| **HKDF** | HMAC-based key derivation (RFC 5869). Used here to derive subkeys and per-object payload keys. |
| **KEK** | Key-encryption key: a library key or the system key. |
| **Library key (LK)** | A per-library, versioned 256-bit key that wraps the DEKs of that library's objects. |
| **Master key (MK)** | The instance's root key, held on the server host and in the recovery kit. |
| **MKID** | A public 8-byte fingerprint of the master key. |
| **Nonce** | A value that must never repeat under the same key. |
| **Payload key** | The AES key for an object's chunks, derived from its DEK and fixed header. |
| **Range request** | An HTTP request for part of a file (`Range: bytes=a-b`). Video seeking uses it. |
| **Recovery kit** | The master key written out (text and QR) for the owner to keep offline. |
| **Re-key** | Re-encrypting every object of a library under a new library key and new DEKs. |
| **Rotate (master key)** | Rewrapping library keys and the system key under a new master key. No object is rewritten. |
| **STREAM** | The construction for online authenticated encryption of long messages as numbered chunks, with a last-chunk marker. |
| **System key (SK)** | The instance-level KEK for database backups. |
| **Wrap** | Encrypting a key under another key with an AEAD. |

---

## 13. Plain-language summary

For the README, the setup wizard and Settings › Privacy. Copy MUST stay consistent with this text. It never uses the phrase "end-to-end", because that is not what this is ([09 R10](../product-plan/09-risks-and-open-questions.md#1-risk-register)).

> **How OpenPhotos protects your photos**
>
> Your photos and videos are encrypted on your OpenPhotos server before they are sent to your storage provider. The provider, or anyone who gets into your bucket, sees only scrambled data. They can tell how many files you have and how big they are, but not what is in them. If someone changes or swaps a file, OpenPhotos notices and refuses to show it.
>
> Your server keeps the keys. That is what lets it show your photos, make thumbnails, search them and group faces. It also means that whoever controls the server, including the person who runs it, can see everything in it. Names, dates, places, tags and search data are stored on the server's disk without this encryption, so that disk should be encrypted too.
>
> When you set up OpenPhotos you get a recovery kit. Keep it somewhere safe and offline. If you lose both the recovery kit and your server, nobody can get your photos back: not you, not the OpenPhotos project, and not your storage provider.
>
> This design has not yet been reviewed by an independent cryptographer.

Short form for tight spaces: **"Encrypted before it reaches your storage provider. Your server holds the keys."**

---

## 14. Review log

OP-017 requires review findings and responses to be recorded here. Until a review is recorded, the README and Settings must say that the encryption design has not been independently reviewed.

| Date | Reviewer | Document revision | Finding | Response | Status |
|---|---|---|---|---|---|
| | | | | | |
