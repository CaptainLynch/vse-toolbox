"""Read-only agent entry point. Business modules are loaded by command."""

from __future__ import annotations

import sqlite3
import sys

from .contract import (
    BUDGETS, COMMANDS, EXIT, FORM_KEYS, OVERDUE, Failure, command_hint, display,
    encode_response, error_result, parse_request, result,
)


def _static(request):
    from core.version import get_app_version_info

    if request.command == "help":
        topic = request.params
        commands = [usage for name, usage in COMMANDS.items() if not topic or name.startswith(topic + ".")]
        return result("help", "static", {"commands": commands, "schema": "agent_cli_v1.schema.json"})

    version = get_app_version_info(probe_writable_root=False)
    data = {
        "commands": COMMANDS, "schema": "agent_cli_v1.schema.json", "formKeys": FORM_KEYS,
        "signContractVersion": 1, "hostVersion": display(version["rawVersion"]), "frozen": version["isFrozen"],
        "pythonVersion": ".".join(map(str, sys.version_info[:3])), "sqliteVersion": sqlite3.sqlite_version,
        "statuses": EXIT, "overdueStates": OVERDUE, "budgets": BUDGETS, "limit": {"min": 1, "max": 50, "default": 10},
        "rootOptions": ["--data-root", "--workspace-project"], "signModes": ["archive", "fixture", "txt"],
        "artifactKinds": ["external", "sections", "approval", "report", "risk", "section", "ncr-cost"],
        "costUnits": {"investment": "万元", "vehicleChange": "元"},
        "legacySignScope": "requires_exact_source_evidence",
    }
    return result("capabilities", "static", data)


def _dispatch(request):
    if request.source == "static":
        return _static(request), None
    if request.command == "sign-daily.show":
        from .sign_daily import execute
    elif request.command.startswith("project-overview."):
        from .overview import execute
    else:
        from .forms import execute
    return execute(request)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command, source = command_hint(argv), None
    try:
        request = parse_request(argv)
        command, source = request.command, request.source
        reply, bundle = _dispatch(request)
        raw = encode_response(reply)
        if bundle is not None:
            bundle.publish()
    except Failure as failure:
        reply = error_result(command, source, failure)
        raw = encode_response(reply)
    except Exception:
        reply = error_result(command, source, Failure("internal_error", "unexpected_error"))
        raw = encode_response(reply)
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()
    return EXIT[reply["status"]]
