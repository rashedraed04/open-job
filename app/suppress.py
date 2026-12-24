"""Record a company's opt-out so the app never emails it again.

    python -m app.suppress hr@company.com --reason "Asked by email, 25 Dec 2026"

Writes to the database in ``DATABASE_URL`` (or ``.env``). Check that the request
really comes from the company first: there is deliberately no public endpoint,
because anyone could use one to block a company they don't represent.
"""

import argparse
import sys
from typing import Optional, Sequence

import app.config  # noqa: F401  (loads .env before app.database reads DATABASE_URL)
from app.company_upload import is_valid_email
from app.database import DATABASE_IS_SQLITE, sync_engine, sync_session_factory
from app.models import Base, SuppressedEmail


def suppress_email(email: str, reason: Optional[str] = None) -> bool:
    """Block *email*. Returns False when it was already blocked."""
    # Sending and listing both compare lower-cased addresses.
    email = (email or "").strip().lower()
    if not is_valid_email(email):
        raise ValueError(f"Not a valid email address: {email!r}")
    with sync_session_factory() as session:
        if session.query(SuppressedEmail).filter(SuppressedEmail.email == email).first():
            return False
        session.add(SuppressedEmail(email=email, reason=reason))
        session.commit()
        return True


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.suppress", description="Record a company opt-out.")
    parser.add_argument("emails", nargs="+", metavar="email")
    parser.add_argument("--reason", default="Opt-out request", help="kept with the entry")
    args = parser.parse_args(argv)

    invalid = [email for email in args.emails if not is_valid_email(email.strip().lower())]
    if invalid:
        print(f"Nothing saved. Not valid email addresses: {', '.join(invalid)}", file=sys.stderr)
        return 2

    if DATABASE_IS_SQLITE:
        Base.metadata.create_all(sync_engine)
    print(f"Database: {sync_engine.url.host or sync_engine.url.database}")
    for email in args.emails:
        added = suppress_email(email, args.reason)
        print(f"{'Blocked' if added else 'Already blocked'}: {email.strip().lower()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
