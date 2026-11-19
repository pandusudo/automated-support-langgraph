"""Operator commands for the investigation queue."""

import argparse
import json
import sys

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from config.db import engine
from repositories.investigations import InvestigationRepository
from repositories.tickets import TicketRepository
from services.errors import ApplicationError


def execute(args: argparse.Namespace) -> None:
    with Session(engine) as session:
        repository = InvestigationRepository(session)

        if args.command == "list":
            cases = repository.list_cases(
                args.status, args.destination, args.limit, args.offset
            )
            print(
                json.dumps(
                    [
                        case.model_dump(
                            mode="json", exclude={"summary", "close_reason"}
                        )
                        for case in cases
                    ]
                )
            )
        elif args.command == "show":
            case = repository.get(args.ticket_id).model_dump(mode="json")
            case["customer_replies"] = repository.customer_replies(args.ticket_id)
            print(json.dumps(case))
        else:
            with TicketRepository().lock(args.ticket_id):
                if args.command == "claim":
                    case = repository.claim(
                        args.ticket_id, args.operator, args.engineering
                    )
                else:
                    case = repository.close(args.ticket_id, args.operator, args.reason)

            print(case.model_dump_json(exclude={"summary", "close_reason"}))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list")
    listing.add_argument(
        "--status", choices=("active", "open", "assigned", "closed"), default="active"
    )
    listing.add_argument(
        "--destination", choices=("support", "engineering", "security")
    )
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--offset", type=int, default=0)
    show = commands.add_parser(
        "show", help="View the case, including customer excerpts"
    )
    show.add_argument("ticket_id")
    claim = commands.add_parser("claim")
    claim.add_argument("ticket_id")
    claim.add_argument("--operator", required=True)
    claim.add_argument(
        "--engineering",
        action="store_true",
        help="Move a support case to engineering when claiming it",
    )
    close = commands.add_parser("close")
    close.add_argument("ticket_id")
    close.add_argument("--operator", required=True)
    close.add_argument(
        "--reason", required=True, help="Operational reason without customer data"
    )
    args = parser.parse_args()

    if args.command == "list" and (not 1 <= args.limit <= 100 or args.offset < 0):
        parser.error("--limit must be 1–100 and --offset must be non-negative")

    if args.command in ("claim", "close"):
        args.operator = args.operator.strip()

        if not 1 <= len(args.operator) <= 100:
            parser.error("--operator must contain 1–100 characters")

    if args.command == "close":
        args.reason = args.reason.strip()

        if not 1 <= len(args.reason) <= 500:
            parser.error("--reason must contain 1–500 characters")

    try:
        execute(args)
    except ApplicationError as error:
        print(error.message, file=sys.stderr)

        return 1
    except SQLAlchemyError:
        print(
            "Investigation storage unavailable. Check the database and migration status.",
            file=sys.stderr,
        )

        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
