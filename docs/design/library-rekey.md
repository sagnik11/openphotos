# Giving a library a new key (OP-067, part 2)

**Status: designed on 2026-12-23, parked. Not built.** Build it when someone needs it: it only matters after a key has leaked, and it adds an automatic deletion of originals. Rotating the master key ([encryption.md, section 5.4](./encryption.md#54-master-key-rotation)) is part 1.

## Decisions

1. **Rewrite the files. Do not rewrap their keys.**
2. **Up to 8 files under 8 MiB at once** (at most 64 MiB of memory), larger ones one at a time. One at a time throughout would make the thumbnails of a large library take longer than its originals.
3. **If the owner says that a key was copied, refuse to start until the master key has been rotated.** Otherwise the new library key is wrapped under the leaked one. Without that reason, only advise it.

### Why not rewrap

In OPHE v1 the whole 108-byte header is associated data of every chunk, and the header holds the wrapped file key and the library key version. With another wrapped key no chunk opens. Rewrapping would need a second format, with the old header encrypted inside the new one, in every reader and in `openphotos recover`. It would also protect less:

| Someone had the old library key and | Rewrapped | Rewritten |
|---|---|---|
| gets into the bucket only after the old files are deleted | protected | protected |
| has old headers or file keys (a brief look at the bucket, or a database backup, which contains every header), and gets into the bucket later | not protected: the file keys are the same | protected |
| has copies of the photos | not protected | not protected |

A library key can only be had with the master key **and** its wrapped copy from the bucket or a database copy, so the second row is the likely one. Neither helps while the bucket's old access keys still work, or against someone who has the system key (OP-071). The order after a leak is: master key, bucket access keys, then the libraries.

## States

Migration: `rekey_runs`, and `rekey_objects` (old id and key, new id and key, state). The new object's id is derived from the old id and the new key version, keeping the UUIDv7 time. Every attempt has a fresh file key.

| State | What happens | After a crash |
|---|---|---|
| `preparing` | Key v+1 is saved, copied to the bucket, read back, then made active | The same v+1 is used again |
| `running` | Per object: a row in `rekey_objects`; read and verify the old file; write the new one; read it back in full and compare the SHA-256; swap the rows in one transaction | Until the swap the old file counts. A finished new file is reused only if it opens with its own header, else overwritten |
| `settling` | Uploads that began under v end (sessions live up to 7 days) and are converted | Looks again |
| `backing_up` | A new database backup, read back | Makes another |
| `waiting` | At least 24 hours since the last swap, for downloads that are running | Goes on |
| `deleting` | Before each batch: the confirmed kit is the active key's, every live key's copy opens with it, and each new file opens. Then the old files are deleted | Deleting twice does no harm |
| `done` | The vectors sealed under v are deleted and made again under v+1 ([encryption.md, 2.6](./encryption.md#26-vectors-of-pictures-and-faces-and-text-in-photos)); v is retired and its wrap erased, then its copy in the bucket is deleted | Repeats the last step |

The owner starts it after seeing the number of files, size, bucket operations, time and temporary storage. It can be paused at any time, and a library with both keys works for as long as they like. After a restore it comes back paused. A damaged original stays under v, is listed, and stops the run before `deleting`.

**Reads.** Every row names its object, header and key version, and the server can use both versions. Browsers fetch thumbnails once more, because the ETag contains the object id. The swap keeps `created_at` and points `asset_tiles.object_id` at the new pack.

## Files without a row, and a database that is set back

An original without a row is never deleted ([server README, "Orphan sweep"](../../server/README.md#orphan-sweep)). Therefore:

- `rekey_objects` counts as a reference, so a run that is not finished does not show up as "Files without a photo". A purge deletes both copies.
- `deleting` would be the only automatic deletion of originals besides the trash purge. It needs the row that names the replacement, the replacement opening from the bucket at that moment, and a database that does not look set back.
- **The database goes back to before the run, and the old files are deleted.** Its rows name files that are gone, while the new originals are in the bucket and stay there. The key repair and `openphotos backup restore` then derive the new id of each missing file, check the header in the bucket under v+1, and correct the row. Derivatives that are missing are made again. This has to ship together with `deleting`.
- The restore must also accept a backup that has v live although its copy in the bucket is gone (`reconcile_rows` refuses that today).

## Cost on Cloudflare R2

Calculated, not measured. Six files per photo (original, three thumbnails, preview, tiles); per file one write and three reads, and for a file over 8 MiB one write per 8 MiB plus two. Prices as in [smart-search-costs.md, section 5.1](../product-plan/smart-search-costs.md#51-prices); check there that `GET` and `HEAD` are Class B before showing numbers to an owner.

| | Writes | Reads | Operations cost | Extra storage until deleted |
|---|---|---|---|---|
| 260 photos of 50 MB | 3,600 | 4,700 | within the free amount | 14 GB |
| 100,000 of 5 MB | 600,000 | 1.8 million | within the free amount | 0.55 TB, about $0.34 a day |
| 100,000 of 50 MB | 1.4 million | 1.8 million | up to $4.50 | 5.5 TB, about $3.40 a day |

The free amount is per month and shared with everything else in the account. The time is unknown until measured; the page should estimate it from the first files of the run.

## Tests

- Stop the process at every database write and every bucket call, in every state. After each stop every photo opens with only the bucket and the confirmed kit, `openphotos recover` works, and a backup from every earlier state can be restored.
- Two attempts at one object never share a file key.
- Purges, uploads, exports, ZIP and video downloads during a run finish, or fail clearly and work on the next try.
- When it is done, no object opens with the old key, and all open with the new one.
- A normal start and normal uploads write nothing new.
