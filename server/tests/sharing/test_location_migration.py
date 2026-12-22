"""Revision 0023 on a database in use: shares and photos from before it stay as they are, with
nothing included, and the older version can go on writing. Needs Postgres."""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from openphotos.db.models import Album, AlbumAsset, AlbumShare, Asset, Base, Library, User
from openphotos.ids import uuid7

FLAGS = sa.text(
    "SELECT id, include_location, send_uncleaned, own_location, own_uncleaned FROM album_shares"
)


def test_existing_shares_include_nothing(alembic_config: Config, database_url: str) -> None:
    engine = sa.create_engine(database_url)
    names = ", ".join(t.name for t in Base.metadata.sorted_tables)
    owner, guest, library, album, share, photo = (uuid7() for _ in range(6))
    try:
        command.upgrade(alembic_config, "head")
        with engine.begin() as conn:
            conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
        with Session(engine) as db:
            for user, role in ((owner, "owner"), (guest, "member")):
                db.add(User(id=user, email=f"{role}@example.test", display_name=role, role=role))
            db.flush()
            db.add(Library(id=library, owner_id=owner, name="L"))
            db.flush()
            db.add(Album(id=album, library_id=library, name="Goa"))
            db.add(
                Asset(
                    id=photo,
                    library_id=library,
                    sha256="0" * 64,
                    file_name="a.jpg",
                    mime="image/jpeg",
                    kind="photo",
                    bytes=1,
                    gps_lat=15.01,
                    gps_lon=74.02,
                )
            )
            db.flush()
            db.add(AlbumAsset(album_id=album, asset_id=photo, library_id=library))
            db.add(
                AlbumShare(
                    id=share,
                    album_id=album,
                    library_id=library,
                    email="member@example.test",
                    user_id=guest,
                    role="viewer",
                    accepted_at=datetime.now(UTC),
                )
            )
            db.commit()
        command.downgrade(alembic_config, "0022")
        with engine.connect() as conn:
            before = conn.execute(sa.text("SELECT to_jsonb(a) FROM assets a")).scalar_one()

        command.upgrade(alembic_config, "0023")
        with engine.begin() as conn:
            assert conn.execute(sa.text("SELECT to_jsonb(a) FROM assets a")).scalar_one() == before
            flags = conn.execute(FLAGS).all()
            assert [tuple(row) for row in flags] == [(share, False, False, False, False)]
            # What the version before it writes, during a rolling deploy: no flags, and both kinds
            # of change to a photo.
            conn.execute(sa.text("DELETE FROM album_shares"))
            conn.execute(
                sa.text(
                    "INSERT INTO album_shares "
                    "(id, album_id, library_id, email, user_id, role, accepted_at) "
                    "VALUES (:s, :a, :l, 'member@example.test', :u, 'viewer', now())"
                ),
                {"s": share, "a": album, "l": library, "u": guest},
            )
            conn.execute(sa.text("UPDATE assets SET gps_lat = 15.02"))
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE album_shares SET include_location = true"))
            conn.execute(sa.text("UPDATE assets SET gps_lat = 15.03"))
        with engine.connect() as conn:
            kept = conn.execute(sa.text("SELECT gps_lat, file_name FROM assets")).one()
            assert tuple(kept) == (15.03, "a.jpg")
    finally:
        command.upgrade(alembic_config, "head")
        with engine.begin() as conn:
            conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
        engine.dispose()
