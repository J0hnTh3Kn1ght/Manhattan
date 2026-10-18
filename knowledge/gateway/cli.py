"""
Command-line access to the Knowledge Gateway.

An operator-facing debugging tool. It goes through exactly the same
read-only gateway the model does -- there is no privileged path to Grimoire
here -- so it is also the quickest way to reproduce what a tool call saw.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Callable, Sequence

from .config import DEFAULT_LIMIT, DOCUMENT_EXTENSIONS
from .base import KnowledgeBase
from .errors import GatewayError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowledge-gateway",
        description="Manhattan-AI local Knowledge Gateway",
    )

    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
    )

    search = subparsers.add_parser(
        "search",
        help="Search the local corpus.",
    )
    search.add_argument("query")
    search.add_argument("--category")
    search.add_argument("--limit", type=int, default=DEFAULT_LIMIT)

    read = subparsers.add_parser(
        "read",
        help="Read one document.",
    )
    read.add_argument("source")
    read.add_argument("path")
    read.add_argument(
        "--max-chars",
        type=int,
        help="Bound the output the way a tool call would.",
    )
    read.add_argument(
        "--json",
        action="store_true",
        help="Emit the tool-shaped JSON response instead of raw text.",
    )

    retrieve = subparsers.add_parser(
        "retrieve",
        help="Search and read in one step.",
    )
    retrieve.add_argument("query")
    retrieve.add_argument("--category")
    retrieve.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    retrieve.add_argument(
        "--text",
        action="store_true",
        help="Render as one context block instead of JSON.",
    )

    subparsers.add_parser(
        "status",
        help="Show both knowledge sources.",
    )

    return parser


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _search(gateway: KnowledgeBase, args: argparse.Namespace) -> int:
    _emit_json(
        gateway.search(
            query=args.query,
            category=args.category,
            limit=args.limit,
        )
    )
    return EXIT_OK


def _read(gateway: KnowledgeBase, args: argparse.Namespace) -> int:
    if args.json or args.max_chars is not None:
        payload = gateway.read_for_tool(
            source=args.source,
            path=args.path,
            **({"max_chars": args.max_chars} if args.max_chars is not None else {}),
        )

        if args.json:
            _emit_json(payload)
        else:
            print(payload["content"])

        return EXIT_OK

    print(gateway.read(source=args.source, path=args.path))
    return EXIT_OK


def _retrieve(gateway: KnowledgeBase, args: argparse.Namespace) -> int:
    if args.text:
        print(
            gateway.retrieve_text(
                query=args.query,
                category=args.category,
                limit=args.limit,
            )
        )
        return EXIT_OK

    _emit_json(
        gateway.retrieve(
            query=args.query,
            category=args.category,
            limit=args.limit,
        )
    )
    return EXIT_OK


def _status(gateway: KnowledgeBase, args: argparse.Namespace) -> int:
    """Report both knowledge sources."""
    state = gateway.describe()
    local = state["local"]
    grimoire = state["grimoire"]

    print(f"Local:     {local['root']}")

    if local["indexed"]:
        print(f"           {local['documents']} documents indexed")

        for name, count in sorted(local["sources"].items()):
            print(f"             {name}: {count}")
    else:
        folders = local["available_sources"]
        print("           not indexed yet - run knowledge-index")

        if folders:
            print(f"           folders: {', '.join(folders)}")

    if grimoire["available"]:
        print(f"Grimoire:  available at {grimoire['endpoint']}")
    else:
        print(f"Grimoire:  unavailable ({grimoire['detail']})")

    print(f"Documents: {', '.join(sorted(DOCUMENT_EXTENSIONS))}")

    # Local knowledge alone is a usable state, so this is only an error when
    # nothing at all can answer.
    if not grimoire["available"] and not local["indexed"]:
        return EXIT_ERROR

    return EXIT_OK


COMMANDS: dict[str, Callable[[KnowledgeBase, argparse.Namespace], int]] = {
    "search": _search,
    "read": _read,
    "retrieve": _retrieve,
    "status": _status,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    handler = COMMANDS.get(args.command)

    if handler is None:  # pragma: no cover - argparse rejects this first
        parser.error(f"Unknown command: {args.command}")
        return EXIT_USAGE

    try:
        # Construction validates the endpoint, so it belongs inside the
        # handler rather than escaping as a traceback.
        gateway = KnowledgeBase()
        return handler(gateway, args)
    except (GatewayError, ValueError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except BrokenPipeError:
        # Piping into head/less closes the stream early; that is not a failure.
        try:
            sys.stdout.close()
        except BrokenPipeError:
            pass
        return EXIT_OK
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    raise SystemExit(main())
