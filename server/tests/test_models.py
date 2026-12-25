import uuid

from openphotos.config import Settings
from openphotos.db.models import Base
from openphotos.ids import uuid7

INSTANCE_LEVEL = {
    "users",
    "sessions",
    "accounts",
    "verifications",
    "rate_limits",
    "passkeys",
    "invites",
    "storage_config",
    "settings",
    "audit_log",
    "libraries",
    "system_keys",
    "db_backups",
    "download_links",
    "agent_links",
    "jwks",
    "oauth_clients",
    "oauth_resources",
    "oauth_client_resources",
    "oauth_refresh_tokens",
    "oauth_access_tokens",
    "oauth_consents",
    "oauth_client_assertions",
    "places",
    "ml_progress",
}


def test_expected_tables_exist() -> None:
    assert set(Base.metadata.tables) == INSTANCE_LEVEL | {
        "cameras",
        "assets",
        "asset_metadata",
        "asset_videos",
        "stored_objects",
        "asset_location_plans",
        "asset_tiles",
        "library_keys",
        "uploads",
        "upload_parts",
        "jobs",
        "albums",
        "album_assets",
        "library_sequences",
        "library_changes",
        "album_shares",
        "place_names",
        "personal_places",
        "similar_reviews",
        "smart_albums",
        "tags",
        "asset_tags",
        "suggested_words",
        "tag_refusals",
        "asset_vectors",
        "asset_texts",
        "people",
        "faces",
        "face_vectors",
        "face_not_person",
        "people_apart",
        "people_merges",
    }


def test_library_scoped_tables_have_library_id() -> None:
    for name, table in Base.metadata.tables.items():
        if name not in INSTANCE_LEVEL:
            assert "library_id" in table.c, f"{name} is missing library_id"


def test_uuid7_shape_and_order() -> None:
    first, second = uuid7(), uuid7()
    assert first.version == 7
    assert first.variant == uuid.RFC_4122
    assert first != second
    assert first.int >> 80 <= second.int >> 80  # millisecond prefix never goes backwards


def test_settings_env_prefix(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("OPENPHOTOS_PORT", "9999")
    assert Settings().port == 9999
