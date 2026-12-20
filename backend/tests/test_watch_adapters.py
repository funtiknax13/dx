"""Protocol fixtures exercise actual adapters without accounts or vendor requests."""

import hashlib
import json
from datetime import UTC, datetime
from io import BytesIO
from urllib.parse import parse_qs
from zipfile import ZipFile

import bcrypt
import httpx
import pytest

from app.core.config import settings
from app.services import coros_provider as coros
from app.services import suunto_provider as suunto
from app.services import watch_http
from app.services.workout_provider import WatchProviderError, get_provider
from tests.test_fit_service import _build_minimal_fit


def mock_http(monkeypatch, handler):
    def factory(headers=None):
        return httpx.Client(transport=httpx.MockTransport(handler), headers=headers)

    monkeypatch.setattr(watch_http, "client", factory)


def test_suunto_app_auth_known_vector():
    # Independent reference vector from the mobile protocol investigation.
    assert suunto._totp("alice@example.com", 1000000) == "215251"


def test_suunto_login_serializes_session_only(monkeypatch):
    def handler(request):
        assert str(request.url) == suunto.BASE + "login2"
        fields = parse_qs(request.content.decode())
        assert fields["l"] == ["alice@example.com"]
        assert fields["p"] == ["p&a=ssword"]
        assert len(fields["signature"][0]) == 43
        assert fields["totp"] == ["215251"]
        return httpx.Response(
            200, json={"sessionkey": "suunto-token", "userKey": "u1", "username": "Alice"}
        )

    mock_http(monkeypatch, handler)
    monkeypatch.setattr(suunto.time, "time", lambda: 30000000)
    auth = suunto.login("alice@example.com", "p&a=ssword")
    assert auth.account_id == "u1"
    assert json.loads(auth.session) == {"sessionkey": "suunto-token", "userKey": "u1"}
    assert "p&a" not in auth.session and "signature" not in auth.session


