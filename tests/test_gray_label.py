"""Gray labels must survive every fetch path and URL signing."""
from __future__ import annotations

import base64
import hashlib
import hmac
from urllib.parse import parse_qs, urlsplit

import pytest
import requests_mock

from apollocfg import ApolloClient, ConfigManager
from apollocfg._factory import create_config_manager, create_config_manager_from_env
from tests.conftest import CONFIG_URL, config_payload, notification_payload

CONFIG_PATH = f"{CONFIG_URL}/configs/unit-app/default/application"
NOTIFY_PATH = f"{CONFIG_URL}/notifications/v2"


@pytest.mark.parametrize("label", ["", "  ", None])
def test_absent_or_blank_labels_do_not_send_parameter(monkeypatch, client_kwargs, label):
    # A deployment environment must not silently change explicit SDK behavior.
    monkeypatch.setenv("APOLLO_LABEL", "inherited-platform-label")
    client = ApolloClient(label=label, **client_kwargs)
    with requests_mock.Mocker() as mock:
        mock.get(CONFIG_PATH, json=config_payload({"TRACK": "normal"}))
        client._fetch_namespace("application")
        assert "label" not in parse_qs(urlsplit(mock.last_request.url).query)
    assert client.get_value("TRACK") == "normal"
    client.close()


def test_gray_and_normal_clients_keep_separate_config_across_refreshes(client_kwargs):
    gray = ApolloClient(label=" grayTest ", **client_kwargs)
    normal = ApolloClient(**client_kwargs)
    version = [1]

    def response(request, context):
        label = parse_qs(urlsplit(request.url).query).get("label")
        track = "gray" if label == ["grayTest"] else "normal"
        return config_payload({"TRACK": f"{track}-{version[0]}"}, f"{track}-{version[0]}")

    with requests_mock.Mocker() as mock:
        mock.get(CONFIG_PATH, json=response)
        mock.get(NOTIFY_PATH, json=notification_payload())
        gray._fetch_namespace("application", initial=True)
        normal._fetch_namespace("application", initial=True)
        assert gray.get_value("TRACK") == "gray-1"
        assert normal.get_value("TRACK") == "normal-1"
        version[0] = 2
        gray._poll_once_inner()
        assert gray.get_value("TRACK") == "gray-2"
        assert normal.get_value("TRACK") == "normal-1"
        # Periodic refresh and os-theta get_fresh use this same fetch method.
        version[0] = 3
        gray._fetch_namespace("application")
        assert gray.get_value("TRACK") == "gray-3"
        notifications = [r for r in mock.request_history if "/notifications/" in r.url]
        assert len(notifications) == 1
        assert parse_qs(urlsplit(notifications[0].url).query)["label"] == ["grayTest"]
    gray.close()
    normal.close()


@pytest.mark.parametrize("label", ["grayTest", "gray + 中文 & tag"])
def test_label_is_encoded_and_included_in_actual_request_signature(
    client_kwargs, label
):
    client = ApolloClient(label=label, access_key_secret="test-secret", **client_kwargs)
    with requests_mock.Mocker() as mock:
        mock.get(CONFIG_PATH, json=config_payload({"K": "V"}))
        mock.get(NOTIFY_PATH, status_code=304)
        client._fetch_namespace("application")
        client._poll_once_inner()
        for request in mock.request_history:
            url = urlsplit(request.url)
            assert parse_qs(url.query)["label"] == [label]
            path = url.path + "?" + url.query
            plain = request.headers["Timestamp"] + "\n" + path
            expected = base64.b64encode(hmac.new(
                b"test-secret", plain.encode(), hashlib.sha1
            ).digest()).decode()
            assert request.headers["Authorization"] == f"Apollo unit-app:{expected}"
    client.close()


def test_explicit_label_forwarding_is_independent_of_environment(monkeypatch, client_kwargs):
    monkeypatch.setenv("APOLLO_LABEL", "grayTest")
    assert ApolloClient(label="batchTest", **client_kwargs).label == "batchTest"
    assert ApolloClient(label="", **client_kwargs).label == ""
    assert ConfigManager(label="batchTest", **client_kwargs).client.label == "batchTest"
    assert create_config_manager(label="", auto_start=False, **client_kwargs).client.label == ""


def test_environment_factory_requires_explicit_label(monkeypatch):
    monkeypatch.setenv("APOLLO_APP_ID", "unit-app")
    monkeypatch.setenv("APOLLO_CONFIG_URL", CONFIG_URL)
    monkeypatch.setenv("APOLLO_LABEL", "grayTest")
    normal = create_config_manager_from_env(auto_start=False)
    gray = create_config_manager_from_env(auto_start=False, label="custom-canary")
    assert normal.client.label == ""
    assert gray.client.label == "custom-canary"
    normal.client.close()
    gray.client.close()
