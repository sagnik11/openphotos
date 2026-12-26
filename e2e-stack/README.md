# Real-stack browser test

A real browser (Chrome, through Playwright) against the real production stack from
[`compose.yml`](../compose.yml): Caddy, the web client, auth, api, worker, Postgres and SeaweedFS as the
bucket. The mocked suite in `e2e/` stays the fast check; this one proves the deployment works.

One serial story in `tests/journey.spec.ts`:

1. first run: setup token, owner account, recovery kit (two groups typed back, 7 s after the kit is shown,
   so the worker always sees the keys set up but the kit not yet confirmed), bucket through the wizard
2. upload six files at once: EXIF JPEG, RAW+JPEG pair, PNG, a short video, a 61 MiB file; wait for processing
3. view: preview image loads, the video plays a frame
4. download: "Download original" is byte for byte the uploaded file (SHA-256), also for the RAW of the pair
5. invite: a member joins through the invite link, sees an empty library and gets 404 on the owner's assets
   (then, through the API, an album is shared to the member by email and downloaded as a ZIP whose files match)
   then connected apps: the official MCP client, in both protocol versions, finds the sign-in from the 401, the
   owner says yes in the browser, it searches, looks at pictures, fetches an original through a link (SHA-256),
   sees frames of the video and fetches clips of it through links, is refused when it wants to make an album,
   asks the owner once more and then makes one and tags a photo,
   refreshes its token, and is refused after Disconnect. The member's app sees only the shared album
6. sign out and in again; session cookie is `__Host-`, Secure, HttpOnly, SameSite
7. export, erase, import: favorites, corrected dates and places and albums are set, everything is exported, the
   photos are deleted for good, and importing the ZIP brings the same library back
8. camera formats: an MXF and an MPEG clip get a poster and a proxy; a MOV with an unknown codec and an R3D are
   stored, say that there is no preview and download byte for byte
9. forgot password: the member asks for a link, gets it by mail (from a small mail server of the test's own,
   `compose.mail.yml`), sets a new password with it; the old session and the old password no longer work, the
   link works once, and a second mail says that the password was changed. The owner sends a test mail
10. no request goes to any origin other than the stack (checked after every step)

There is no HEIC: the repository has no HEIC and encoding one needs an HEVC encoder. The media is generated
in the test (`lib/media.ts`); nothing binary is committed, and the 61 MiB file is made at run time.
Between 6 and 7 an album is shared through the UI: the owner makes an album and shares it by email in the Share dialog, the member (a contributor) opens it under Shared with me and downloads it as a ZIP (every file checked by SHA-256, the RAW too), uploads a new photo with Upload to this album, which the owner then sees in the album, and the owner removes the member's access, after which the album is gone for them and its photos answer 404.

## Run it

Linux with Docker and the compose plugin, `sudo` for the key directory, Node 22, and Chrome
(`npx playwright install chrome`). From the repository root:

```sh
npm ci
python3 e2e-stack/stack.py up            # builds the images, starts the stack, creates the bucket
npm run e2e:stack                        # or: npx playwright test -c e2e-stack
python3 e2e-stack/stack.py down          # removes containers and volumes
```

`stack.py` reuses the helpers of `scripts/deploy_smoke.py` and writes `.stack/stack.json` (setup token and
bucket credentials, git-ignored). The test needs a fresh stack: run `down` and `up` again between runs.
CI: `.github/workflows/e2e-stack.yml` (pull requests touching the app, nightly).

## A very large video

`large/large-upload.spec.ts` picks a 3 GiB video in the browser, uploads it, waits for the worker, reads it back
and compares the SHA-256. It fails when the api's processes used 512 MiB or more at any time. It needs about
10 GB of free disk and a fresh stack:

```sh
python3 e2e-stack/stack.py up
LARGE_UPLOAD_GB=3 npx playwright test -c e2e-stack/large
```

CI: `.github/workflows/large-upload.yml`, once a week, by hand (the size can be chosen), and on pull requests that
change the test itself.

## Smart search and people

`search/search-and-people.spec.ts` is a story of its own on a fresh stack: both features on, as somebody has them who
has set nothing, the real models, which the worker fetches from their pinned addresses, and real pictures. The owner
uploads, reads the notice, watches the progress, searches by description, uses "More like this", names, merges and
corrects people and looks at the boxes in the viewer; a partner with their own library gets one shared album and must
find nothing else, nor learn a name or a face. A photo is deleted for good, the api and the worker are restarted, and
in the end everything both features stored is deleted. The other stack tests have both features off, so that they need
nothing from outside.

```sh
python3 e2e-stack/search/fetch_pictures.py
python3 e2e-stack/stack.py up --search-and-people
E2E_PEOPLE=on npx playwright test -c e2e-stack/search
```

`E2E_PEOPLE` says whether this server can group faces; the test fails when it can and the variable does not say so.
Lines that begin with `MEASURED` in the log, and the summary page of the CI job, say how long the model took for a photo,
the most memory the worker and the api used, and how long the first search after a start of the api took. The memory is
that of all processes of the container without the file cache, sampled four times a second (`stack.py watch`).
CI: `.github/workflows/e2e-search.yml` (pull requests touching the two features, nightly).

Known limit of the search model: "dog" finds one of the two dogs first, as a strong match, but a cat may come before the
other dog among the weaker matches. In the CI job "ML models" the dogs score 0.066 and 0.041 and the cat 0.052, where 0.06
is strong. Other phrases and the model in full precision did not change it. So the test asks for a dog in the first place,
both dogs in the answer, and no cat among the strong matches.