def test_coros_login_uses_selected_region_and_keeps_only_session(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.host == "teamapi.coros.com"
        if request.url.path == "/account/login":
            data = json.loads(request.content)
            assert data["accountType"] == 2
            digest = hashlib.md5(b"secret-password", usedforsecurity=False).hexdigest().encode()
            assert bcrypt.checkpw(digest, data["p1"].encode())
            assert data["p1"].startswith(data["p2"])
            return httpx.Response(
                200,
                json={
                    "result": "0000",
                    "data": {
                        "accessToken": "coros-token",
                        "userId": 42,
                    },
                },
            )
        assert request.headers["accessToken"] == "coros-token"
        return httpx.Response(
            200,
            json={
                "result": "0000",
                "data": {
                    "userId": 42,
                    "nickname": "Alice",
                },
            },
        )

    mock_http(monkeypatch, handler)
    auth = coros.login("alice@example.com", "secret-password", "us")
    assert auth.account_id == "us:42" and auth.account_name == "Alice"
    assert json.loads(auth.session) == {
        "access_token": "coros-token",
        "user_id": "42",
        "region": "us",
    }
    assert len(requests) == 2 and "p1" not in auth.session


@pytest.mark.parametrize("vendor", ["suunto", "coros"])
def test_adapters_pagination_units_sports_and_fit_download(monkeypatch, vendor):
    is_suunto = vendor == "suunto"
    session = json.dumps(
        {"sessionkey": "token", "userKey": "u1"}
        if is_suunto
        else {
            "access_token": "token",
            "user_id": "42",
            "region": "eu",
        }
    )
    started = datetime(2026, 5, 1, 8, tzinfo=UTC)
    rows = (
        [
            {
                "key": "w1",
                "activityId": 60,
                "startTime": int(started.timestamp() * 1000),
                "totalDistance": 10000,
                "totalTime": 3600,
            },
            {"key": "w2", "activityId": 53},
        ]
        if is_suunto
        else [
            {
                "labelId": "w1",
                "sportType": 102,
                "startTime": int(started.timestamp()),
                "distance": 10000,
                "totalTime": 3600,
            },
            {"labelId": "w2", "sportType": 101},
        ]
    )
    download_urls = []

    def handler(request):
        assert request.headers["STTAuthorization" if is_suunto else "accessToken"] == "token"
        if "exportFit" in request.url.path:
            return httpx.Response(200, content=_build_minimal_fit())
        if request.url.path.endswith("/download"):
            assert request.method == "POST"
            assert request.url.params["sportType"] == "102"
            assert request.url.params["fileType"] == "4"
            return httpx.Response(
                200,
                json={
                    "result": "0000",
                    "data": {
                        "fileUrl": "https://files.coros.com/w1.fit?signature=secret",
                    },
                },
            )
        assert request.url.params["offset" if is_suunto else "pageNumber"] == (
            "30" if is_suunto else "2"
        )
        return httpx.Response(
            200,
            json={"error": None, "payload": rows}
            if is_suunto
            else {
                "result": "0000",
                "data": {"dataList": rows, "totalPage": 3},
            },
        )

    def public_file(url):
        download_urls.append(url)
        return watch_http.fit_file(_build_minimal_fit())

    mock_http(monkeypatch, handler)
    monkeypatch.setattr(watch_http, "download_public_fit", public_file)
    adapter = get_provider(vendor)
    _, workouts = adapter.list_workouts(session, 30, 30)
    assert len(workouts) == 2
    assert adapter.has_more is (not is_suunto)
    workout = workouts[0]
    assert workout.distance_km == 10 and workout.duration_seconds == 3600
    assert workout.started_at == started
    assert workout.sport == ("navigation" if is_suunto else "running")
    assert workouts[1].sport == "unsupported"
    _, file = adapter.download_workout(session, workout.external_id, workout.activity_type)
    assert file.parsed.distance_km == 1 and len(file.parsed.track_points) == 3
    assert len(download_urls) == (0 if is_suunto else 1)


@pytest.mark.parametrize("status", [401, 403, 429, 500, 302])
def test_http_errors_sanitized_without_secret_leaks(monkeypatch, status):
    mock_http(monkeypatch, lambda _: httpx.Response(status, text="password=secret; token=private"))
    with watch_http.client() as client, pytest.raises(WatchProviderError) as error:
        watch_http.json_request(client, "Vendor", "GET", "https://vendor.example/workouts")
    assert "secret" not in str(error.value) and "private" not in str(error.value)
    assert error.value.reauth is (status in {401, 403})
    if status == 429:
        assert error.value.status == 429


def test_coros_expired_session_is_reauth(monkeypatch):
    mock_http(
        monkeypatch,
        lambda _: httpx.Response(
            200,
            json={
                "result": "1019",
                "message": "leaked-token",
            },
        ),
    )
    with pytest.raises(WatchProviderError) as error:
        coros.CorosWorkoutProvider().list_workouts(
            json.dumps({"access_token": "t", "user_id": "42", "region": "eu"}), 0, 30
        )
    assert error.value.reauth and "leaked-token" not in str(error.value)


def test_suunto_server_error_does_not_discard_session(monkeypatch):
    mock_http(
        monkeypatch,
        lambda _: httpx.Response(
            200,
            json={
                "error": {"code": 500, "description": "private-token"},
                "payload": None,
            },
        ),
    )
    with pytest.raises(WatchProviderError) as error:
        suunto.SuuntoWorkoutProvider().list_workouts('{"sessionkey":"s","userKey":"u"}', 0, 30)
    assert not error.value.reauth and "private-token" not in str(error.value)


@pytest.mark.parametrize("vendor", ["suunto", "coros"])
def test_corrupt_session_does_not_make_requests(monkeypatch, vendor):
    mock_http(monkeypatch, lambda _: pytest.fail("Corrupt sessions must not contact vendors"))
    with pytest.raises(WatchProviderError) as error:
        get_provider(vendor).list_workouts("[]", 0, 30)
    assert error.value.reauth


def test_coros_does_not_accept_custom_api_origin():
    with pytest.raises(WatchProviderError):
        coros.login("alice", "secret", "http://127.0.0.1")


@pytest.mark.parametrize("body", [b"{}", b"not-json", b"[]"])
def test_unknown_vendor_payload_is_controlled(monkeypatch, body):
    mock_http(monkeypatch, lambda _: httpx.Response(200, content=body))
    with pytest.raises(WatchProviderError):
        suunto.SuuntoWorkoutProvider().list_workouts('{"sessionkey":"s","userKey":"u"}', 0, 30)


def test_response_and_zip_limits(monkeypatch):
    monkeypatch.setattr(settings, "max_track_file_size_bytes", 1000)
    mock_http(monkeypatch, lambda _: httpx.Response(200, content=b"x" * 1001))
    with watch_http.client() as client, pytest.raises(WatchProviderError):
        watch_http.request(client, "Vendor", "GET", "https://vendor.example/file")
    archive = BytesIO()
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("one.fit", _build_minimal_fit())
        zipped.writestr("two.fit", _build_minimal_fit())
    with pytest.raises(WatchProviderError):
        watch_http.fit_file(archive.getvalue())


def test_public_file_fetch_uses_safe_downloader_without_account_headers(monkeypatch):
    async def download(url):
        assert url == "https://files.coros.com/w1.fit"
        return _build_minimal_fit(), "application/octet-stream", ""

    monkeypatch.setattr(watch_http, "fetch_external_workout_file", download)
    assert watch_http.download_public_fit("https://files.coros.com/w1.fit").extension == ".fit"
