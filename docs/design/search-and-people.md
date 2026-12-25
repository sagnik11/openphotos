# Smart search and people: the design being built

This is the contract between the server and the client for smart search (OP-048, OP-052), people (OP-053 to OP-057) and text in photos (OP-070; what is particular to it is in section 10). Where it differs from the product plan ([05](../product-plan/05-classification-and-search.md), [06](../product-plan/06-faces-and-people.md)), this file and [11-decisions](../product-plan/11-decisions.md) win. Costs and model licences: [smart-search-costs](../product-plan/smart-search-costs.md).

## 1. Decisions

1. **Smart search and people are on by default** (owner, 2026-12-24). This replaces the opt-in of Q4. People stays labelled "Experimental". **Text in photos is off** until the owner turns it on.
2. Because nobody is asked first, everybody is **told**, and can say no in one step: a notice in the app (section 6), a switch per feature, and "Delete" for everything a feature has stored.
3. **No pgvector.** Vectors are encrypted in ordinary columns; the server compares them in memory. No extension, no superuser.
4. **Tags are only suggested** (section 11): nothing is tagged without the user saying so. **Not in this version:** GPU support, drawing a box around a missed face, matching people between libraries (never).
5. Nothing is sent to an outside service. The only outside request is the one download of the model files.

## 2. Switches

| Level | Where | Default | Effect of off |
|---|---|---|---|
| Server, by the operator | `OPENPHOTOS_SMART_SEARCH`, `OPENPHOTOS_FACES`, `OPENPHOTOS_TEXT` = `on` or `off` | `on` | The feature is absent: its routes answer 404, no job is queued, no model is fetched |
| Server, by the owner | Admin settings, table `settings` | on (no row means on); text in photos: off | Work stops, the feature is hidden for everybody; stored data stays until deleted |
| One library, by its user (people only) | Account settings | on (no row means on) | The same, for that library |

Turning a switch off offers "Turn off and delete" (highlighted) and "Turn off, keep the data".

`POST` and `PUT` changes to the server switches are the owner's only and go to the audit log.

**Spending.** Where the server knows its price (Cloudflare Containers; one file holds the prices and the date they were read), the indexer times the first 20 items of each feature and estimates the rest. The time is what passes from one item to the next, waiting for the database and the bucket included, and the processor time includes that of the decoder, for that is what is paid. If the rest is estimated above **$1.00**, it pauses in the state `needs_ok` and the owner sees the figure with "Continue" and "Turn off". "Continue" is about that feature only (`true` instead of its name: all that wait) and allows half as much again as was estimated; above that it asks once more. Below $1.00 it carries on. The owner can pause at any time. On other servers the cost is `null` and nothing pauses.

## 3. Models

| Use | Model | Licence |
|---|---|---|
| Search | SigLIP base patch16-224, int8 ONNX, image and text parts, and its tokenizer | Apache-2.0 |
| Finding faces | YuNet (OpenCV Zoo) | MIT |
| Comparing faces | SFace (OpenCV Zoo) | Apache-2.0 |
| Finding and reading text | PP-OCRv6: tiny for finding, small for reading | Apache-2.0 |

* `server/src/openphotos/ml/manifest.json` pins for each file: source URL at a fixed revision, size, SHA-256, licence. A file whose size or hash differs is refused.
* The worker fetches a file once, checks it and stores it in the library bucket under `models/<sha256>`. Later it is read from there and **checked again** before use. The files are public, so they are not encrypted. The orphan sweep must leave `models/` alone.
* They are fetched only when there is something to index, and never by the api on a request path other than the text part for a search.
* Runtime: `onnxruntime` (CPU) and `tokenizers`. Imported only inside `openphotos.ml`, lazily, so a process that does not use them starts as fast as before. Sessions are dropped after some idle time.
* What is publicly known about the training data goes into `THIRD_PARTY_NOTICES.md`.

## 4. Data

Migration 0028 creates all of it, except the two tables 0029 adds and the one of 0031.

