# Smart search, tags and people: what they cost

Back to [index](./README.md). A decision paper for OP-048 to OP-052 (smart search and tags) and OP-053 to OP-057 (people). Nothing here is built. Prices and licences were read on 2026-12-23.

## Summary

**The money is small.** Both features stay off until you turn them on, and you see an estimate first. These are the expected costs on Cloudflare, on top of what you pay today, before any free allowance:

| Library | Smart search, once | People, once | Both, every month | Time to index, both |
|---|---|---|---|---|
| 220 items (today) | about $0.03 | about $0.03 | under $0.01 | a few minutes |
| 10,000 photos | $0.40 ($0.30 to $0.85) | $0.20 ($0.15 to $0.35) | under $0.10 | about 1.5 hours |
| 100,000 photos | $4.20 ($2.80 to $8.40) | $2.10 ($1.50 to $3.50) | $0.25 to $0.85 | about 14 hours |

These are estimates: no model has been run on Cloudflare yet. The first step of the work is to time 20 of your photos and show you the real figure before the rest is indexed.

**What you would get.** Smart search finds photos from a description, such as "dog on a beach". People groups photos by face, and you type the names.

**Recommendation**

1. **Smart search: yes, in a small first version.** One search box and "More like this". It uses Google's SigLIP model (Apache-2.0, free for any use), in the worker container you already have.
2. **Do not use the database's vector extension (pgvector).** It is not needed at 100,000 photos: comparing them all took 0.04 seconds in a test. Without it you avoid an open question about database permissions and a possible move to a larger database ($5 to $13 a month per step), and the search data can be stored encrypted.
3. **Tags: later.** They cost almost nothing to compute, but need a tested label list and a review screen.
4. **People: wait.** The cost is not the obstacle. Face data is biometric, your partner and everyone else in the photos is affected, and it is not clear which photos the only suitably licensed face model was trained on. Decide after using smart search for a while.

**Decided on 2026-12-24** ([Q22](./11-decisions.md)): build both, on by default, without pgvector. Where this paper says "off until you turn it on", [search-and-people](../design/search-and-people.md) now applies.

## 1. How sure each number is

* **Measured**: run for this paper, on a laptop (Intel i5-8265U, one thread, random vectors).
* **Documented**: published by the maker, or in a public benchmark, with a link.
* **Estimated**: worked out here from the other two. Treat it as right to within a factor of two.

## 2. The models

### 2.1 Licences

