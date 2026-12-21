"""Sized thumbnails: ``thumb_s`` and ``thumb_m`` stored objects.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-25

``stored_objects.role`` accepts the two new derivative roles (WebP, short edge 200 and 400 px).
No data is rewritten: the ``thumb`` handler version changed, so ``rerun_stale(stage="thumb")``
makes the new files for existing photos at backfill priority, a few at a time. Until an asset has
been regenerated it has no ``thumb_s`` or ``thumb_m`` and a client falls back to ``thumb``.
Videos get theirs the next time the ``video`` stage runs for them.

The downgrade deletes the rows of the two roles; the objects stay in the bucket as unreferenced
orphans.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "role IN ('original', 'thumb256', 'preview2048', 'video720', 'poster', 'facecrop')"
NEW = (
    "role IN ('original', 'thumb256', 'preview2048', 'video720', 'poster', 'facecrop', "
    "'thumb_s', 'thumb_m')"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_stored_objects_role"), "stored_objects", type_="check")
    op.create_check_constraint(op.f("ck_stored_objects_role"), "stored_objects", NEW)


def downgrade() -> None:
    op.execute("DELETE FROM stored_objects WHERE role IN ('thumb_s', 'thumb_m')")
    op.drop_constraint(op.f("ck_stored_objects_role"), "stored_objects", type_="check")
    op.create_check_constraint(op.f("ck_stored_objects_role"), "stored_objects", OLD)
