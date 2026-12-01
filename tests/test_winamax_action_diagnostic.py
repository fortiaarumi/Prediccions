from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import diagnose_winamax_action as diagnostic


def test_diagnostic_source_is_allowlisted_and_requests_historical_route_once():
    body = b'<html>no feed</html>'
    expected_url = diagnostic.DIAGNOSTIC_SOURCES[
        "historical-laliga-category-32"
    ]

    def fake_run(command, **_kwargs):
        if command[1] == "--version":
            return type("Completed", (), {"returncode": 0, "stdout": "curl test"})()
        Path(command[command.index("--output") + 1]).write_bytes(body)
        return type(
            "Completed",
            (),
            {
                "returncode": 0,
                "stdout": (
                    "200\ttext/html\t20\t"
                    f"{expected_url}\t0\t0.2\t"
                ),
            },
        )()

    with patch.object(diagnostic.subprocess, "run", side_effect=fake_run) as run, patch.object(
        diagnostic, "_curl_version", return_value="curl test"
    ):
        report = diagnostic.run_one_request("historical-laliga-category-32")

    request_commands = [
        call.args[0]
        for call in run.call_args_list
        if call.args[0][0] == "curl"
    ]
    assert len(request_commands) == 1
    assert request_commands[0][-1] == expected_url
    assert report["request"]["count"] == 1
    assert report["request"]["requested_url"] == expected_url
    assert report["effective_config"]["diagnostic_source"] == (
        "historical-laliga-category-32"
    )
    assert report["redaction"]["response_body_stored"] is False


def test_diagnostic_rejects_unlisted_source_without_requesting_it():
    with patch.object(diagnostic.subprocess, "run") as run:
        with pytest.raises(ValueError, match="Unsupported diagnostic source"):
            diagnostic.run_one_request("https://example.invalid/anything")

    run.assert_not_called()
