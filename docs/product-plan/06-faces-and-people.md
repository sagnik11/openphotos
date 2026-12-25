# 06. Faces and people (experimental)

Back to [index](./README.md). Previous: [05 Classification and search](./05-classification-and-search.md). Next: [07 Map and places](./07-map-and-places.md).

**Changed on 2026-12-24** ([Q22](./11-decisions.md)): on by default with a notice instead of the opt-in of section 5, and no pgvector. What is being built is in [search-and-people](../design/search-and-people.md)

This is the spec for the owner's request for "face identification": detect faces, group them into people, let the user name them, and browse by person. Per [11 Q4](./11-decisions.md) it ships as an **experimental opt-in**: off by default, behind a plain warning, deletable in one action, and with no legal review gating its release. All processing runs on the self-hosted server. Built in Phase 6 ([08](./08-roadmap.md)).

## 1. Scope and position

What it does: finds faces in a user's own photos, groups faces that look like the same person, and lets the user name, merge, split and hide those groups.

What it never does:

- It never assigns a name. Names are typed by the user.
- It never compares faces against anything outside one library. No external lookups, no shared galleries, and no matching across the libraries of different users on the same server.
- It never infers age, gender, ethnicity, emotion or any other attribute from a face.
- It never runs before it is switched on.
- It never includes face data in an export or a share unless the user opts in for that specific action.

Face embeddings are biometric data in many jurisdictions. The design treats them as the most sensitive data in the system: off by default, labelled experimental, deletable in one action, excluded from everything by default.

What changed with the owner's decisions, stated plainly:

- **No lawyer has reviewed this feature and none is required before release.** The project ships code. Whoever runs a server and switches face grouping on is the one processing biometric data, and takes on whatever obligations their jurisdiction attaches to that. [Section 7](#7-operator-responsibilities) is written for them.
- **Face vectors live in the server's Postgres database in plaintext**, because the database has to compare them. Face crops in the bucket are encrypted like every other object. Anyone with access to the server host can read face vectors and names ([03 section 5.4](./03-architecture.md#54-what-is-encrypted)).
- "Experimental" is meant literally: accuracy is measured only on public benchmarks, the UI may change, and the feature can be removed from an instance with one environment variable.

## 2. Pipeline

```mermaid
flowchart TD
  A["2048 px preview<br/>(decrypted in worker memory)"] --> B["Detect faces: YuNet<br/>bbox + 5 landmarks + score"]
  B --> C{"score ≥ 0.80 and<br/>face ≥ 40 px?"}
  C -- no --> X["Discard"]
  C -- yes --> D["Quality score:<br/>size, blur, pose"]
  D --> E["Align to 112 × 112<br/>(similarity transform on landmarks)"]
  E --> F["Embed: SFace → 128-d,<br/>L2-normalize"]
  F --> G["Store Face row (pgvector)<br/>and encrypted crop (bucket)"]
  G --> H{"Nearest person centroid<br/>cos ≥ T_assign and no CannotLink?"}
  H -- yes --> I["Assign to person (auto)"]
  H -- no --> J["Unassigned pool"]
  J --> K["Batch clustering of pool: HDBSCAN<br/>(after each upload batch, low priority)"]
  K --> L{"cluster size ≥ 3 and<br/>quality ok?"}
  L -- yes --> M["New unnamed person"]
  L -- no --> N["Stay in pool;<br/>shown under Suggestions when near a person"]
```

### 2.1 Detection

| Item | Choice |
|---|---|
| Model | YuNet (OpenCV Zoo, MIT; verify the license file next to the exact ONNX file used) |
| Runtime | Python onnxruntime in the worker, CPU or CUDA |
| Input | The 2048 px preview, letterboxed to the model's input size. Detection at this size finds faces that the earlier 1024 px plan would have missed, at no extra bucket read because the preview is fetched once for all ML stages. |
| Keep a face when | detection score ≥ 0.80 and the shorter bbox side ≥ 40 px at 1024 px scale (80 px on the preview). Smaller faces rarely embed well. |
| Output | bbox, 5 landmarks (eyes, nose tip, mouth corners), score |
| Video | Three sampled frames per video (10%, 50%, 90%); faces found are attached to the video asset. No tracking. |
| Size | Under 1 MB; ships inside the server image |

### 2.2 Quality

A scalar 0–1 stored on each `Face`, combining: bbox size (larger is better), sharpness (variance of Laplacian on the crop), and frontalness (ratio of eye distance to eye–mouth distance, and nose offset from the eye midline). Faces with quality under 0.3 are stored but excluded from clustering and from centroids; they can still be assigned to an existing person if the match is strong. Quality also picks the cover face.

### 2.3 Alignment and embedding

| Item | Choice |
|---|---|
| Alignment | Similarity transform mapping the 5 landmarks to the standard 112 × 112 template used by SFace |
| Model | SFace (OpenCV Zoo, Apache-2.0; verify) |
| Output | 128-d vector, L2-normalized, stored as pgvector `vector(128)` with an HNSW index on cosine distance |
| Size | About 37 MB fp32; ships inside the server image. No quantization is needed on a server. |
| Comparison | Cosine similarity. OpenCV's sample code uses 0.363 as the same-person threshold for SFace (verify). Our thresholds are calibrated on the evaluation sets and are expected to land higher. |
| Crop | A 160 px crop of each kept face is written to the bucket, encrypted, as a `facecrop` object. It is what the People grid and suggestion cards display. |

### 2.4 Clustering and assignment

Two operations, kept separate so that adding a photo never reshuffles people the user has already reviewed.

**Incremental assignment (every new face).** Compare with each person's centroid (mean of that person's high-quality face vectors; up to 5 sub-centroids per person to cover age and appearance changes). Assign when the best similarity ≥ `T_assign` and the margin over the second-best person ≥ 0.05, and no `CannotLink` row forbids it. Otherwise the face goes to the unassigned pool.

