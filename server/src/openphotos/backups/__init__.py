"""Encrypted database backups and restore (OP-019, encryption design 5.5).

``service``: ``create_backup``, ``prune_backups``, ``list_bucket_backups``, ``restore_backup``,
``reconcile_keys``, and ``run_backup``, which the daily job (``openphotos.jobs.backup``) and
``openphotos backup create`` share. ``pg``: running ``pg_dump`` and ``pg_restore`` without a shell.
``health``: the state shown to the owner.
"""