The pictures are fetched when the test runs and checked by SHA-256 (`search/pictures.json`); none is in this repository.
`IMG_0150` to `IMG_0152` are drawn from them in the test: a part of the cat, two people at known places, and a portrait
stored lying down. The file names say nothing, so that a match is one by what the picture shows. NASA's pictures are
generally not subject to copyright in the United States ([guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/));
they are used here to test software and do not mean that NASA or the people in them endorse it.

| File | Shows | Source | By | Licence |
|---|---|---|---|---|
| `IMG_0101.png` | a cat | [chelsea.png](https://github.com/scikit-image/scikit-image/blob/e8a42ba85aaf5fd9322ef9ca51bc21063b22fcae/skimage/data/_fetchers.py) | Stefan van der Walt | CC0 |
| `IMG_0102.png` | a cup of coffee on a table | [coffee.png](https://github.com/scikit-image/scikit-image/blob/e8a42ba85aaf5fd9322ef9ca51bc21063b22fcae/skimage/data/_fetchers.py) | Rachel Michetti | CC0 |
| `IMG_0103.jpg` | a rocket launch | [rocket.jpg](https://github.com/scikit-image/scikit-image/blob/e8a42ba85aaf5fd9322ef9ca51bc21063b22fcae/skimage/data/_fetchers.py) | SpaceX | public domain (released by SpaceX) |
| `IMG_0104.jpg` | a working dog at training | [KSC-20190710-PH_KLS02_0025~large.jpg](https://images.nasa.gov/details/KSC-20190710-PH_KLS02_0025) | NASA/Kim Shiflett | public domain (NASA media guidelines) |
| `IMG_0105.jpg` | a working dog | [KSC-20190710-PH_KLS02_0017~large.jpg](https://images.nasa.gov/details/KSC-20190710-PH_KLS02_0017) | NASA/Kim Shiflett | public domain (NASA media guidelines) |
| `IMG_0106.jpg` | a beach at sunrise | [KSC-20200715-PH-JBS01_0016~large.jpg](https://images.nasa.gov/details/KSC-20200715-PH-JBS01_0016) | NASA/Ben Smegelsky | public domain (NASA media guidelines) |
| `IMG_0107.jpg` | musicians in a street | [201301210005HQ~large.jpg](https://images.nasa.gov/details/201301210005HQ) | NASA/Paul E. Alers | public domain (NASA media guidelines) |
| `IMG_0201.jpg` | portrait | [NHQ202009150002~large.jpg](https://images.nasa.gov/details/NHQ202009150002) | NASA/Bill Ingalls | public domain (NASA media guidelines) |
| `IMG_0202.jpg` | portrait in the space station | [iss064e044145~large.jpg](https://images.nasa.gov/details/iss064e044145) | NASA | public domain (NASA media guidelines) |
| `IMG_0203.jpg` | portrait in the space station | [iss064e033239~large.jpg](https://images.nasa.gov/details/iss064e033239) | NASA | public domain (NASA media guidelines) |
| `IMG_0204.jpg` | portrait with a Christmas tree in the space station | [iss064e013906~large.jpg](https://images.nasa.gov/details/iss064e013906) | NASA | public domain (NASA media guidelines) |
| `IMG_0301.jpg` | portrait | [NHQ202009150005~large.jpg](https://images.nasa.gov/details/NHQ202009150005) | NASA/Bill Ingalls | public domain (NASA media guidelines) |
| `IMG_0302.jpg` | portrait in a spacesuit | [jsc2018e083590_alt~large.jpg](https://images.nasa.gov/details/jsc2018e083590_alt) | NASA/Josh Valcarcel | public domain (NASA media guidelines) |
| `IMG_0303.jpg` | portrait in the space station | [iss062e116102~large.jpg](https://images.nasa.gov/details/iss062e116102) | NASA | public domain (NASA media guidelines) |
| `IMG_0304.jpg` | portrait in a spacesuit | [jsc2025e078605_alt~large.jpg](https://images.nasa.gov/details/jsc2025e078605_alt) | NASA/Josh Valcarcel | public domain (NASA media guidelines) |
| `IMG_0305.jpg` | portrait with a helmet | [iss074e0365172~large.jpg](https://images.nasa.gov/details/iss074e0365172) | NASA/Jessica Meir | public domain (NASA media guidelines) |
| `IMG_0401.jpg` | portrait | [NHQ202009160004~large.jpg](https://images.nasa.gov/details/NHQ202009160004) | NASA/Bill Ingalls | public domain (NASA media guidelines) |
| `IMG_0402.jpg` | portrait | [jsc2018e095073_alt~large.jpg](https://images.nasa.gov/details/jsc2018e095073_alt) | NASA/Bill Stafford | public domain (NASA media guidelines) |
| `IMG_0403.jpg` | two people, one in a spacesuit | [iss061e006798~large.jpg](https://images.nasa.gov/details/iss061e006798) | NASA | public domain (NASA media guidelines) |
| `IMG_0404.jpg` | two people in the space station | [iss059e021250~large.jpg](https://images.nasa.gov/details/iss059e021250) | NASA | public domain (NASA media guidelines) |
| `IMG_0501.png` | portrait in a spacesuit | [astronaut.png](https://github.com/scikit-image/scikit-image/blob/e8a42ba85aaf5fd9322ef9ca51bc21063b22fcae/skimage/data/_fetchers.py) | NASA | public domain (NASA) |
| `IMG_0502.jpg` | an alligator | [KSC-04pd0050~large.jpg](https://images.nasa.gov/details/KSC-04pd0050) | NASA | public domain (NASA media guidelines) |
| `IMG_0601.png` | the shape of a horse | [horse.png](https://github.com/scikit-image/scikit-image/blob/e8a42ba85aaf5fd9322ef9ca51bc21063b22fcae/skimage/data/_fetchers.py) | Andreas Preuss | CC0 |
