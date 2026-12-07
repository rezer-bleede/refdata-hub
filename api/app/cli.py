"""Operational CLI for bootstrap tasks such as API token management."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from sqlmodel import Session, select

from .config import load_settings
from .database import create_db_engine, init_db
from .models import ApiToken
from .services.auth import create_token_record, normalize_scopes


def _session() -> Session:
    settings = load_settings()
    engine = create_db_engine(settings)
    init_db(engine, settings=settings)
    return Session(engine)


def _create_token(args: argparse.Namespace) -> int:
    scopes = normalize_scopes(args.scopes.split(","))
    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=args.expires_days)
        if args.expires_days
        else None
    )
    with _session() as session:
        existing = session.exec(
            select(ApiToken).where(ApiToken.name == args.name)
        ).first()
        if existing:
            print(f"A token named '{args.name}' already exists.")
            return 1
        record, token = create_token_record(
            session,
            name=args.name,
            actor_type=args.actor_type,
            scopes=scopes,
            expires_at=expires_at,
        )
        print(f"Created token '{record.name}' ({record.actor_type}) scopes={scopes}")
        print(token)
    return 0


def _list_tokens(_: argparse.Namespace) -> int:
    with _session() as session:
        records = session.exec(select(ApiToken).order_by(ApiToken.name)).all()
        if not records:
            print("No API tokens.")
            return 0
        for record in records:
            state = "active" if record.active else "revoked"
            print(
                f"{record.name}\t{record.actor_type}\t{state}\t"
                f"{','.join(record.scopes)}\t{record.token_prefix}"
            )
    return 0


def _revoke_token(args: argparse.Namespace) -> int:
    with _session() as session:
        record = session.exec(
            select(ApiToken).where(ApiToken.name == args.name)
        ).first()
        if not record:
            print(f"No token named '{args.name}'.")
            return 1
        record.active = False
        session.add(record)
        session.commit()
        print(f"Revoked token '{record.name}'.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="refdata", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    tokens = commands.add_parser("tokens", help="Manage API tokens")
    token_commands = tokens.add_subparsers(dest="tokens_command", required=True)

    create = token_commands.add_parser("create", help="Create a token")
    create.add_argument("--name", required=True)
    create.add_argument(
        "--actor-type", default="agent", choices=["human", "agent", "service"]
    )
    create.add_argument("--scopes", default="read,write,propose")
    create.add_argument("--expires-days", type=int, default=None)
    create.set_defaults(handler=_create_token)

    listing = token_commands.add_parser("list", help="List tokens")
    listing.set_defaults(handler=_list_tokens)

    revoke = token_commands.add_parser("revoke", help="Revoke a token by name")
    revoke.add_argument("--name", required=True)
    revoke.set_defaults(handler=_revoke_token)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
