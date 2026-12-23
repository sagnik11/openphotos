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
6. sign out and in again; session cookie is `__Host-`, Secure, HttpOnly, SameSite
7. export, erase, import: favorites, corrected dates and places and albums are set, everything is exported, the
   photos are deleted for good, and importing the ZIP brings the same library back
8. camera formats: an MXF and an MPEG clip get a poster and a proxy; a MOV with an unknown codec and an R3D are
   stored, say that there is no preview and download byte for byte
9. no request goes to any origin other than the stack (checked after every step)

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