| Table | Columns that matter | In backups |
|---|---|---|
| `asset_vectors` | `asset_id`, `library_id`, `model`, `part` (0 to 2: frames of a video), `vector_enc`, `seq` | Structure only |
| `people` | `id`, `library_id`, `name` (null: unnamed; unique in a library, whatever the case of its letters), `hidden`, `cover_face_id`, times | Yes |
| `faces` | `id`, `library_id`, `asset_id`, `person_id`, `assigned_by` (`auto`, `user`), `box` (0 to 1, on the upright picture), `frame`, `score`, `quality`, `crop_object_id`, `forgotten_at` | Yes |
| `face_vectors` | `face_id`, `library_id`, `model`, `vector_enc`, `seq` | Structure only |
| `face_not_person` | `face_id`, `person_id`, `library_id` ("not this person") | Yes |
| `people_apart` (0029) | `person_a`, `person_b`, `library_id` ("not the same person"; the smaller id first) | Yes |
| `people_merges` (0029) | `target_id`, `before` (ids, names and corrections as they were), `created_at`: for the undo. Deleted after its minute, at the next merge or by `ml-backfill` | Structure only |
| `asset_texts` (0031) | `asset_id`, `library_id`, `model`, `text_enc` (null: looked at, no text), `seq` | Structure only |
| `ml_progress` | per feature: `state` (`preparing`, `indexing`, `idle`, `needs_ok`, `failed`), items timed, seconds and processor seconds used, cost so far, what the owner has allowed, last error | Yes |

* **Vectors are biometric or can be partly turned back into a picture: never in plaintext** in the database, a log, an error, an export or an API answer. They are float16, normalised, sealed with AES-256-GCM under a key derived from the library's key for this purpose alone, bound to the row (library, asset or face, model, part). The format goes into [encryption.md](./encryption.md) with test vectors.
* Face pictures (160 px WebP) are `facecrop` objects, encrypted like every other object, registered in `stored_objects`, so purge, orphan sweep and recovery treat them properly.
* Names people type are readable by the database, like album names.
* A purged photo takes its vectors, faces and face pictures with it. A photo in the Trash counts nowhere.
* After a restore the vectors are missing: they are made again, and `faces` keeps the names and corrections.

## 5. Work

| Stage | What | When |
|---|---|---|
| `embed` | The 400 px thumbnail (or three frames of a video) to vectors. The model looks at 224 x 224 pixels, so the preview would add nothing | `PRIORITY_ML` after a new upload's thumbnail; `PRIORITY_BACKFILL` for what is there already |
| `faces` | Find, measure quality, align, make the vector and the face picture. It looks at the 2048 px preview, or at three frames of a video; somebody who is in several frames is stored once | the same |
| `text` | Looks for text in the 2048 px preview of a photo, and reads it where there is any. Not of videos | the same |
| `people-group` | Gives the faces that have nobody to the people there are, then makes new people of those left (pool only) | 45 seconds after the last `faces` job of the library, 15 minutes after the first at the latest |
| `ml-backfill` | Queues what is missing, a bounded number at a time | periodic, and when a switch goes on |

* Six items are under way at the same time, and one of them computes: the others read what comes next and write what came last, which is most of an item when the database is 235 ms away. None starts while an upload, thumbnail, preview, video or backup job waits, and those under way stop computing while such a job runs (a video being converted does not stop them). A new upload waits for the computing of one item at most.
* Work already done is not repeated: a job looks for its rows first. A new model version replaces the old rows.
* The worker that sleeps when idle still sleeps: periodic checks that find nothing are not "work".
* Few statements per job: the database can be 235 ms away.

**Grouping rules**

* Only `people-group` gives a face to somebody, so everything is compared in one place, with few statements, and no job keeps vectors in memory for the next. A new photo of a known person is recognised about a minute later.
* A photo that is looked at again keeps its faces: one in the same place (half of the two boxes in common) has the same id, person and corrections. A face the user has said something about (who it is, who it is not, or that its person was removed) stays even if it is not found again, and so does what was said. If the user says it while the photo is being looked at, the job begins again.
* While people who are there have no vectors of the current model (after a restore, or with a new model), nothing is grouped: everybody would be made a second time.
* A new face goes to a person when it is similar enough to that person's good faces and clearly closer to them than to the next person, and no `face_not_person` row forbids it. Else it joins the pool.
* A new person needs 3 good faces in different pictures. A group without a name is shown from 3 photos on.
* **Removing a person:** its faces have no person and `assigned_by = user`. The grouping leaves them alone for good, so the group does not come back. Each of them can still be given to somebody by hand, in the viewer. Photos added later are grouped as usual.
* "Not this person" puts the face back into the pool, where it may become somebody else's.
* What a user decided (`assigned_by = user`, a merge, a "not this person") is never changed by the system.
* Libraries are never compared with each other.
* No age, gender, ethnicity, emotion or any other attribute is derived, ever.

