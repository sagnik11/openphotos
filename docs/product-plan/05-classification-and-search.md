# 05. Classification and smart search

Back to [index](./README.md). Previous: [04 Browse, sort, filter](./04-browse-sort-filter.md). Next: [06 Faces and people](./06-faces-and-people.md).

This is the spec for the owner's request for "the best level of classifications". It covers automatic tags, natural-language search, the model choice, the taxonomy, thresholds, the correction loop, evaluation on public data, and how an owner switches the feature on. All inference runs on the self-hosted server ([11 Q6](./11-decisions.md)); no model is ever sent to a browser. Built in Phase 5 ([08](./08-roadmap.md)). Faces are a separate system, in [06](./06-faces-and-people.md).

## 1. Approach

One image-text embedding model does both jobs:

- **Search.** Each photo is encoded once into a vector. A text query is encoded into the same space. Results are the photos with the highest cosine similarity.
- **Tags.** Each label in a fixed taxonomy is encoded once as text. A photo gets a tag when its similarity to the label passes that label's threshold. This is zero-shot classification: no training, and adding a label means adding a line to a file.

Why this and not a fixed classifier (for example an ImageNet or Places365 model): one model serves both features, the label set can change without retraining, and search is not limited to the label set. The cost is that zero-shot precision per label is uneven, which is why thresholds are per label and every automatic tag is a suggestion.

