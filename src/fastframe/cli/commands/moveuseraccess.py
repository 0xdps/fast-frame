"""Move privileges out of ``user_data`` into the ``auth_user_access`` table.

One-time upgrade step from FastFrame 0.1.x, where superuser/admin flags,
direct permissions, and the session version lived in ``user_data``. Run
``makemigrations`` and ``migrate`` first so the table exists.

Dry run by default: it prints every grant it would make. Until this
release ``user_data`` was writable through the admin and REST APIs, so
check the list for accounts that should not be privileged before running
again with ``--apply``.
"""

from __future__ import annotations

import argparse


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the changes. Without it, only report what would move.",
    )


def execute(args: argparse.Namespace) -> None:
    from fastframe.core.bootstrap import bootstrap

    bootstrap()

    from fastframe.contrib.auth.access import move_legacy_privileges
    from fastframe.db.session import session_scope

    apply = bool(getattr(args, "apply", False))
    with session_scope():
        report = move_legacy_privileges(apply=apply)

    if not report:
        print("No user has privilege keys in user_data. Nothing to move.")
        return

    for entry in report:
        flags = ", ".join(f"{key}={value!r}" for key, value in entry["legacy"].items())
        print(f"  {entry['user']} (pk={entry['pk']}): {flags}")

    if apply:
        print(f"Moved privileges for {len(report)} user(s) into auth_user_access.")
    else:
        print(
            f"{len(report)} user(s) have privilege keys in user_data. "
            "Review the list above, then run again with --apply."
        )