| Model | Used for | Licence of the weights | Verdict |
|---|---|---|---|
| [SigLIP base patch16-224](https://huggingface.co/google/siglip-base-patch16-224) (the plan's default) | Search, tags | Apache-2.0. The card states no other limits. English | **Use** |
| [SigLIP 2 base](https://huggingface.co/google/siglip2-base-patch16-224) | Search, tags | Apache-2.0. The paper calls it multilingual | Use it if searching in other languages matters; the text part is 2.5 times larger |
| [OpenCLIP ViT-B/32, LAION-2B](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K) (a common choice for the plan's fallback) | Search, tags | MIT, but its card says that any deployed use is out of scope | **Avoid.** The licence allows it, the authors advise against it |
| [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) | Finding faces | MIT | Fits |
| [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) | Comparing faces | Apache-2.0 | Fits, with the caveat below |
| [InsightFace](https://github.com/deepinsight/insightface) models (`buffalo_l` and others) | Comparing faces | The code is MIT; the models are for non-commercial research only | **Rule out.** AGPL-3.0 lets everyone use OpenPhotos commercially, so it cannot ship them |

Apache-2.0 and MIT weights can be distributed with an AGPL-3.0 project, with their notices in `THIRD_PARTY_NOTICES.md`. The library that runs them, onnxruntime, is MIT.

**The caveat on SFace.** Its page does not say which photos it was trained on. The authors' [training code](https://github.com/zhongyy/SFace) names three public face collections. One, MS1MV2, derives from MS-Celeb-1M, which [Microsoft took offline in 2019](https://fortune.com/2019/06/07/microsoft-facial-recognition/) after criticism that the people in it had not agreed. The licence covers the file, not how the faces were collected. YuNet's [training code](https://github.com/ShiqiYu/libfacedetection.train) uses the WIDER FACE collection, whose terms were not checked for this paper.

### 2.2 Size, memory and time

"int8" is a compressed form of a model: smaller and usually faster, with some loss of accuracy that nobody has measured here.

| Model | File size (documented) | Memory in use (estimated) | Time on one CPU core |
|---|---|---|---|
| SigLIP, image part | [372 MB; int8 94 MB](https://huggingface.co/Xenova/siglip-base-patch16-224/tree/main/onnx) | 0.8 GB; int8 0.4 GB | **1 to 3 s per photo, 1.5 s expected** (estimated) |
| SigLIP, text part | 441 MB; int8 111 MB | int8 0.3 GB | 0.2 to 0.4 s per new search (estimated) |
| SigLIP 2, text part | [1.13 GB; int8 283 MB](https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/tree/main/onnx) | int8 0.6 GB | similar to SigLIP |
| YuNet | 0.23 MB | under 0.1 GB | 0.2 to 0.4 s per 2048 px preview (estimated) |
| SFace | 39 MB | 0.1 GB | 0.03 to 0.07 s per face (estimated) |
| Both face models | | | **0.3 to 1 s per photo, 0.5 s expected**, with 1.5 faces per photo (estimated) |

Where the estimates come from:

* A model of the same design and size (ViT-B/16) took [0.47 s for two images on 4 virtual CPUs](https://huggingface.co/datasets/optimum-benchmark/cpu/blame/71e97617ccfbee8e9c38a62fd0fa26a9ebf8dd13/cpu_inference_transformers_image-classification_google/vit-base-patch16-224/benchmark.json) of an AMD EPYC 7763, or 0.94 CPU-seconds per image, with a peak of 855 MB (documented).
* The SigLIP image part itself took [31 ms on a 14-core i9-10940X](https://github.com/huggingface/pytorch-image-models/tree/main/results) and 120 ms on an i7-12700H laptop (documented; cores used not stated).
* We add time to fetch, decrypt and decode the preview. A video counts as three pictures.
* YuNet and SFace took [0.7 ms and 5 ms on an i7-12700K](https://github.com/opencv/opencv_zoo/tree/main/benchmark), and 6 ms and 69 ms on a Raspberry Pi 4, YuNet on a tiny 160 x 120 picture (documented). A preview has about 160 times as many pixels.
* Cloudflare does not say which processor a container gets, or whether its CPUs are shared.

## 3. Where it runs

| | Existing worker (recommended) | Separate container that sleeps | Your own computer |
|---|---|---|---|
| 100,000 photos, smart search | $4.20, about 10 hours | $3.80, about 21 hours (2 CPUs, 4 GiB) | $0 to Cloudflare; hours to days |
| Effect on photo processing | Shares 4 CPUs. New uploads must go first | None | None |
| Memory | Fits: 12 GiB, of which photo processing can use about 9 GiB | Its own | Its own |
| Extra to build and keep | A new kind of job | A fourth container, with its own waking, sleeping and deploy steps | A program to install and update, with access to decrypted photos |
| New photos | Indexed while the worker is awake anyway | One more start per upload | Wait until the computer is on |

The separate container saves cents and costs upkeep. Your own computer saves about $4 once, and puts a key to the library on one more machine. Both can be added later: the work is the same kind of job.

**Keeping photo processing fast.** The worker indexes only when no upload, thumbnail or video job is waiting, one photo at a time, and checks again after each photo. A new upload then waits about a second at most. While it works through an old library, the worker stays awake: that is the cost in the table.

**Where the models live.** The worker's disk is wiped at every stop, so there are two choices:

* **In the image:** simple, but adds about 205 MB (int8) for everyone, also with the feature off. Cloudflare says that [larger images can start more slowly](https://developers.cloudflare.com/containers/faq/).
* **In your bucket (recommended):** when you turn the feature on, the worker downloads the pinned files once, checks their SHA-256 and stores them in your bucket. Later it reads them from there, only when there is something to index. Reading 94 MB should take a few seconds (estimated) and costs nothing in transfer.

**Searching** happens in the api container, which has 6 GiB of memory. It needs the text part of the model (0.3 GB) and the search data (0.3 GB at 100,000 photos). The first search after the api has slept would take an estimated 3 to 10 seconds at 100,000 photos; loading when somebody opens the search box hides most of that. Later searches should take about half a second (estimated).

## 4. Searching without pgvector

**Is pgvector available?** Yes: PlanetScale lists [version 0.8.5 for Postgres 18](https://planetscale.com/docs/postgres/extensions). Whether we may turn it on is not clear:

* The [pgvector page](https://planetscale.com/docs/postgres/extensions/pgvector) asks for a role with superuser privileges, and pgvector does not mark itself as safe for other roles (`trusted` is absent from its [control file](https://github.com/pgvector/pgvector/blob/v0.8.5/vector.control)).
* PlanetScale [gives nobody a superuser](https://planetscale.com/docs/postgres/postgres-compatibility), but says that most such operations work with its default `postgres` role.
* So it probably works with the default role and may not with a separate role made for OpenPhotos. Only a try on a test database, or PlanetScale's support, settles it.

**What happens without it?** Each photo becomes 768 numbers. The api keeps them in memory and compares all of them with the search:

| 100,000 photos | Result |
|---|---|
| Compare all and take the best 500, one thread | **40 ms** (measured) |
| The same, with the numbers kept at half size to save memory | 0.58 s (measured) |
| Memory | 307 MB, or 154 MB at half size |
| Storage | 154 MB (15 MB at 10,000 photos) |
| All 150,000 faces with each other, for the first grouping | about 4.5 minutes on one thread (measured on a part, scaled up) |

It compares every photo, so it misses none, and filters by date or album stay exact. pgvector's index is approximate and can miss some.

| | Without pgvector (recommended) | With pgvector |
|---|---|---|
| Database permission | None needed | Has to be tried |
| Database size | No change | Table and index need an estimated 0.4 to 0.5 GB at 100,000 photos, and work best in memory. The small sizes have [0.5 to 2 GiB](https://planetscale.com/pricing); each step up costs $5 to $13 a month (single node) |
| Encryption | Can be stored encrypted | Must be readable by the database |
| Restoring a backup | Any Postgres | Only one that has pgvector |
| Limit | Comfortable to several hundred thousand photos per server (estimated) | Millions |

This changes the plan: [03](./03-architecture.md), [05](./05-classification-and-search.md) and [06](./06-faces-and-people.md) assume pgvector. If you agree, record it in [11](./11-decisions.md).

## 5. The cost in detail

### 5.1 Prices

| What | Price | Source |
|---|---|---|
| Container CPU | $0.000020 per vCPU-second used | [Containers pricing](https://developers.cloudflare.com/containers/pricing/) |
| Container memory | $0.0000025 per GiB-second, whether used or not | the same |
| Container disk | $0.00000007 per GB-second | the same |
| Included each month | 375 vCPU-minutes, 25 GiB-hours, 200 GB-hours | the same |
| R2 storage | $0.0185 per GB-month ($0.015 until 2027-03-15 for subscriptions from before 2027); 10 GB free | [R2 pricing](https://developers.cloudflare.com/r2/pricing/) |
| R2 writes and reads | $4.50 and $0.36 per million; 1 and 10 million free; no transfer fee | the same |
| Database storage | $0.125 per GB-month after the first 10 GB | [PlanetScale pricing](https://planetscale.com/docs/postgres/pricing) |
| Database transfer | $0.06 per GB after 100 GB a month (10 GB on the smallest single-node size) | the same |

Database prices are the published examples; they vary by region.

A worker (`standard-4`: 4 vCPUs, 12 GiB, 20 GB) costs $0.11 an hour for memory and disk, and $0.40 an hour with all four CPUs busy.

### 5.2 One-time: indexing the library

`photos x seconds x $0.000020` for CPU, plus `photos x seconds / 4 / 3600 x $0.113` for memory and disk.

| | 220 | 10,000 | 100,000 |
|---|---|---|---|
| Smart search, CPU (1.5 s) | $0.01 | $0.30 | $3.00 |
| Smart search, memory and disk | under $0.01 | $0.12 | $1.18 |
| Reading the previews from R2 | $0 | under $0.01 | $0.04 |
| **Smart search** | **about $0.01** | **about $0.42** | **about $4.20** |
| People, CPU (0.5 s) | under $0.01 | $0.10 | $1.00 |
| People, memory and disk | under $0.01 | $0.04 | $0.39 |
| Writing face pictures to R2 | under $0.01 | $0.07 | $0.68 |
| **People** | **about $0.01** | **about $0.21** | **about $2.10** |

Each run also keeps the worker awake for 10 minutes afterwards ($0.02), which is most of the cost at 220 items. Changing the model later means paying the one-time cost again.

### 5.3 Every month

| | 10,000, with 300 new photos a month | 100,000, with 2,000 new photos a month |
|---|---|---|
| Indexing new photos, both features | $0.02 | $0.11 |
| Database storage (search and face data) | under $0.01 | $0.03 |
| Copies in the daily backups (22 kept) | $0.01 | $0.09, or $0 if left out (section 6) |
| Face pictures in R2 (1.2 GB at 100,000) | under $0.01 | $0.02 |
| Loading search data into the api, 60 times | $0 | $0 to $0.56, depending on the database's included transfer |
| **Total** | **under $0.10** | **$0.25 to $0.85** |

A search itself costs a fraction of a cent per hundred. Tags are computed from the same numbers, so they add almost nothing.

### 5.4 What the switch shows

1. Before anything is downloaded: the number of items in **both** people's libraries, the range from the table above, the size of the download and where it comes from.
2. After you agree, it indexes 20 photos and stops. It then shows the measured time and cost for the rest, and asks again.
3. While it runs: progress, cost so far, and **Pause**. It stops by itself and asks if the cost passes the figure you agreed to.

The prices sit in one file with the date they were read, and the screen shows that date.

## 6. Privacy

Nothing is sent to an outside service. "Your own server" here means your Cloudflare account, which runs the code and holds the master key ([Trust](../deploy-cloudflare.md#17-trust-what-cloudflare-can-see)).

| | Smart search and tags | People |
|---|---|---|
| What is stored | 768 numbers per photo; tags | Where each face is, 128 numbers per face, a small face picture, the names you type |
| How sensitive | The numbers can be partly turned back into a rough picture | **Biometric.** The numbers identify a person, and in many places the law treats them specially |
| Encrypted | Yes, with the library's key, if we skip pgvector. Tags are readable by the database, like album names | Yes for the numbers and face pictures. Names are readable by the database, like album names |
| In the daily backups | Leave the numbers out: they can be made again | Leave the numbers out, so deleted face data does not stay in the backups for up to 8 weeks. Names and corrections stay in |
| Exported | Tags you accepted. Never the numbers | Names only if you tick a box. Never the numbers or face pictures |
| Deleted | With the photo, or all at once with one button | The same. Turning it off offers to delete everything |

* The api and the worker see the numbers in the clear while they work, as they do your photos.
* PlanetScale keeps short-lived backups of its own. They would hold only the encrypted form of the numbers, but names in the clear.
* Search words are not written to a log or stored, as [05](./05-classification-and-search.md#6-search) already requires.

**What your partner could see** (proposed; none of this exists yet)

* **Search** covers your partner's own photos and the albums you share with them, checked by the same rules as everywhere else. Photos you have not shared never appear, not even as a count.
* **Tags** the model suggests in a shared album come from the picture they can already see. Tags you typed yourself should stay private to you.
* **People** is separate for each library. Your partner does not see your groups or names, and must turn it on for their own library. Faces are never matched between the two libraries.
* **You pay for both.** Turning smart search on indexes both libraries, so your partner should be told; the app says so when they next sign in.
* **Ask first about faces.** Your partner is in your photos, and so are friends and children who cannot agree. The law on this was not reviewed for this paper ([06, section 7](./06-faces-and-people.md#7-operator-responsibilities)).

## 7. The smallest useful version

**Version 1: search by description**

* The switch with the estimate, the 20-photo trial, pause, and "Delete all search data" (part of OP-048).
* A low-priority job that indexes photos, and videos from three frames.
* A search box that ranks photos by the description, together with today's filters, and "More like this" in the viewer (part of OP-052).
* SigLIP base in int8, stored in the bucket. First we compare it with the full-size model on public pictures; if it is clearly worse, only the image part goes back to full size.

Left out: tags, turning a sentence into filters ("beach last summer"), GPU support, and people.

**Version 2: tags**, if you miss them: OP-049, OP-050 and OP-051. The tests need public photo collections, whose terms are read first.

**Version 3: people**, as a decision of its own: OP-053 first (warning, off switch, delete everything), then the rest.

## 8. Not settled yet

| Question | How to settle it |
|---|---|
| Real time per photo on Cloudflare | The 20-photo trial. At 3 s per photo, 100,000 photos cost $8.40 instead of $4.20 |
| How much accuracy int8 loses | Compare both forms on public pictures (OP-049) |
| Memory in use | Measure it in the worker during the trial |
| Whether our database role may turn on pgvector | Only matters if you prefer pgvector: try it on a test database |
| Which faces SFace learned from, and the terms of WIDER FACE | Ask the authors, before any work on people |
| The current database size and its included transfer | Look in the Cloudflare dashboard |