"Best level" is defined by the targets in [section 7](#7-evaluation-methodology-and-targets), not by a model name.

## 2. Model choice and benchmark plan

### 2.1 Candidates

Running on the server removes the download-size limit that shaped the earlier browser plan. The limits now are CPU throughput on a small home server and memory.

| Candidate | License | Embedding | Size, both encoders, fp32 (approximate, verify) | Why consider it |
|---|---|---|---|---|
| **SigLIP base patch16-224** (default) | Apache-2.0 (verify on the checkpoint's model card) | 768-d | about 800 MB | Trained with a sigmoid loss, so each image-label score is an independent probability. That suits multi-label tagging better than softmax-trained CLIP. |
| **SigLIP 2 base** | Verify | 768-d | similar | Newer training; adopt if the license is clean and it wins the benchmark. |
| **OpenCLIP ViT-B/32** (fallback) | MIT code; weights license per checkpoint (verify) | 512-d | about 600 MB | Faster per image; the choice if CPU throughput misses the budget. |
| **A larger model** (SigLIP large or so400m) | Verify | 1024-d or more | 1.7 GB or more | GPU-only option for operators who have one. Not the default: a library indexed with it cannot be searched on a CPU-only server at the latency budget for text encoding (measure). |
| **Multilingual SigLIP variant** | Verify | 768-d | larger text encoder | Only if non-English search becomes a requirement. |

Default if the benchmark cannot be run in time: SigLIP base, fp32 on GPU, fp16 or int8 on CPU according to the quantization result below.

### 2.2 Benchmark

Run before any Phase 5 feature work, as its own issue (OP-049). Output is a table committed to the repo and a decision recorded in an ADR.

| Measure | How | Gate |
|---|---|---|
| Tag precision and recall | Zero-shot over the starter taxonomy on the public tag set (section 7.1) | Precision ≥ 0.80 at the chosen thresholds, with recall ≥ 0.50 |
| Retrieval | Text-to-image recall@10 on the public retrieval set | At or above the target in 7.2 |
| Quantization loss | Same measures for fp32, fp16 and int8 exports | Use the smallest that loses ≤ 2 points on each |
| Throughput | Images per second on the reference server (4 cores, no GPU), on an arm64 board, and on a mid-range NVIDIA GPU | ≥ 4 photos/s on the reference CPU |
| Text encode latency | Milliseconds per query on the reference CPU | ≤ 150 ms |
| Peak memory | Worker resident memory during a batch | ≤ 3 GB, so the worker fits an 8 GB host next to Postgres |
| Determinism | Cosine between CPU and CUDA embeddings for 20 golden images | ≥ 0.995 |

Pick the most accurate model that passes every gate on the reference CPU. If none passes the precision gate, raise thresholds (trading recall) before considering a larger model.

### 2.3 Runtime details

- Export to ONNX with dynamic batch. Run with Python onnxruntime: `CPUExecutionProvider` by default, `CUDAExecutionProvider` in the `gpu` compose profile.
- Input is the 2048 px preview, resized so the short side is 224 and center-cropped. Panoramas with aspect ratio over 2:1 are encoded as two or three crops and the vectors averaged. Videos are encoded from three frames (10%, 50%, 90% of duration) and averaged.
- Vectors are L2-normalized and stored in Postgres as pgvector `halfvec(768)` (2 bytes per dimension; about 1.5 kB per photo, 150 MB per 100k) with an HNSW index on cosine distance. Verify `halfvec` and HNSW support in the pinned pgvector version.
- Batch of 16 on GPU, 4 on CPU. The worker processes fresh uploads before backlog and yields between batches.
- Model files are fetched and verified as described in [03 section 10](./03-architecture.md#10-models-on-the-server).

## 3. Taxonomy

### 3.1 Rules

1. **Flat, with one level of grouping for display.** Users filter by "dog", not by a path. Groups exist only to organize the Tags page and the facet list.
2. **Visual and unambiguous.** A label is included only if a person could decide from the image alone. No "happy", no "important".
3. **About 300 labels at release**, starting from the list below (about 150) and extended from evaluation results and user-added tags that recur.
4. **Each label is data**: `key`, display name (i18n), group, one to four text prompts, optional negative prompts, threshold, optional parent. Stored in `server/taxonomy/labels.json`; display names live in the client's locale files.
5. **Prompts are averaged.** A label's embedding is the normalized mean of its prompt embeddings, for example "a photo of a dog", "a close-up photo of a dog", "a dog outdoors".
6. **No labels about people's attributes.** No gender, age, ethnicity, body type, emotion, religion, health or attractiveness labels. Labels describe scenes, objects and activities. "Baby" and "wedding" are scene labels and stay. This is a product rule that holds with or without legal review.
7. **Mutually exclusive sets** are declared (for example indoor/outdoor, day/night, photo/screenshot/document) and the highest score wins within the set.
8. **Parents are implied.** Accepting "golden retriever" (if such a label is added) implies "dog". The starter list keeps one level to avoid this until the evaluation set can support it.

### 3.2 Starter category list

| Group | Labels |
|---|---|
| **Type** (exclusive) | photo, screenshot, document, receipt, whiteboard, handwriting, map or diagram, meme or graphic, QR code or barcode, ID or card (never shown as a public tag; used for a privacy warning on share) |
| **People scenes** | portrait, selfie, group photo, baby, children playing, crowd |
| **Events** | wedding, birthday, party, graduation, concert, festival, religious ceremony, parade, sports event, picnic, barbecue, fireworks |
| **Animals** | dog, cat, bird, horse, cow, fish, insect, butterfly, wildlife, zoo animal, reptile |
| **Food and drink** | meal, breakfast, dessert, cake, pizza, fruit, vegetables, coffee, drinks, cooking, restaurant table |
| **Nature** | beach, sea, lake, river, waterfall, mountain, forest, desert, field, garden, flower, tree, snow, sky, clouds, sunset or sunrise, night sky, rainbow, fog |
| **Urban and places** | city street, skyline, building, house, bridge, monument, temple or church or mosque, museum, market, shop, playground, park, stadium, airport, train station, harbor, road, farm |
| **Indoor** | living room, kitchen, bedroom, bathroom, office, classroom, gym, hospital room, hotel room, staircase |
| **Travel and transport** | car, motorcycle, bicycle, bus, train, airplane, airplane window view, boat, road trip, hiking trail, camping tent, swimming pool |
| **Activities** | hiking, swimming, running, cycling, skiing, surfing, climbing, football, cricket, basketball, yoga, dancing, playing music, reading, gardening, fishing |
| **Objects** | book, laptop, phone, television, toy, bag, shoes, clothing, jewelry, furniture, plant in a pot, tools, musical instrument, artwork, sign, vehicle dashboard |
| **Seasons and light** (partly exclusive) | indoor, outdoor, daytime, night, golden hour, rain, snowfall, underwater, aerial view |
| **Photo style** | close-up, macro, landscape view, black and white, silhouette, long exposure, blurry (used for cleanup suggestions, not as a browsing tag) |

Screenshot and document detection also use non-model signals, which are cheaper and more precise: no EXIF camera fields, pixel dimensions matching a known screen size, PNG format, and file names beginning "Screenshot" or "Screen Shot". The rule is: signals alone decide when at least two agree; otherwise the model score decides. The signal-based part runs at upload and works with smart search off.

## 4. Thresholds and suggestion UX

### 4.1 Scoring

- SigLIP: `p = sigmoid(scale × cos + bias)` using the model's learned scale and bias. Each label has its own probability.
- CLIP fallback: softmax is wrong for multi-label, so use the raw cosine and per-label thresholds calibrated on the evaluation set.
- Each label has two thresholds, set from the evaluation set: `tSuggest` (precision ≥ 0.80) and `tConfident` (precision ≥ 0.95). Labels that cannot reach 0.80 precision at any useful recall are removed from the taxonomy.
- At most 8 tags per photo, highest score first, after resolving exclusive sets.
- Scoring is a matrix product of the photo's vector against the label matrix in the worker. Changing a threshold or adding a label re-scores from stored vectors without re-reading any image from the bucket.

### 4.2 What the user sees

| Score | State | In the viewer's info panel | In filters and search |
|---|---|---|---|
| ≥ `tConfident` | `suggested` (high) | Outlined chip with a small "auto" mark | Included by default |
| `tSuggest` to `tConfident` | `suggested` (low) | Outlined, dimmed chip under "Maybe" | Included only when "Include suggested: all" is chosen |
| User accepted or typed | `accepted` | Solid chip | Always included |
| User rejected | `rejected` | Hidden | Never included; never re-suggested for that photo |

- Automatic tags are never shown as solid chips. The visual difference between "the model thinks" and "I said" is the point of principle 7 in [02](./02-product-requirements.md#3-principles).
- Hovering or focusing an automatic chip shows "Suggested by your OpenPhotos server" and two buttons: Accept (✓) and Not this (✕). One click or key each.
- The Tags page lists every tag with a count and a 4-photo preview. Opening a tag shows the grid with a "Review suggestions" mode: a keyboard flow where `Y` accepts, `N` rejects, `→` skips. Bulk: select many, "Accept tag for selected" / "Remove tag from selected".
- User tags: type into the tag field on one or many photos. Autocomplete offers existing tags first. A user tag that matches a taxonomy label is the same tag.
- Tagging never blocks. A small status line in the sidebar reads "Indexing 3,200 of 10,000"; owners can pause the queue.

## 5. Correction loop

Corrections improve results for that library. They stay on the user's server.

1. **Per photo.** Accept and reject are stored on `AssetTag.state` and survive re-indexing and model upgrades ([03 section 10](./03-architecture.md#10-models-on-the-server)).
2. **Per-label threshold tuning.** After at least 20 decisions on a label, recompute that label's `tSuggest` for this library as the lowest score at which the user's accepted/(accepted+rejected) ratio stays ≥ 0.80. Bound the move to ±0.1 of the shipped default per recompute. A label rejected 10 times in a row with no accepts is muted and listed under Settings › Tags › Muted with "Unmute". This matters more than it did before, because shipped thresholds are calibrated on public benchmark images, which differ from phone libraries (section 7).
3. **Personal tags by example (after v1.0).** For a user tag with at least 10 accepted photos, compute the mean image embedding and suggest photos near it. This gives "my dog Bruno" or "our allotment" without any training. Suggestions from examples are marked as such and follow the same accept/reject flow.
4. **Upstream feedback, opt-in and manual.** Settings › Tags › "Export tag feedback" writes a JSON file with label keys, score histograms and accept/reject counts (no images, no file names). A user can attach it to a GitHub issue to help tune defaults. There is no automatic submission.

## 6. Search

- Query parsing into facet chips is specified in [04 section 7](./04-browse-sort-filter.md#7-natural-language-query-parsing). What remains is the semantic term.
- `POST /api/search` takes the filter and the semantic text. The API encodes the text (the text encoder is loaded in the API process, or requested from the worker over a local queue; decide by measurement), then asks pgvector for the nearest image vectors with the facet filter as a SQL predicate.
- Filtered vector search needs care: an HNSW index with a selective filter can return too few rows. Use pgvector's iterative scan where available (verify version), and fall back to an exact scan when the filter matches fewer than about 20,000 photos, where exact search is fast enough.
- Cutoff: return results with similarity above a floor calibrated on the benchmark queries, at most 500, sorted by relevance. Below the floor, show "Weaker matches" collapsed. A query with nothing above the floor shows the empty state with its chips, not 500 unrelated photos.
- Exact matches rank first: photos whose accepted tags, caption or file name contain the query words come before semantic-only matches. File names and captions use Postgres full-text and trigram indexes.
- "More like this" in the viewer uses the photo's own vector as the query. It also powers near-duplicate review in Phase 8.
- Query text is sent in a POST body, is not written to the access log, and is not stored unless the user saves a smart album. Text encodings are cached in memory for the session.
- With smart search off, search matches file names, captions and user tags only.

## 7. Evaluation methodology and targets

### 7.1 Data sets

The owner will not supply a private labeled set ([11 Q11](./11-decisions.md)), so evaluation uses public data only. Every dataset's terms must be read and recorded before it is used (verify each). Datasets are downloaded by script into a local cache at evaluation time. They are never committed to the repository and never redistributed with a release.

| Purpose | Dataset | Use | Terms to verify |
|---|---|---|---|
| Tag precision and recall | Open Images V7 validation subset, about 5,000 images, with its human-verified image-level labels mapped to the taxonomy | Primary tag benchmark. Labels with no reasonable mapping are excluded and listed. | Annotations CC BY 4.0; images listed as CC BY 2.0 by their uploaders |
| Tag sanity check on objects | COCO 2017 validation (5,000 images, 80 object classes) | Secondary; covers animals, vehicles, food, furniture | Annotations CC BY 4.0; images under various Flickr licenses |
| Text-to-image retrieval | COCO captions, 5k test split | recall@1/5/10 and MRR | Same as COCO |
| Retrieval on photos closer to personal libraries | A sample of the Unsplash Lite dataset with project-written queries | Secondary, reported but not gated | Unsplash dataset terms |
| Screenshot and document typing | A fixture set made by the project: screenshots of open-source apps on several platforms, scans of project-authored documents and receipts, plus photos from the sets above as negatives | Type accuracy | Project-owned; CC0 |
| CI smoke set | About 300 CC0 or CC BY images covering each label group, with per-image source and license recorded | Runs on every PR | In the repo under `eval/fixtures/` with an attribution file |
| Confusables | 100 images that should not receive specific labels (a wolf for "dog", a pond for "sea"), drawn from the sets above | False-positive check | As per source |

What this cannot tell us: benchmark images are curated, well lit and mostly Western. Real phone libraries contain blurry shots, receipts, children, indoor scenes and screenshots in proportions no public set matches. Expect measured precision on real libraries to be several points lower than on the benchmark. The plan deals with that in three ways: thresholds are set for precision first; per-library threshold tuning (section 5) corrects drift where it matters; and the opt-in feedback export gives the project aggregate numbers from real use without any images.

### 7.2 Metrics and targets

| Metric | Definition | Target |
|---|---|---|
| Tag precision (micro) | Correct suggested tags ÷ all suggested tags at `tSuggest`, on the Open Images subset | ≥ 0.80 |
| High-confidence tag precision | Same at `tConfident` | ≥ 0.95 |
| Tag recall (micro) | Correct suggested tags ÷ all true mapped labels | ≥ 0.50 |
| Images with at least one correct tag | | ≥ 0.85 |
| Type classification (photo / screenshot / document) | Accuracy; screenshot precision, on the project fixture set | ≥ 0.97; ≥ 0.95 |
| Retrieval recall@10 | COCO 5k text-to-image | ≥ 0.75, and within 2 points of the published figure for the chosen checkpoint (verify the published figure) |
| Retrieval MRR | Mean reciprocal rank of the first relevant result | Report |
| Indexing throughput | [02 section 6.2](./02-product-requirements.md#62-performance-budgets) | ≥ 4 photos/s on the reference CPU |
| Search latency | Text in → results rendered | ≤ 400 ms at 10k, ≤ 800 ms at 100k |

The "within 2 points of published" check is there to catch export, preprocessing and quantization mistakes, which are the usual reason a re-implementation underperforms.

### 7.3 Process

- `openphotos eval tags` and `openphotos eval retrieval` run in the server container with the production preprocessing code, download the dataset if absent, and print the table. Results are written to `docs/eval/` with the model version and date.
- CI runs the smoke set on every PR touching the model, prompts or thresholds, and fails on a drop of more than 2 points against the committed baseline. The full benchmarks run on demand and before each release, because they need large downloads.
- Any change to the model, quantization, prompts or thresholds must include the before/after table in its PR.
- Bias check before release: review per-label false positives for labels touching people scenes and religious buildings, and remove or re-prompt labels that misfire in ways that could offend. Record the review.

## 8. Turning smart search on

There is no per-device model download and no per-user consent dialog. Smart search is a server feature that an owner switches on for the instance. It is off after installation.

```
┌──────────────────────────────────────────────────────────────┐
│  Smart search and automatic tags                             │
│                                                              │
│  Your server can describe photos so that people can search   │
│  for things like "dog on a beach" and filter by tags.        │
│                                                              │
│  • Runs on this server. Photos are not sent anywhere else.   │
│  • Needs a one-time download of 812 MB to the server from    │
│    huggingface.co. Or load the files from disk: see docs.    │
│  • Indexing 48,412 items will take about 3 h 20 min on this  │
│    server (4 CPU cores, no GPU). The library stays usable.   │
│  • Reads each photo's preview from your bucket once:         │
│    about 17 GB of bucket traffic.                            │
│  • Stores a numeric description of each photo in the         │
│    server's database. It is not encrypted there.             │
│  • Tags are suggestions. Anyone can accept or remove them.   │
│                                                              │
│  Model: SigLIP base (Apache-2.0)            Details ▸        │
│                                                              │
│                      [ Not now ]   [ Download and start ]    │
└──────────────────────────────────────────────────────────────┘
```

Requirements:

- Only owners see the switch. Members see whether the feature is on and a status line while indexing.
- Sizes and the source host come from the model manifest, not from hardcoded text. The time estimate comes from a 20-image warm-up on this server; the traffic estimate from stored preview sizes.
- The download is made by the worker, shows progress, resumes after interruption, and checks SHA-256 before first use. An offline import command is documented for hosts without internet access.
- Settings › Smart search has: on/off; pause and resume; throughput and queue depth; execution provider in use (CPU or CUDA); installed model and version; "Re-index"; "Delete all automatic tags and search data".
- Turning the feature off stops jobs and asks whether to delete embeddings and suggested tags. Accepted tags and user tags are always kept.
- Model upgrades are never automatic. A banner offers the owner "A better model is available. Re-indexing takes about 3 h and reads about 17 GB from your bucket."
- The switch, who flipped it and when are recorded in the audit log.
- Members are told on first sign-in which automatic features the server has on.

## 9. OCR (later)

Built as "Text in photos", off by default: [search-and-people, section 10](../design/search-and-people.md#10-text-in-photos) is what counts. It differs from the plan below: every photo is looked at (finding out whether there is text costs about half a second), the models are PP-OCRv6 and not Tesseract, and the text is encrypted, with no index in the database.

The plan was: Not in v1.0. Priority P2 ([02 CLS-8](./02-product-requirements.md#53-classification-and-smart-search)).

- Run only on assets typed Screenshot, Document, Receipt or Whiteboard, which keeps cost proportional to need.
- Tesseract (Apache-2.0) on the server through a Python binding, with language data chosen by the owner (about 10–15 MB per language, verify).
- Store recognized text in an `OcrText` table with a Postgres full-text index. Search matches OCR text as exact-match results, labelled "Text in image".
- Privacy note for the switch: recognized text can include sensitive content (IDs, bank details). It is stored in the server's database in plaintext, is excluded from exports by default, and is deleted by a single switch.
- Target when built: word-level recall ≥ 0.85 on a 50-screenshot fixture set.

## 10. Out of scope

- Image captioning and question answering with generative models.
- Training or fine-tuning on the user's photos (beyond the mean-embedding personal tags in section 5).
- Aesthetic scoring and automatic "best shot" selection.
- Any label about a person's protected characteristics (section 3.1, rule 6).
- Any inference in the browser.