**Thresholds** (in the manifest). They were chosen in CI from 263 public-domain NASA portraits, with 219 pairs of pictures of one person and 33,972 pairs of different people. OpenCV's own YuNet and SFace code runs beside ours there and gives the same faces and nearly the same vectors (middle similarity 0.983).

| Similarity | Pairs of one person missed | Pairs of two people accepted |
|---|---|---|
| 0.363 (OpenCV's example) | 13.2 % | 102 |
| 0.40 | 16.4 % | 24 |
| 0.45 | 19.6 % | 3 |
| 0.50 | 24.2 % | 0 |
| 0.55 | 28.8 % | 0 |

* A face goes to a person from 0.55 (0.65 for a poor one), if the next person is at least 0.05 further away. A new group needs a mean similarity of 0.50. Two different people never came above 0.485. So a person is rather split than mixed with another.
* In that check 15 of the 16 people with three pictures or more got a group, no group had two people in it, and no face was given to the wrong person. What is missed is mostly faces that look aside.
* "Is this ...?" is asked from 0.42, "The same person?" from 0.50.
* **Not measured:** children, brothers and sisters, and old pictures. The portraits are of adults, mostly in good light. Expect more mistakes in a family's photos.

## 6. The notice

Shown once to each signed-in user, for as long as they have not answered, and after a material change of the text (`noticeVersion`). It does not block the app. Text of the first version:

> **Search by what is in your photos, and people**
> Your server now looks at your photos to find them by description ("dog on a beach") and to group them by the people in them. This runs on your own server; no photo is sent to anybody.
> People stores a numeric description of each face. That is biometric data, and in some places you need the consent of the people in your photos. The feature is experimental and makes mistakes.
> You can turn people off for your photos, and delete what it stored, at any time in Account. {owner: You can do the same with search, for the whole server. | others: The owner of this server can do the same with search.}
> [ Turn people off ]  [ OK, keep both ]

For a user who is not the owner the button turns people off for their own library. It offers the deletion.

## 7. API

JSON in camelCase as everywhere. Every route needs a session and ready keys. "Not yours" is 404.

### 7.1 State and switches

`GET /api/ml` →

```json
{
  "search": { "available": true, "on": true, "state": "indexing", "done": 180, "total": 262, "failed": 0,
              "costSoFarUsd": 0.01, "costEstimateUsd": 0.02, "secondsLeft": 240 },
  "people": { "available": true, "on": true, "onForMe": true, "state": "idle", "done": 262, "total": 262, "failed": 0,
              "costSoFarUsd": 0.01, "costEstimateUsd": null, "secondsLeft": null },
  "text":   { "available": true, "on": false, "state": "off", "done": 0, "total": 262, "failed": 0,
              "costSoFarUsd": 0, "costEstimateUsd": null, "secondsLeft": null },
  "notice": { "version": 1, "answered": false }
}
```

`state`: `off`, `waiting` (nothing done yet, or the worker sleeps), `preparing` (fetching the models), `indexing`, `idle`, `paused`, `needs_ok`, `failed`. `done` and `total` count the caller's own library, with the photos that still wait for their preview in `total` (not those whose preview has failed for good), so the state right after an upload is `waiting` and not `idle`; cost and the server's `on` are given to the owner only (`null` for others). `costEstimateUsd` is what the rest will cost, for all libraries of the server, or `null` when nothing is left or the price is not known; `costSoFarUsd` is what it has cost since the start. `secondsLeft` is the worker's time until the last photo of the caller is done by this feature, with everybody's photos and with the other feature's turns. `failed` photos are not in `done`, and nothing waits for them. `available` is false when the operator switched the feature off, and in a version of the server that cannot do it yet; the other fields are then empty, and the switches and deletions answer 404.

| Route | Body | Who |
|---|---|---|
| `PUT /api/ml/server` | `{ "search"?: bool, "people"?: bool, "text"?: bool, "paused"?: bool, "continue"?: "search" \| "people" \| "text" }` | owner |
| `PUT /api/ml/me` | `{ "people": bool }` | everybody, own library |
| `POST /api/ml/notice` | `{ "version": 1 }` | everybody |
| `POST /api/ml/search/delete` | | owner: all search data of the server |
| `POST /api/ml/text/delete` | | owner: the text of all photos of the server |
| `POST /api/ml/people/delete` | `{ "scope": "me" \| "server" }` | own library; `server`: owner |

The deletions answer `{ "faces": n, "people": n, "pictures": n, "vectors": n }` (for search, `vectors` is the number of photos and videos that had any: a video has up to three; for text, the number of photos with text), and turn the feature off first at that level, so nothing is made again. The dialog says what it cannot reach: the daily and weekly backups hold names and boxes (never vectors) until they are replaced, a bucket with versioning keeps deleted face pictures until its own rules remove them, and backups made outside OpenPhotos are the operator's. This version does not delete existing backups.

### 7.2 Search

`POST /api/search`

```json
{ "text": "dog on a beach", "filter": { "years": [2026] }, "limit": 200 }
{ "similarTo": "<asset id>", "filter": {}, "limit": 100 }
```

→ `{ "items": [ { "asset": <the row of /api/assets/query>, "match": "name" | "text" | "strong" | "weak" } ], "indexed": 180, "total": 262, "ready": true }`

* Exact matches of the name or album come first, then the `strong` ones by similarity, then photos with the text in them (section 10), then the `weak` ones. A photo that is found in two ways is in the list once, as `name` or else as `text`. Below a floor nothing is returned; `weak` lies between two thresholds kept in the manifest. When nothing is `strong`, the first 12 weak ones are returned.
* How a text is compared (`ml/search.py`, `less`): its vector is the mean of three phrases ("a photo of {}", "{}", "this is a photo of {}"), without a "photo of" that the text itself begins with. From each score 1.5 times the mean score of the whole library is taken off (the mean counts from -0.02 to 0.03; with an album in the filter, the mean and the number are those of the photos in it, so that a partner learns nothing about the others): letters without a meaning are a little like every picture, words are not. The thresholds, 0.035 and 0.06, are for 150 photos and change by 0.006 times ln(n / 150), but do not fall below those for 55 photos, because the best of many chance matches is better than the best of a few.
* Measured with random parts of 1 375 (the first three lines) and 3 962 public-domain pictures of NASA, 60 words that some of them show (by their captions) and 40 texts without a meaning:

  | Photos | Texts without a meaning that find something | Words with a right photo among the first 12 |
  |---|---|---|
  | 30 | 7 % | 68 % |
  | 150 | 12 % | 85 % |
  | 500 | 10 % | 89 % |
  | 1 500 | 10 % | 93 % |
  | 3 962 | 10 % | 93 % |

  A word for something that is in no photo mostly finds a few weak ones: that cannot be told from a photo that shows it badly. The captions are not exact, so the last column compares rules; it does not say how good the search is. The 8 bit models stay: with full precision the order is hardly better (mean average precision 0.45 instead of 0.44), for a text part of 221 or 441 MB instead of 111. It is better for a few words of other languages ("hund", "xmas").
* It covers what the caller's Photos page and shared albums show, by the same access rules and filters as the listing. A photo that is not shared never appears, not even as a count.
* `ready: false` while the model is not there yet (then only names are matched) or not all vectors are in memory yet; the client says so, still shows what there is, and may ask again after some seconds. Of a library too large for the api's memory (more than about 170 000 photos) the newest are compared, and `ready` is still true.
* `indexed` and `total` count what the search covers: the caller's library, or the albums in the filter.
* `filter` is the whole shared filter of the listing, with `favorite` and the short form `albumId`. `personIds` and `peopleMatch` mean what they mean there: nothing is found by them when people is switched off, and 422 `people_not_here` with somebody else's album.
* Photos of a shared album are found with `albumIds` or `albumId` in the filter, as in the listing. Other people's rows say `mine: false` and `ownerName` there. Without it, only the caller's own library is searched. `similarTo` may be any photo the caller can see.
* 404 with the code `search_off`: the feature is off, by the operator or the owner, and so is text in photos. With only text in photos on, names and text are matched, `similarTo` is a 404 as well, and `indexed` is `total`. 404 `not_found`: the album or the `similarTo` photo is not there for the caller. 422: not exactly one of `text` (1 to 200 characters) and `similarTo`, or a `limit` over 500. 429 `rate_limited` with `Retry-After`: more than 60 in a minute.
* The text is in the body only, and is neither logged nor stored.
* The client asks on Enter or after a pause of 0.9 seconds and keeps complete answers for 5 minutes. It tries again after a 429, three times at most. A 404 `search_off` hides the search by description and by text only; a 404 `not_found` is about that photo or album, and says nothing about the feature.

### 7.3 People

All of it covers the caller's own library only. A person: `{ "id", "name": string | null, "count", "coverFaceId", "hidden" }`. Ids are UUIDs. `count` is photos and videos, without the Trash. `coverFaceId` is the face the user chose, else the best one, or `null` when no picture is left. With people switched off at any level every route here answers 404; paused is not off.

| Route | What |
|---|---|
| `GET /api/people?hidden=false` | `{ items: [person] }`. Named first, then by count. Unnamed groups from 3 photos on. `hidden=true`: the hidden ones, all of them, and only those |
| `GET /api/people/{id}` | The person with `firstTakenAt` and `lastTakenAt` (like the `sortKey` of a photo, or `null`) |
| `PATCH /api/people/{id}` | `{ name?, hidden?, coverFaceId? }`. → the person. `null` takes a name away, or leaves the picture to the server. A name that exists already, whatever the case of its letters, answers 409 with `detail: { code: "name_taken", message, personId }`, and the client offers to merge |
| `POST /api/people/merge` | `{ targetId, sourceIds }` → `{ undoId }`, valid for a minute. A target without a name takes that of the first source with one. What was said about the sources, and smart albums that name them, now mean the target |
| `POST /api/people/merge/undo` | `{ undoId }`. The people are back with their ids; what was said since the merge stays, also where the merge had said the same. 404 after a minute |
| `DELETE /api/people/{id}` | Forgets the group; its faces have nobody and do not form a group again (section 5). Photos stay |
| `GET /api/people/{id}/faces?cursor=` | `{ items: [{ id, assetId, quality, assignedBy }], nextCursor }`, the newest photos first |
| `GET /api/people/suggestions` | `{ items: [{ kind: "face", face: { id, assetId }, person } \| { kind: "same", a, b }] }`, at most 50; `person`, `a` and `b` are whole persons. Computed at each request. A face is only asked about for somebody who has a name, and two people who both have one are not asked about |
| `POST /api/people/suggestions` | `{ kind, faceId?, personId?, a?, b?, answer: "yes" \| "no" }`. "Yes" to `same` merges `b` into `a` and answers `{ undoId }`. "No" is remembered |
| `POST /api/faces/move` | `{ faceIds, personId }`, or `{ faceIds, newPerson: name \| null }`, or `{ faceIds, personId: null }` for "not this person" → `{ personId }`. At most 500 faces; all or none |
| `DELETE /api/faces/{id}` | "Not a face": removes vector and picture, and it is not found again |
| `GET /api/faces/{id}/picture` | The face picture, private cache headers like thumbnails |
| `GET /api/assets/{id}/faces` | `{ items: [{ id, box: [x, y, w, h], person: { id, name } \| null }] }`. The box is in parts (0 to 1) of the upright picture as it is shown. A face of a hidden person has `person: null`. In somebody else's shared photo: always empty |

The shared filter gains `personIds` (list) and `peopleMatch` (`any`, the default, or `all`), in listing, timeline index, facets, search and smart albums; the facets gain `people`: a list of `{ id, name, count, coverFaceId }`. They are ignored by nobody and refused (422 `people_not_here`) inside somebody else's album, where the facet is empty. Hidden people are in no facet. With people switched off, `personIds` matches nothing.

### 7.4 Similar shots

`GET /api/duplicates` (`server/README.md`, "Similar photos") groups nearly identical photos by their hashes. With smart search on, `shots` has groups of photos of one scene (`ml/shots.py`): a photo joins a series when its vector is at least 0.88 like the mean of the series, and the last photo of the series was taken at most 120 seconds before.

How often two photos of a group of similar shots are really the same scene, measured on a CI runner in December 2026 with public pictures and their real capture times:

| Pictures | What counts as the same scene | Two photos of a group are | Any two photos within 120 s are | Groups with one scene only | Of all such pairs within 120 s, found |
|---|---|---|---|---|---|
| INRIA Holidays, 1 451 holiday photos | the scene its authors gave each photo | 97 % | 63 % | 98 % | 73 % |
| NASA Headquarters 2018 and 2019, 4 904 photos of events | word for word the same caption | 64 % | 40 % | 50 % | 32 % |

* The first line is the nearer one to private photos, but its authors kept only photos that fit a scene, so a real library will do worse. The second is hard: speakers follow each other at one desk, and the photographers often write a new caption for the same scene, so 64 % is too low by an unknown amount. When matching image details (SIFT) also count as the same scene, it is 83 % for all groups together. In 40 parts of 120 photos the share went from 0 to 95 %, with 59 % in the middle.
* What goes wrong: another speaker at the same desk, or the next motif of a similar place. What is missed: photos after a pause of more than two minutes, and views of the scene that are less alike than 0.88.
* The two numbers were chosen with these same pictures, so they are a little flattering. On the holiday photos, 120 seconds with 0.88 is right more often and finds more than 300 seconds with 0.90 (95 %, 63 % found, nearly identical groups included). With 600 seconds and 0.88 only 87 % are right.
* The hashes alone found 3 % of the holiday pairs of one scene within 120 seconds: they are for copies.
* The CI job "ML models" repeats a small part, four runs of 60 NASA photos (`tests/ml/nasa_shots.txt`), to notice a change. There 6 of 13 or 6 of 18 pairs have the same caption, depending on the processor, and 23 % of any two photos that close. That is too few to judge by.
* The 8 bit model rounds differently on processors with and without the VNNI instructions. With these 240 photos the likeness of two photos changed by up to 0.028 and by nothing on average, so a photo near the limit can join a series on one machine and not on another. Six runners gave two results, one for each kind. The table is from a processor without VNNI; it was not measured again on one with it.

* Only the caller's own library is compared. Nothing is stored but which photos were kept together, as before.
* The page keeps both kinds apart. In similar shots nothing is suggested and nothing is chosen beforehand.

## 8. Client

* **Search box:** as today while typing (names and albums); Enter, or a short pause, asks `/api/search` (names and dates in the text: 8.1). Results in the usual grid, best first, with "Weaker matches" under a divider, and the filters still work. While indexing: "Still looking at your photos: 180 of 262."
* **Viewer:** "More like this", and a People row with a chip per face; "Show faces" draws the boxes.
* **People** in the navigation: `/people` (People, Suggestions, Hidden), `/people/:id`. With "Experimental" beside the title.
* **Filters:** a People facet with "Any of" and "All together".
* **Account:** the two switches with progress, and the delete buttons. The owner also sees cost, pause and "Continue".
* All of it hidden when `available` is false, light and dark theme, phone sizes, keyboard and screen reader as in [ui-primitives](./ui-primitives.md).

### 8.1 People, places and dates in the text

"Anna at the beach last summer" becomes the filters Anna and Jun 1 to Aug 31, and "at the beach" for the model, which knows neither names nor dates. This happens in the browser (`src/search`); the server has no part in it.

- **On Enter, never by itself.** While somebody types, a panel under the search box shows which filters Enter will set. They are the ordinary filters in the ordinary address, a new step in the history, and what is left of the text stays in the box. Nothing left: nothing is asked of the model.
- **Each filter can be words again** ("as text" on its chip). Those words then stay text until the box is emptied. What was typed is kept in memory only; after a reload the filters are there without "as text".
- **When in doubt it stays text.** A name counts as a whole word, without case and accents. Names that are also words or places (Rose, June, Paris) count only where the text around them says so. A first name that several people have, "in June" without a year and a place with other words around it are offered as a choice in the panel. "May" and "Christmas" are text.
- **Dates** follow the calendar of the browser. "Last summer" is the last one that is over. Summer is June to August, and December to February where the browser's time zone is in the south. The filter shows its dates, so a wrong guess is seen.
- What the text names (date, place, album, type) replaces that filter; people and tags are added to those chosen, all together. "Favorites" goes to that page.
- **The names** come from one `POST /api/facets` without a filter, sent when the search box is first used and never before the first pictures. Enter waits for it 1.5 seconds at most.
- The parser is a pure function (`parse.ts`) with a table of examples (`parse.test.ts`). Its words are in `src/i18n/locales/words.en.json`. Another kind of name is one more `NameKind`.
- **Tags** are mostly words that also describe a picture ("beach"). So one word is a filter only after "tagged" or "tag", and is offered as a choice otherwise: as text it finds the tag by its name and the pictures that look like it. A tag of several words counts when it stands by itself. A person, place or album of the same name goes first.

## 9. How it is tested

* Tests in the normal run use tiny made-up ONNX models and made-up vectors: **no download**, on or off.
* One CI job, on changes under `ml/` and by hand, fetches the pinned files and checks the real models on a few public-domain pictures that are fetched there and never committed.
* Off means off: with a switch off from the start there are no rows, no objects, no jobs and no download. Turned off later with "keep the data", work stops and the data stays, unused and shown nowhere.
* Two libraries with the same faces never share a person, and a partner never gets a name, a face or an unshared photo from any route.
* After "delete" there are no rows and no objects left.

## 10. Text in photos

"Invoice 4711", a word on a sign or in a screenshot finds the photo (OP-070). The model that finds text looks at every photo; the one that reads runs, and is loaded, only where text was found.

**Privacy.** What is read can hold bank details and the numbers of papers.

* It is sealed like a vector, bound to its photo ([encryption.md, 2.6](./encryption.md#26-vectors-of-pictures-and-faces-and-text-in-photos)). There is no plaintext column and no index of words. The api opens the texts of a library in its memory (64 MB for all libraries, dropped after 15 minutes without a search) and compares there. Logs hold the number of lines, never a word.
* It is found by the owner of the library only. In a shared album everybody finds the words in their own photos; the photos of others are neither found nor counted, and `GET /api/assets/{id}/text` says `null` for them.
* It is in no backup, and in an export only with `includeText`, which is off (JSON file only).

**Finding.** The text is cut into words without case and accents. A word of the query matches a whole word or the beginning of one; a single letter only a whole word; Chinese and Japanese, which have no spaces, anywhere. All words of the query must be in the same photo, in any order. The newest photos come first. `match` is `text`, shown as "Text in photo" between the best and the weaker matches.

| Route | What |
|---|---|
| `GET /api/assets/{id}/text` | `{ "text": string \| null }`, a line each. `null`: there is none, nobody has looked yet, the switch is off, or it is a photo of somebody else. 404: not there for the caller, or `available` is false |

**What was measured**, in CI, with two processors, on 50 made-up screenshots and documents (13 091 words, 13 of them photographed at an angle; `server/tests/ml/textkit.py`), on 17 public-domain photos with signs (91 words) and on photos without text. The first line is from every second page, the time from the 11 largest photos and with the sandboxed decoder.

| Side of the picture that is looked at | 960 | 1280 | 1600 | 2048 |
|---|---|---|---|---|
| Words read right, screenshots and documents | 98.1 % | 99.9 % | 100 % | 100 % |
| Words read right, signs | | 94.5 % | 94.5 % | 93.4 % |
| Seconds for a photo without text | | 0.42 | 0.54 | 0.67 |

* So the 2048 px preview is enough and is looked at as it is. The original (large, and another request to the bucket) read nothing more.
* Reading takes about 0.06 s for a line: 3 s for a page of 48 lines, 13 s for the densest one.
* The worker with the models of all three features takes at most about 1.7 GB, measured with the worst there is (2048 px, a page of 280 lines, three frames with 20 faces each), and no more after twelve photos than after six. With 16 ordinary pages looked at in 1600 px it was 1.2 GB. The decoder is a process of its own and comes on top. The CI job "ML models" fails above 2 GB.
* The larger model for finding brings two more words of 100 on signs and takes 0.19 s longer for each photo; the smaller one for reading takes a quarter of the time and misses 1 word in 100 of a page.
* Most photos without text give a few places that look like it. What is read there is dropped if the model is not sure (`sure`).

**What it cannot do:** Cyrillic, Arabic, Korean and other scripts the model does not know; pages that lie upside down; most handwriting; screenshots that are many times longer than wide, for their preview is too narrow to read; and a server with `previews` set to `lazy`, where only a small picture is there, reads only large letters.

## 11. Suggested tags

With smart search on, the app suggests tags for the user's own photos: at most five in the info panel of a photo, and by word on the Tags page. The routes are in `server/README.md`, "Suggested tags". Nothing gets a tag without the user's yes.

**How.** A photo shows a word when its stored vector is at least as much like the word's vector as the word's own limit says. The word's vector is what the text model says to the phrase, less the mean of all the words; that takes off what any word has in common with any picture. No picture is looked at again, no job runs, and the word vectors come with the code. The likeliest words for a photo are those that are furthest over their limits.

**The words** are 134 things, scenes and activities (`ml/tag_words.json`). None is about people: no gender, age, origin, religion, health, body, relationship or occupation. Nor are weddings, birthdays, churches, hospitals, weapons and alcohol, and animals whose names are used as insults.

**How they were chosen**, on CI runners in December 2026, with public pictures and the pinned model. 221 words were there to choose from; which pictures count for a word, and the phrases, were corrected in two rounds on the first pictures only.

| Pictures | Used for |
|---|---|
| Open Images V7, validation and test, 71 619; COCO 2017, 6 000 | The phrase and the limit of each word: the lowest from which on at least 88 % of 25 or more suggestions are right, and 90 % on COCO |
| Open Images V7, test, 30 000 others | Dropping words of the first pictures that are right less than 85 % of the time here |
| Open Images V7, test, 30 000 others; COCO 2017, 6 000 others | The numbers below, and dropping ten more words by the same rule |

In Open Images people were asked about some words for each picture only. A suggestion is **right** when somebody confirmed the word or a narrower one, **wrong** when somebody denied it, and otherwise nobody was asked. For choosing, "nobody was asked" counted as wrong; for dropping, as half right.

| On pictures that had no part in choosing phrases and limits | Right | Wrong | Not asked | Right of those asked | Right if all not asked are wrong |
|---|---|---|---|---|---|
| Open Images, all suggestions | 16 591 | 578 | 1 136 | 96.6 % | 90.6 % |
| The same without the six commonest words (flowers, food, car, dog, bird, vintage car) | 7 775 | 269 | 684 | 96.7 % | 89.1 % |
| Mean of the 134 words | | | | 97.1 % | 89.3 % |
| COCO, the 30 words that it has, everything labelled | 2 248 | 103 | | 95.6 % | |

* **Half of the pictures get a suggestion**, 1.2 on average then. Of what people had confirmed, a third is found. That is on purpose: rather few and right.
* **Ten words were dropped by the last pictures**, so the numbers of the list are a little flattering for that. Before, with 143 words, they were 96.4 % and 90.2 %.
* **17 words were suggested fewer than 20 times** there (wind turbines 6 times, office 5), so their own numbers say little. The lowest shares, if all not asked are wrong, are about 79 %: waterfall, supermarket, starry sky.
* **Left out, for they were not right often enough or too rare to tell:** among others beach, city, rainbow, autumn, forest, palm trees, castle, lighthouse, stairs, playground, train station, tent, hiking, kitchen, bathroom, book, map, sign, painting, toys, umbrella. For "beach", four phrases were tried, and of the 25 likeliest pictures about 18 were one; people often denied the word for pictures with sea and sand.
* **Animals for people:** of 7 934 pictures with people in which nobody had noted an animal, 17 were given one (bird 7, cat 3, horse 3). Some of them may show one.
* These are pictures from Flickr. Private libraries have more people, rooms and blurred pictures, and will do worse by an unknown amount. No private photo was used.
* The 8 bit model rounds differently on processors with and without VNNI. Both kinds made the vectors of these pictures, and the shares were the same (90.6 % and 90.7 % if all not asked are wrong).
* The labels of Open Images are by Google LLC, CC BY 4.0. Pictures and vectors stayed on the runners and in the artifacts of the measuring run, which were deleted.

**What is kept.** Nothing that was computed. What the user says is: "no" for a photo and a word, a word that is switched off, and which tag a word has become. "Delete" for the search removes no answer and no tag.

**Changing the words or the model** needs new limits: measure on pictures that were not used for choosing, as above. A unit test ties the file to the pinned model; the CI job "ML models" makes the word vectors again and compares them, and looks at what is suggested for a few NASA pictures.
