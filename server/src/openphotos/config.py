"""Typed settings. Every value can be set with an ``OPENPHOTOS_`` environment variable."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# server/assets/maps in a checkout (src/openphotos/config.py is two levels below server/).
DEFAULT_MAPS_DIR = Path(__file__).resolve().parents[2] / "assets" / "maps"
DEFAULT_PLACES_DIR = DEFAULT_MAPS_DIR.with_name("places")

CHUNK_BYTES = 64 * 1024  # OPHE v1 chunk size; upload parts are whole chunks


def _part_size(value: int) -> int:
    if value % CHUNK_BYTES:
        raise ValueError("must be a multiple of 65536 (64 KiB)")
    return value


def _auth_secret(value: SecretStr | None) -> SecretStr | None:
    if value is not None and len(value.get_secret_value()) < 32:
        raise ValueError("must be at least 32 characters")
    return value


def _origin(value: str) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("must be an absolute http(s) URL")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("must be an origin without a path")
    return f"{parts.scheme}://{parts.netloc}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPENPHOTOS_", env_file=".env", extra="ignore", validate_by_name=True
    )

    database_url: str = "postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos"
    # Connection pool per process (server/README.md "Database"). Hosted Postgres plans limit
    # connections: each API and worker process holds up to pool size + overflow, plus one LISTEN
    # connection. Unset pool size: 5, and in the worker at least its job slots + 2.
    db_pool_size: int | None = Field(default=None, ge=1, le=100)
    db_max_overflow: int = Field(default=5, ge=0, le=100)
    db_pool_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    # Connections older than this are replaced, before an idle timeout on the way can cut them.
    db_pool_recycle_seconds: int = Field(default=1800, ge=60)
    host: str = "127.0.0.1"
    port: int = 8080
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    # Sessions. Sign-in itself is the auth service (auth/, Better Auth); this API only validates
    # its session cookie. See server/README.md "Accounts and sign-in".
    # The secret Better Auth signs the session cookie with: the same variable as the auth service.
    auth_secret: Annotated[SecretStr | None, AfterValidator(_auth_secret)] = Field(
        default=None, validation_alias="BETTER_AUTH_SECRET"
    )
    # Secure cookies with the __Host- prefix. Turn off only for plain-http development.
    cookie_secure: bool = True
    session_max_days: int = Field(default=90, ge=1)  # absolute lifetime of a session
    elevated_session_hours: int = Field(default=12, ge=1)  # max session age for admin routes
    # Proxies whose X-Forwarded-For is trusted for the client address (passed to uvicorn).
    forwarded_allow_ips: str = "127.0.0.1"
    environment: Literal["development", "test", "production"] = "development"
    # Object storage. "file" is refused when environment="production"; "s3" and "gcs" need a bucket.
    storage_provider: Literal["file", "s3", "gcs"] = "file"
    storage_file_root: Path = Path("./data/objects")
    # S3-compatible storage (storage_provider="s3"). Leave the access key and secret unset to use
    # the AWS default credential chain (environment, shared config, instance or task role).
    storage_s3_bucket: str | None = None
    storage_s3_prefix: str = ""
    storage_s3_endpoint_url: str | None = None  # None means AWS; set for MinIO, R2, B2, Wasabi
    storage_s3_region: str | None = None
    storage_s3_access_key_id: SecretStr | None = None
    storage_s3_secret_access_key: SecretStr | None = None
    storage_s3_path_style: bool = False  # MinIO and most self-hosted servers need True
    # "when_required" for providers that reject botocore's default CRC checksums (verify per
    # provider; see server/README.md). Unset: "when_required" for Cloudflare R2 endpoints
    # (*.r2.cloudflarestorage.com), "when_supported" (the SDK default) for everything else.
    storage_s3_checksum_mode: Literal["when_supported", "when_required"] | None = None
    # Google Cloud Storage (storage_provider="gcs"). Credentials, first match wins: the inline
    # service-account JSON, the key file, then Application Default Credentials. An endpoint URL
    # targets an emulator (fake-gcs-server) and turns authentication off.
    storage_gcs_bucket: str | None = None
    storage_gcs_prefix: str = ""
    storage_gcs_endpoint_url: str | None = None
    storage_gcs_credentials_file: Path | None = None
    storage_gcs_credentials_json: SecretStr | None = None
    # Key lifecycle (OP-019); see server/README.md "Keys, recovery kit and backups". The master key
    # itself is never a setting: it is read from OPENPHOTOS_MASTER_KEY_FILE (or the discouraged
    # OPENPHOTOS_MASTER_KEY) by openphotos.crypto.master, outside this object.
    # Live updates (OP-030): seconds between SSE keep-alive comments on /api/events. Proxies and
    # load balancers often drop a response that is silent for 30 to 60 seconds.
    events_heartbeat_seconds: float = Field(default=15.0, gt=0, le=300)
    key_cache_ttl_seconds: int = Field(default=600, ge=1)  # unwrapped library and system keys
    kit_reminder_days: int = Field(default=182, ge=1)  # remind owners to check the kit
    # Encrypted database backups (pg_dump -Fc through OPHE into backups/), by the worker: daily and
    # after larger changes. KEEP_DAILY counts days, not backups.
    backup_keep_daily: int = Field(default=14, ge=1)
    backup_keep_weekly: int = Field(default=8, ge=0)
    backup_warn_hours: int = Field(default=48, ge=1)
    # "{major}" stands for the major version of the database server, whose tools must be used.
    pg_dump_path: str = "pg_dump"
    pg_restore_path: str = "pg_restore"
    # Job worker (OP-022). LISTEN/NOTIFY wakes the worker at once; polling is the fallback.
    worker_poll_seconds: float = Field(default=5.0, gt=0)
    worker_reclaim_seconds: float = Field(default=30.0, gt=0)  # how often expired leases are swept
    worker_grace_seconds: float = Field(default=30.0, ge=0)  # running jobs get this long on SIGTERM
    worker_max_concurrency: int | None = Field(default=None, ge=1)  # default: CPU cores - 1
    # Sleep when idle, for a platform that bills the worker while it runs and can start it again
    # (Cloudflare; server/README.md "Sleeping when idle"). "on": after ``worker_idle_minutes``
    # without a job the worker agrees to stop when asked (POST /sleep on the health port), and the
    # API marks responses to requests that queued a job (``jobs.wake``). While asleep it is woken
    # for the recurring jobs, together, at most every ``worker_wake_minutes``. "off": always on.
    worker_sleep: Literal["on", "off"] = "off"
    worker_idle_minutes: float = Field(default=10.0, ge=1, le=360)
    worker_wake_minutes: float = Field(default=60.0, ge=10, le=1440)
    # Health endpoint of the worker (GET /healthz), off unless a port is set. For platforms that
    # need a listening port to start and watch a container (Cloudflare Containers); 200 while the
    # job loop runs and the database answers, else 503. Compose leaves it off.
    worker_health_port: int | None = Field(default=None, ge=1, le=65535)
    worker_health_host: str = "0.0.0.0"  # noqa: S104 - a container port, reached from outside
    # Resumable uploads (OP-023); see server/README.md "Uploads".
    upload_max_file_bytes: int = Field(default=64 * 1024**3, ge=1, le=1 << 40)
    # Plaintext bytes per part. Raised automatically for files that would need over 10,000 parts.
    # S3 needs at least 5 MiB for every part but the last; keep the default outside tests.
    upload_part_size_bytes: Annotated[int, Field(ge=CHUNK_BYTES), AfterValidator(_part_size)] = (
        8 * 1024 * 1024
    )
    upload_session_ttl_hours: int = Field(default=7 * 24, ge=24)  # resumable for at least a day
    upload_max_sessions_per_user: int = Field(default=32, ge=1)  # open sessions at once
    # Part requests in memory, per process: two people whose browsers each send eight at once.
    upload_max_parallel_parts: int = Field(default=16, ge=1)
    # Completion hashes by reading the object back when the API process did not see every part in
    # order; up to this size inline, above it in an ``upload-verify`` job.
    upload_inline_verify_max_bytes: int = Field(default=64 * 1024 * 1024, ge=0)
    # Per user and per API process, requests per minute.
    upload_rate_create_per_minute: int = Field(default=600, ge=1)  # create, check, complete, abort
    upload_rate_parts_per_minute: int = Field(default=1200, ge=1)
    # Thumbnails and previews (OP-026); see server/README.md "Thumbnails and previews". "lazy" makes
    # only the 256 px thumbnail at upload time; the 2048 px preview is made when a ``thumb`` job
    # with payload {"preview": true} runs (OP-029 enqueues it when a viewer asks for one).
    previews: Literal["eager", "lazy"] = "eager"
    # Decoders run in a sandboxed child process (openphotos.media.sandbox).
    # Base wall clock; the job adds time for big files (``decode_seconds_per_mb`` per MiB of
    # original), so a 60 MP file and a 400 MP one both get a fair deadline.
    decode_timeout_seconds: float = Field(default=60.0, ge=1)
    decode_seconds_per_mb: float = Field(default=0.5, ge=0)
    # Address-space limit (Linux only). Files opened from scratch add their size on top, because
    # libvips maps them.
    decode_memory_mb: int = Field(default=4096, ge=256)
    # Decompression-bomb guard: declared pixels, checked before anything is decoded. Larger
    # images are decoded with shrink-on-load and sequential access, so memory does not grow with
    # the pixel count (see server/README.md "Heavy files").
    decode_max_pixels: int = Field(default=500_000_000, ge=1_000_000)
    # Up to this size the decrypted original is held in memory while it is decoded; between this
    # and ``decode_max_scratch_bytes`` it is streamed into the scratch directory instead
    # (OPENPHOTOS_SCRATCH_DIR, same operator duty as video); above that: no preview (``too_large``).
    decode_max_original_bytes: int = Field(default=256 * 1024 * 1024, ge=1024 * 1024)
    decode_max_scratch_bytes: int = Field(default=4 * 1024**3, ge=1024 * 1024)
    # Deep zoom (OP-039); see server/README.md "Deep zoom". Photos whose long edge is above
    # ``tiles_min_long_edge`` get a pyramid of 512 px WebP tiles, made by the ``tiles`` stage in
    # the decoder sandbox (same memory limit as above). "off" makes no new pyramids; existing
    # ones are still served.
    tiles: Literal["on", "off"] = "on"
    tiles_min_long_edge: int = Field(default=4096, ge=1024)
    # A pyramid with more tiles is made from the image halved (top level dropped) until it fits.
    tiles_max_tiles: int = Field(default=4096, ge=16, le=65536)
    # Deadline: the base plus this many seconds per megapixel of the tiled picture.
    tiles_timeout_seconds: float = Field(default=120.0, ge=10)
    tiles_seconds_per_mp: float = Field(default=2.0, ge=0)
    # Backfill of existing photos: every ``tiles_backfill_interval_minutes`` (0 = never), the
    # ``tiles-backfill`` job tops each library up to ``tiles_backfill_batch`` queued ``tiles``
    # jobs at backfill priority, so a large library is worked through without flooding the queue.
    tiles_backfill_batch: int = Field(default=100, ge=1, le=10_000)
    tiles_backfill_interval_minutes: int = Field(default=10, ge=0)
    # Smart search, people and text in photos (docs/design/search-and-people.md): the operator's
    # switches. "off": the feature is absent, with no job, no model file and no route. The owner
    # has their own, and that of text is off until they turn it on (``openphotos.ml.features``).
    smart_search: Literal["on", "off"] = "on"
    faces: Literal["on", "off"] = "on"
    text: Literal["on", "off"] = "on"
    # Connecting an app such as Claude (docs/design/connecting-agents.md): the operator's switch.
    # "off": there is no ``/mcp``. The owner has their own switch.
    agents: Literal["on", "off"] = "on"
    # What the worker costs (``openphotos.ml.prices``), for example "cloudflare/standard-4".
    worker_price: str | None = None
    # Video (OP-028); see server/README.md "Video". ffmpeg and ffprobe run as sandboxed children.
    # "off" stores and serves originals only (no transcode; the poster frame is still made).
    video_proxy: Literal["on", "off"] = "on"
    # The "p" of 720p: the short edge in pixels (1280x720, or 720x1280 upright); never enlarged.
    video_proxy_height: int = Field(default=720, ge=240, le=2160)
    video_proxy_crf: int = Field(default=23, ge=14, le=35)
    # Peak bitrate cap, kbit/s; default 4000 up to 720 px, 8000 above.
    video_proxy_max_kbps: int | None = Field(default=None, ge=300)
    video_proxy_preset: Literal[
        "ultrafast", "superfast", "veryfast", "faster", "fast", "medium"
    ] = "veryfast"
    video_threads: int = Field(default=2, ge=1, le=64)  # x264 and filter threads per transcode
    # Hard limits: a longer or larger video keeps its poster but gets no proxy (status "skipped").
    video_max_duration_seconds: int = Field(default=4 * 3600, ge=60)
    video_max_original_bytes: int = Field(default=16 * 1024**3, ge=1024 * 1024)
    # An H.264/AAC MP4 with the index first, at most this big and this fast, is served as is.
    video_direct_max_bytes: int = Field(default=1024**3, ge=0)
    video_direct_max_kbps: int = Field(default=8000, ge=0)
    video_probe_timeout_seconds: float = Field(default=60.0, ge=1)
    # Transcode deadline: 120 s plus this many seconds per second of video.
    video_transcode_timeout_factor: float = Field(default=3.0, ge=0.5)
    video_memory_mb: int = Field(default=4096, ge=512)  # address space of one ffmpeg (Linux)
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    # Where decrypted video is written while ffmpeg works (encryption design 7.3). Default: the
    # system temp dir, which is only a tmpfs or an encrypted volume if the operator made it one
    # (README "Video"). One 0700 directory per job, removed when the job ends. Created on first
    # use, so an empty ephemeral disk works (Cloudflare: /var/lib/openphotos/scratch, made in
    # the image). Nothing in it has to survive a restart.
    scratch_dir: Path | None = None
    # Ciphertext cache of the API server (server/README.md "Thumbnail delivery"): small derivatives
    # (thumbnails, small previews) kept on local disk exactly as the bucket stores them, still
    # encrypted, so a grid does not make a bucket request per tile. Off while the directory is
    # unset (development); compose.yml sets it. Originals and large files are never cached.
    ciphertext_cache_dir: Path | None = None
    ciphertext_cache_bytes: int = Field(default=2 * 1024**3, ge=1024 * 1024)
    ciphertext_cache_max_object_bytes: int = Field(default=512 * 1024, ge=1024)
    # Trash (OP-031): items stay restorable this many days, then the hourly ``trash-sweep`` job
    # purges them. The orphan sweep deletes bucket objects under ``o/`` and ``d/`` that no
    # database row refers to, once they are older than ``orphan_grace_hours`` (never less than 24:
    # an upload in progress writes its object long before its row exists). It runs every
    # ``orphan_sweep_interval_hours``; 0 switches the scheduled run off (the CLI still works).
    trash_retention_days: int = Field(default=30, ge=1, le=3650)
    orphan_grace_hours: int = Field(default=48, ge=24)
    orphan_sweep_interval_hours: int = Field(default=168, ge=0)
    # Album sharing (SHR-5); see server/README.md "Album sharing". The public origin builds invite
    # and album links (the same variable as the auth service; no path, no trailing slash).
    public_url: Annotated[str, AfterValidator(_origin)] = "http://localhost:5173"
    # Invites made by sharing with an unknown email: lifetime (the auth service's own setting) and
    # whether members (not only owners and admins) may create them.
    invite_ttl_days: int = Field(default=7, ge=1)
    members_can_invite: bool = False
    share_rate_per_minute: int = Field(default=20, ge=1)  # share creations per user, per process
    # ZIP downloads (POST /api/downloads): most files in one archive, and how long a download link
    # from POST /api/downloads/links stays valid.
    download_max_files: int = Field(default=10_000, ge=1)
    download_link_seconds: int = Field(default=300, ge=10, le=3600)
    # Optional mail (openphotos.mail): shares, forgotten passwords. Unset host: nothing is sent.
    # Port 465 uses implicit TLS; otherwise STARTTLS is used unless smtp_starttls is false.
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_starttls: bool = True
    smtp_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    # Maps (OP-044): the directory with the bundled world basemap (world.pmtiles, world.json) and
    # the glyphs (fonts/). In a checkout it is server/assets/maps; the image sets it to
    # /usr/share/openphotos/maps. See server/README.md "Maps".
    maps_dir: Path = DEFAULT_MAPS_DIR
    # Place names (OP-025): the directory with the bundled gazetteer (places.bin, places.json).
    # In a checkout it is server/assets/places; the image sets it to
    # /usr/share/openphotos/places. See server/README.md "Places".
    places_dir: Path = DEFAULT_PLACES_DIR

    @property
    def smtp_enabled(self) -> bool:
        return bool(self.smtp_host) and bool(self.smtp_from)


@lru_cache
def get_settings() -> Settings:
    return Settings()
