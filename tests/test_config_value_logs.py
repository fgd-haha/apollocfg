"""Configuration values stay observable without leaking credentials to log sinks."""

import json
import logging

import pytest
import requests_mock

from apollocfg import ApolloClient
from apollocfg.redaction import redact_value
from tests.conftest import CONFIG_URL, config_payload, notification_payload

PATH = f"{CONFIG_URL}/configs/unit-app/default/application"


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("FEATURE_FLAG", "enabled", "enabled"),
        ("PASSWORD", "fixture-secret", "***"),
        ("clientSecret", "fixture-secret", "***"),
        ("MYSQL_DSN", "user:fixture-secret@db:3306/app", "***"),
        ("REDIS_URL", "redis://user:fixture-secret@cache:6379/2", "redis://***:***@cache:6379/2"),
        ("BIGDATA_BASE_URL", "https://api.example.com/v2", "https://api.example.com/v2"),
        (
            "SERVICE_URL",
            "https://api.example.com/?api_key=fixture-secret&mode=fast",
            "https://api.example.com/?api_key=%2A%2A%2A&mode=fast",
        ),
        (
            "USERS",
            '[{"name":"alice","password":"fixture-secret","limit":3}]',
            [{"name": "alice", "password": "***", "limit": 3}],
        ),
        ("CONFIG", '{"token": "fixture-secret"', "***"),
        ("DATABASE", "user:fixture-secret@tcp(db:3306)/app", "***"),
        ("SETTINGS", "host: db\npassword: fixture-secret", "***"),
        ("EMPTY", "", ""),
    ],
)
def test_redaction(key, value, expected):
    assert redact_value(key, value) == expected


def test_startup_and_notification_change_log_safe_old_and_new_values(client_kwargs, monkeypatch):
    monkeypatch.setenv("POD_NAME", "gray-pod")
    lines = []
    with requests_mock.Mocker() as mock:
        mock.get(
            PATH,
            [
                {"json": config_payload({"PROBE": "gray-v1", "API_TOKEN": "fixture-old"}, "r1")},
                {"json": config_payload({"PROBE": "gray-v2", "API_TOKEN": "fixture-new"}, "r2")},
            ],
        )
        mock.get(f"{CONFIG_URL}/notifications/v2", json=notification_payload())
        client = ApolloClient(label="grayTest", config_log_callback=lines.append, **client_kwargs)
        client._fetch_namespace("application", initial=True)
        client._poll_once_inner()
        client.log_configs()
        assert client.get_value("API_TOKEN") == "fixture-new"
        assert len(lines) == 3
        startup = json.loads(lines[0].split(" ", 3)[3])
        change = json.loads(lines[1].split(" ", 3)[3])
        assert startup["values"] == {"PROBE": "gray-v1", "API_TOKEN": "***"}
        assert change["changes"]["PROBE"] == {"old": "gray-v1", "new": "gray-v2"}
        assert change["changes"]["API_TOKEN"] == {"old": "***", "new": "***"}
        assert change["label"] == "grayTest" and change["pod"] == "gray-pod"
        assert all("fixture-old" not in line and "fixture-new" not in line for line in lines)
        client.close()


def test_frozen_and_removed_values_and_logging_failure_keep_delivery(client_kwargs, caplog):
    calls = []

    def broken_log(message):
        raise RuntimeError("should-not-appear")

    with requests_mock.Mocker() as mock:
        mock.get(
            PATH,
            [
                {
                    "json": config_payload(
                        {"FROZEN": "before", "REMOVED": "old", "MYSQL_PASSWORD": "fixture-old"},
                        "r1",
                    )
                },
                {"json": config_payload({"FROZEN": "after"}, "r2")},
            ],
        )
        client = ApolloClient(
            frozen_keys=["FROZEN"], config_log_callback=broken_log, **client_kwargs
        )
        client.register_callback(lambda namespace, changes: calls.append(changes))
        with caplog.at_level(logging.INFO, logger="apollocfg"):
            client._fetch_namespace("application", initial=True)
            client._fetch_namespace("application")
        assert client.get_value("FROZEN") == "before"
        assert calls[0]["REMOVED"] == {"old": "old", "new": None}
        assert "FROZEN" not in calls[0]
        assert "should-not-appear" not in caplog.text and "fixture-old" not in caplog.text
        client.close()