**Batch clustering (unassigned pool only).** Runs as a low-priority job after each upload batch settles, and on demand.

| Item | Choice |
|---|---|
| Algorithm | HDBSCAN from scikit-learn, on cosine distance, `min_cluster_size` 3 to 5 |
| Neighbors | pgvector kNN supplies candidate neighbors, so the worker never loads all vectors at once |
| Scale | The pool, not the library, is clustered, which keeps runs short after the first one. A first run on 150,000 faces (100k photos) is expected to take minutes on the reference server (measure). |
| Minimum cluster | 3 faces |

One algorithm, one runtime. The in-browser clustering variant from the earlier plan is gone.

**Constraints always win.** A face the user assigned (`assignedBy = user`) is never moved by the system. A `CannotLink(face, person)` row is never violated. A merge by the user is permanent until the user splits.

**Thresholds.** Three numbers, calibrated on the evaluation sets and stored in the model manifest next to the model version: `T_link` (cluster formation, tuned for purity ≥ 0.90), `T_assign` (auto-assign, tuned for precision ≥ 0.97), `T_suggest` (lower, feeds the "Is this …?" queue). Starting points before calibration: 0.50, 0.55, 0.42 (assumptions, to be replaced by measured values).

### 2.5 Cost

| Library | Faces (est.) | Detection + embedding, reference CPU | With a mid-range GPU |
|---|---|---|---|
| 10k photos | 15k | about 30 min | about 5 min |
| 100k photos | 150k | about 5 h | about 45 min |

These are estimates to be replaced by the Phase 6 benchmark. If smart search has already indexed the library, face indexing reads each preview from the bucket a second time; switching both on together reads it once.

## 3. Model licensing

Why the default models are YuNet and SFace, and not the InsightFace models most self-hosted photo apps use:

- The InsightFace project's code is MIT, but its pretrained models (SCRFD detectors, ArcFace recognizers such as the `buffalo` packs) are published for **non-commercial research purposes only**. Verify the current wording before any decision.
- OpenPhotos is AGPL-3.0, which grants every recipient the right to use the software for any purpose, including commercially. Shipping or auto-downloading weights that forbid commercial use would put a restriction on users that the project's own license says does not exist, and would expose anyone who runs OpenPhotos for others.
- YuNet (MIT) and SFace (Apache-2.0) are distributed through the OpenCV Model Zoo with permissive licenses. Verify the license file for each exact model file.

