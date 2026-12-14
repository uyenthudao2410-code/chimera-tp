"""Module entrypoint for `python -m chimera_tp`."""

import sys


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ["daemon"]:
        # The service has no CLI options to parse. Keep the full command tree
        # out of long-lived processes, including all unrelated subcommands.
        from .daemon_entry import _configure_utf8, run_daemon

        _configure_utf8()
        return run_daemon()

    from .cli import main as cli_main

    return cli_main(arguments)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