The trade-off is accuracy. SFace is a small model and published comparisons put it below the large ArcFace models on hard benchmarks. This plan accepts that and compensates with conservative thresholds, a quality gate, and a fast correction UI. If the Phase 6 evaluation misses its targets:

1. Look for another permissively licensed recognizer and repeat the license check (weights and training data).
2. Allow operators to supply their own ONNX recognizer through a documented "bring your own model" setting, with a notice that the license is their responsibility. The project does not host or link to non-commercial weights.
3. Do not make InsightFace weights the default without a written license from the rights holder.

The license on a weights file does not settle whether the **training data** was lawfully collected. Record what is publicly stated about each model's training data in `THIRD_PARTY_NOTICES.md`. No legal opinion on this has been sought.

## 4. People UI

### 4.1 Screens

| Screen | Contents |
|---|---|
| **People** (`/people`) | Grid of circular cover faces. Named people first, ordered by photo count; then unnamed groups ("Add name"). Tabs: People · Suggestions (n) · Hidden. Search by name. An "Experimental" label sits beside the page title. |
| **Person** (`/people/:id`) | Header: cover face, name (inline editable), photo count, date range. Actions: Merge, Change cover, Hide, Remove person, Show in graph. Body: the standard views filtered by `person=<id>` ([04](./04-browse-sort-filter.md)). A "Review faces" toggle switches the grid to face crops for fast cleanup. |
| **Suggestions** | A queue of cards: "Is this Priya?" with the candidate face beside three of Priya's faces. Buttons: Yes / No / Skip. Also "Same person?" cards proposing a merge of two groups. |
| **Viewer** | A "People" row in the info panel with a chip per detected face. Toggling "Show faces" draws boxes. Each chip: name or "Add name", change person, "Not this person", remove face. |
| **Filter bar** | People facet as specified in [04 section 5.1](./04-browse-sort-filter.md#51-facets). |
| **Graph** | Person nodes and their connections to places, events and each other ([12](./12-graph-view.md)). |

### 4.2 Actions

| Action | Interaction | Effect on data |
|---|---|---|
| **Name** | Click "Add name", type, Enter. Autocomplete offers existing people; choosing one merges. | `Person.name` set. Name is free text; no contact matching. |
| **Merge** | Select two or more people in the People grid → "Merge" (two clicks), or drag one onto another, or pick an existing name while naming. | Faces move to the target person; the other row is deleted; `CannotLink` rows carry over. Undo for 10 s. |
| **Split** | In "Review faces", select faces → "Move to…" (existing person, new person, or unassigned). | Faces move with `assignedBy = user`; a `CannotLink(face, oldPerson)` is added for each. |
| **Not this person** | On a face chip or a suggestion card. | Face unassigned; `CannotLink(face, person)` added; the face returns to the pool. |
| **Hide** | Person menu → Hide. | `Person.hidden = true`. Not shown in People, facets, suggestions, search-by-name or the graph. Photos remain in the library. Listed under Hidden with Unhide. |
| **Remove person** | Person menu → Remove. | Deletes the person row and its faces' assignments; faces go to the pool with `CannotLink` to prevent an identical regroup. Photos are untouched. |
| **Remove face** | Face chip → "Not a face" / "Forget this face". | Deletes the `Face` row, vector and crop object; the detection is tombstoned so it is not recreated on re-index. |
| **Change cover** | Pick any face of the person. | `coverFaceId`. |
| **Add a missed face** | In the viewer, draw a box → choose person. | Creates a user `Face`; an embedding is computed if alignment succeeds, else stored without a vector. |

### 4.3 Rules

- Unnamed groups are labelled "Unnamed", never with a guess.
- Groups under 3 faces are not shown on the People grid. They appear only as suggestions when near an existing person.
- Children and faces at very different ages often split into several groups. The merge flow is the answer; the UI says so in a one-line tip the first time two groups are merged.
- Keyboard: People grid follows the grid model in [04 section 9](./04-browse-sort-filter.md#9-keyboard-model). Suggestions: `Y` yes, `N` no, `→` skip. `M` merges the selection. `F2` renames.
- Accessibility: face thumbnails have `alt` of the person's name or "Unnamed person, 42 photos". Face boxes in the viewer are focusable and labelled.
- Performance: People grid renders in ≤ 300 ms for 500 people; merge is applied optimistically in the client and confirmed by the server within 500 ms; facet counts refresh afterwards.

## 5. Experimental opt-in

Face grouping is off after installation. It is switched on in two steps, by two different people when a server has members.

**Step 1: the owner enables it for the instance.** Settings › Experimental › Face grouping. Until this is done the People entry is not in the sidebar and no member can turn anything on.

**Step 2: each user turns it on for their own library.** The People entry leads to an explanation page, not to a pop-up.

```
┌──────────────────────────────────────────────────────────────────┐
│  Group photos by the people in them            EXPERIMENTAL      │
│                                                                  │
│  If you turn this on, your OpenPhotos server will:               │
│  • look for faces in your photos and videos                      │
│  • store a numeric description of each face (a "face             │
│    embedding") so that similar faces can be grouped              │
│  • let you name the groups. It never guesses names and never     │
│    compares faces with anything outside your library.            │
│                                                                  │
│  Things to know:                                                 │
│  • Face embeddings are biometric data. In some places the law    │
│    requires the consent of the people in your photos, or         │
│    forbids this without it. Nobody has checked this feature      │
│    against the law where you live. Using it is your decision     │
│    and your responsibility.                                      │
│  • Face data is stored in the database on the server run by      │
│    {operator name}. It is not encrypted there. Whoever           │
│    administers that server can read it.                          │
│  • This feature is experimental. It makes mistakes, and it       │
│    may change or be removed.                                     │
│  • Processing 8,412 items takes about 25 minutes.                │
│  • You can turn this off and delete all face data in one         │
│    step at any time in Settings › People.                        │
│                                                                  │
│  [ ] I understand and want to turn on face grouping              │
│                                                                  │
│                           [ Not now ]   [ Turn on ]              │
└──────────────────────────────────────────────────────────────────┘
```

Requirements:

1. The button is disabled until the checkbox is ticked. No pre-ticked box.
2. No detection runs before this point. A test asserts that with the setting off there are zero `Face` rows, zero `facecrop` objects and no face jobs.
3. The choice is stored in `Setting` with a timestamp, the user, and the version of the text shown. A material change to the text or to what is stored asks again.
4. The owner's instance switch shows the same warning plus the operator text from [section 7](#7-operator-responsibilities), and is recorded in the audit log.
5. People are never matched across libraries, even on one server.
6. `OPENPHOTOS_FACES=off` in the server environment removes the feature from an instance: the switches, the People pages and the face API routes are absent, and face jobs are never queued. This is the option for operators who do not want to offer it.
7. The warning text is the project's own plain-language wording. It has not been reviewed by a lawyer, and the README says so.
8. The word "Experimental" stays on the switch, the People page and the release notes until the project decides otherwise in [11](./11-decisions.md).

## 6. Data deletion and export rules

### 6.1 Deletion

| Action | Removes |
|---|---|
| **Settings › People › Delete all face data** (one confirmation) | For that library: every `Face`, `Person`, `CannotLink` row; every face vector; every `facecrop` object in the bucket; face-related `Job` rows; sub-centroids; person–* rows in `GraphEdge`. Leaves photos, tags, albums untouched. |
| **Turn off face grouping** | Stops jobs, hides People, and asks: "Keep face data for later" or "Delete all face data" (the second is the highlighted choice). |
| **Owner disables the feature for the instance** | Same question, applied to every library, after a confirmation that names how many users are affected. |
| **Move a photo to Trash** | Its faces are excluded from People immediately. Purging the photo deletes its `Face` rows and crops. |
| **Erase library** | Everything. |

What one action can and cannot reach, stated in the confirmation dialog:

- Rows are deleted from Postgres and crop objects from the bucket in the same job; the dialog reports counts when it finishes.
- **Database backups in the bucket still contain face data until they rotate out** (14 daily and 8 weekly by default). The dialog offers "Also delete existing backups and take a fresh one now".
- **If the bucket has versioning enabled, the provider keeps deleted crop objects** until the operator's lifecycle rules remove them. The storage check warns about versioning ([03 section 4.5](./03-architecture.md#45-connection-checks)).
- Backups the operator made outside OpenPhotos are the operator's to delete.
- Deletion is logged (time, account, counts; no biometric content).

Deletion is verified by an automated test that enables faces, indexes fixtures, deletes, and asserts zero rows in the three tables, no face vectors in any table or index, no `facecrop` objects in the bucket or the server cache, and no person nodes from the graph endpoints.

### 6.2 Export and share

| Channel | Default | Opt-in |
|---|---|---|
| Library export (ZIP) | Includes person **names per photo** only if "Include the names of people" is ticked (default off): only people who are named and not hidden. Never includes embeddings, landmarks, boxes or face pictures. An import does not create people from them. | Not built: "Include face regions" writes bbox + name in the XMP sidecar using the MWG regions schema (verify), so other software can read them. Embeddings are never exported in v1.0. |
| Shared album | No people names, no face regions, no embeddings, no People facet. Not configurable in v1.0. | None |
| System share of a file | The original file's own metadata only (plus location stripping per [07](./07-map-and-places.md#8-privacy)). OpenPhotos does not write face data into originals. | None |
| Bucket recovery tool | Originals only. | None |
| Tag-feedback export ([05](./05-classification-and-search.md#5-correction-loop)) | Never contains face data. | None |

## 7. Operator responsibilities

This section becomes a page in the self-hosting guide ("Operator responsibilities: face grouping") and is linked from the owner's switch. It is practical guidance from the project, not legal advice; the authors are not lawyers and no lawyer has reviewed it.

**The position.** OpenPhotos is software. The project runs no service and never receives anyone's photos or face data. The person who runs a server decides whether face grouping is available on it, and each user decides whether to use it on their library. Legal duties that attach to processing biometric data, where they exist, fall on those people and not on the project.

**Before switching it on, an operator should:**

| # | Do | Why |
|---|---|---|
| 1 | Find out whether biometric or privacy law where you and your users live covers face grouping in a private photo library. Laws that people commonly ask about include the GDPR and UK GDPR (special-category data; a household exemption exists for purely personal use), Illinois BIPA, Texas CUBI, Washington's laws, India's DPDP Act, Brazil's LGPD, Quebec's Law 25 and the EU AI Act. | The project has not analysed any of them. A family server and a server run for a club, school or business are likely to be treated differently. |
| 2 | If you run the server for anyone outside your own household, get advice before enabling this, or leave it off (`OPENPHOTOS_FACES=off`). | That is the situation where an operator is most likely to have formal duties: notices, written consent, retention schedules. |
| 3 | Tell the people who have accounts that the feature exists, that it is experimental, and that you, as administrator, can technically read the database. | The member-facing warning says this too, with your name in it. |
| 4 | Protect the host: disk encryption for the database volume, updates applied, the database port closed, few administrators. | Face vectors and names are in Postgres in plaintext. |
| 5 | Decide about bucket versioning and backup retention. | They determine how long "deleted" face data survives ([section 6.1](#61-deletion)). |
| 6 | Know how to turn it off and delete: Settings › Experimental for the instance, or the environment flag for a hard off. | So you can act the day someone asks. |
| 7 | Think about children and about people who would object. | Photos include people who never agreed to anything. |

**What the project commits to:** off by default; a plain warning; no cross-library matching; no attribute inference; one-action deletion that reports what it removed and what it cannot reach; a kill switch per instance; permissively licensed models with their provenance recorded; and an honest "experimental, unreviewed" label until that changes.

**What the project does not provide:** legal review, template privacy notices, consent records for the people in photos, or any assurance that using the feature is lawful in a given place.

Open items the owner may want to revisit are in [09](./09-risks-and-open-questions.md#22-open) (Q12 budget for counsel, Q16 jurisdictions). If a review is ever commissioned, the laws named in row 1 and the design facts in sections 1, 5 and 6 are the brief to hand over.

## 8. Evaluation

### 8.1 Data

Public datasets only ([11 Q11](./11-decisions.md)). There is no consented private set. Each dataset's terms must be read and recorded before use (verify each); several face datasets carry research-only terms or have been withdrawn, and those are not used. Datasets are downloaded by script to a local cache, never committed, never redistributed.

| Purpose | Dataset | Use | Terms to verify |
|---|---|---|---|
| Detection recall and precision | WIDER FACE validation, easy and medium subsets | Primary detection benchmark | Annotation and image terms |
| Detection across demographic groups | FairFace validation | Recall by labeled group; the only subgroup measure available | CC BY 4.0 (verify) |
| Verification accuracy of the embedder | LFW, with CALFW (cross-age) and CPLFW (cross-pose) | Sanity check against the figures published for SFace; threshold calibration | No formal license on LFW; research use customary |
| Clustering purity, fragmentation, coverage | Identity-labeled subsets built from LFW: identities with ≥ 10 images, mixed with singletons as distractors | Primary clustering benchmark | Same as LFW |
| Family-album conditions | A personal-album dataset with identity labels, if one with usable terms is found (for example the Gallagher collection; verify availability and terms) | Secondary; closest to real libraries | Per dataset |
| CI fixtures | A small set of openly licensed images with labeled faces, license recorded per image, plus synthetic vectors with known identities for clustering tests | Every PR | In repo |

What this cannot tell us, and the UI help says so: benchmark faces are mostly adult public figures photographed well. Real libraries are full of children, the same child at ages 1 and 9, relatives who look alike, sunglasses, profile views and low light. Clustering is expected to do noticeably worse there than the numbers below, with children the weakest case. There is no public data with clean terms that allows a per-group clustering comparison, so the subgroup measure is limited to detection.

### 8.2 Metrics and targets

| Metric | Definition | Target |
|---|---|---|
| Detection recall | Labeled faces ≥ 40 px that are detected (IoU ≥ 0.5), WIDER FACE easy + medium | ≥ 0.90 |
| Detection precision | Detections that are real faces | ≥ 0.97 |
| Verification accuracy | LFW standard protocol | Within 0.5 points of the figure published for the SFace file used (verify the published figure) |
| Cluster purity | Share of faces in each auto-formed group that belong to the group's majority identity, weighted by group size | ≥ 0.90 |
| Fragmentation | Mean number of groups per identity that has ≥ 10 faces | ≤ 2.5 |
| Auto-assign precision | New faces auto-assigned to the correct existing person | ≥ 0.97 |
| Coverage | Faces of identities with ≥ 3 instances that end up in some group without user action | ≥ 0.75 |
| Subgroup gap, detection | Difference in detection recall between the best and worst FairFace group | Report it. If the gap exceeds 5 points, document the limitation in the UI help. |
| Corrections needed | Merges + splits for a test user to reach a clean People page on a 5,000-photo synthetic-identity library | ≤ 30 actions |
| Deletion | Rows and objects remaining after "Delete all face data" | 0 |
| Throughput | Section 2.5 | ≥ 6 photos/s on the reference CPU |

Purity is prioritized over fragmentation. Two groups for one person costs the user one merge; two people in one group erodes trust and is harder to fix.

### 8.3 Process

- `openphotos eval faces` runs detection, embedding and clustering in the server container with the production code and prints the table.
- Thresholds are chosen from the precision/recall curve on the public sets and committed to the model manifest with the evaluation date and the note "calibrated on public benchmarks".
- CI runs the detection fixtures and the synthetic clustering test on every PR touching `server/openphotos/faces/`.
- Re-run the full evaluation on any model or threshold change and record it in `docs/eval/`.
- After release, the opt-in feedback export gains two counters per library, merges and splits performed, with no images, vectors or names, so that real-world correction load can be reported back voluntarily.
