"""Tests that send real HTTP requests from the client to a local server.

The other tests replace the HTTP layer; these check what actually goes
over the wire.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.dolphin import api
from custom_components.dolphin.api import (
    DolphinAppClient,
    DolphinAuthError,
    DolphinClient,
    DolphinConnectionError,
    DolphinResponseError,
)


class Server:
    """A tiny Dolphin look-alike that records what it receives."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.answers: dict[str, Any] = {}

    async def handle(self, request: web.Request) -> web.Response:
        fields = dict(await request.post())
        name = request.match_info["name"]
        self.requests.append((request.path, request.content_type, fields))
        answer = self.answers.get(name, {"Status": "OK"})
        if isinstance(answer, int):
            return web.Response(status=answer)
        if isinstance(answer, str):
            return web.Response(text=answer)
        return web.json_response(answer)


@pytest.fixture
async def server(
    socket_enabled: None, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Server]:
    fake = Server()
    app = web.Application()
    app.router.add_post("/{base:HA/V1|V2|API}/{name}.php", fake.handle)
    test_server = TestServer(app)
    await test_server.start_server()
    root = f"http://127.0.0.1:{test_server.port}"
    monkeypatch.setattr(api, "BASE_URL", f"{root}/HA/V1")
    monkeypatch.setattr(api, "APP_BASE_URL", f"{root}/V2")
    monkeypatch.setattr(api, "NATIVE_BASE_URL", f"{root}/API")
    yield fake
    await test_server.close()


@pytest.fixture
async def client(server: Server) -> AsyncGenerator[DolphinClient]:
    async with aiohttp.ClientSession() as session:
        yield DolphinClient(session, "user@example.com", "pass word&=é")


async def test_requests_on_the_wire(server: Server, client: DolphinClient) -> None:
    server.answers.update(
        getAPIkey="  the-key\n",
        getDevices=[{"deviceName": "D1", "nickname": " Boiler "}, {"nickname": "x"}],
        getMainScreenData={"Power": "ON", "Temperature": 47},
        isEnergyMeter={"isEnergyMeter": "1"},
    )
    assert await client.login() == "the-key"
    devices = await client.get_devices()
    assert [(d.device_name, d.nickname) for d in devices] == [("D1", "Boiler")]
    assert await client.get_state_raw("D1") == {"Power": "ON", "Temperature": 47}
    assert await client.has_energy_meter("D1") is True
    await client.turn_on("D1", 50.0)
    await client.set_fixed_temperature("D1", 45.4)
    await client.turn_off("D1")
    await client.set_sabbath("D1", True)
    await client.set_sabbath("D1", False)
    await client.turn_off_fixed_temperature("D1")

    paths = [path for path, _, _ in server.requests]
    assert paths == [
        "/HA/V1/getAPIkey.php",
        "/HA/V1/getDevices.php",
        "/HA/V1/getMainScreenData.php",
        "/HA/V1/isEnergyMeter.php",
        "/HA/V1/turnOnManually.php",
        "/HA/V1/setFixedTemperature.php",
        "/HA/V1/turnOffManually.php",
        "/HA/V1/enableShabbat.php",
        "/HA/V1/disableShabbat.php",
        "/HA/V1/turnOffFixedTemperature.php",
    ]
    # Same encoding as version 1 of the integration.
    assert {kind for _, kind, _ in server.requests} == {
        "application/x-www-form-urlencoded"
    }
    assert server.requests[0][2] == {
        "email": "user@example.com",
        "password": "pass word&=é",
    }
    assert server.requests[4][2] == {
        "deviceName": "D1",
        "temperature": "50",
        "email": "user@example.com",
        "API_Key": "the-key",
    }
    assert server.requests[5][2]["temperature"] == "45"


async def test_app_api_on_the_wire(server: Server, client: DolphinClient) -> None:
    server.answers.update(
        getSecretKey={"access_token": "app-token"},
        getAmountOfShowers={"totalShowers": "2"},
    )
    count = await client.get_showers_count(
        "D1", datetime(2026, 12, 17), datetime(2026, 12, 18)
    )
    assert count == 2
    (login_path, login_kind, login), (path, kind, fields) = server.requests
    assert (login_path, path) == ("/V2/getSecretKey.php", "/V2/getAmountOfShowers.php")
    # The mobile app API takes multipart forms, as the Homebridge plugin sends.
    assert login_kind == kind == "multipart/form-data"
    assert login == {"email": "user@example.com", "password": "pass word&=é"}
    assert fields == {
        "deviceName": "D1",
        "startDateTime": "2026-12-17T00:00:00.000Z",
        "endDateTime": "2026-12-18T00:00:00.000Z",
        "email": "user@example.com",
        "secretKey": "app-token",
    }


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ("failed", DolphinAuthError),
        ("", DolphinAuthError),
        (403, DolphinAuthError),
        (500, DolphinResponseError),
        ("<html>login page</html>", DolphinResponseError),
        ('{"Error": "wrong password"}', DolphinAuthError),
    ],
)
async def test_login_failures(
    server: Server, client: DolphinClient, answer: Any, error: type[Exception]
) -> None:
    server.answers["getAPIkey"] = answer
    with pytest.raises(error):
        await client.login()


async def test_unreachable_server(socket_enabled: None, monkeypatch: Any) -> None:
    monkeypatch.setattr(api, "BASE_URL", "http://127.0.0.1:9/HA/V1")
    async with aiohttp.ClientSession() as session:
        with pytest.raises(DolphinConnectionError):
            await DolphinClient(session, "a@b.c", "x").login()


async def test_errors_never_contain_credentials(
    server: Server, client: DolphinClient
) -> None:
    server.answers.update(getAPIkey="the-key", getDevices=500)
    await client.login()
    with pytest.raises(DolphinResponseError) as err:
        await client.get_devices()
    assert "the-key" not in str(err.value)
    assert "pass word" not in str(err.value)


@pytest.fixture
async def app_client(server: Server) -> AsyncGenerator[DolphinAppClient]:
    async with aiohttp.ClientSession() as session:
        yield DolphinAppClient(session, "user@example.com", "pass word&=é")


async def test_schedules_on_the_wire(
    server: Server, app_client: DolphinAppClient
) -> None:
    done = {"Success": "done"}
    server.answers.update(
        login={"sessionToken": " token-1 "},
        getTimers=[{"ID": "1", "time": "06:30:00", "isActive": "1"}, "junk"],
        getFixedTemperatureTimers=[],
        getSettings={"isFixedTemperatureEnabled": "1"},
        setTimer=done,
        enableFixedTemperatureTimer=done,
        deleteTimer={"success": "DONE"},
    )
    assert [s.id for s in await app_client.get_schedules("D1")] == ["1"]
    assert await app_client.get_fixed_schedules("D1") == []
    assert await app_client.get_fixed_schedule_mode("D1") is True
    await app_client.save_schedule(
        "D1", time="7:05", days=["tue", "Sun"], quantity=2, label=" בוקר "
    )
    await app_client.set_fixed_schedule_active("31", True)
    await app_client.delete_schedule("1")

    assert [path for path, _, _ in server.requests] == [
        "/API/login.php",
        "/API/getTimers.php",
        "/API/getFixedTemperatureTimers.php",
        "/API/getSettings.php",
        "/API/setTimer.php",
        "/API/enableFixedTemperatureTimer.php",
        "/API/deleteTimer.php",
    ]
    assert {kind for _, kind, _ in server.requests} == {
        "application/x-www-form-urlencoded"
    }
    assert server.requests[0][2] == {
        "email": "user@example.com",
        "password": "pass word&=é",
        "language": "english",
        "platform": "ios",
    }
    assert server.requests[1][2] == {"deviceName": "D1", "accessToken": "token-1"}
    assert server.requests[3][2] == {
        "deviceName": "D1",
        "email": "user@example.com",
        "accessToken": "token-1",
    }
    assert server.requests[4][2] == {
        "deviceName": "D1",
        "email": "user@example.com",
        "day": "Sun,Tue",
        "isOnce": "0",
        "label": "בוקר",
        "quantity": "2",
        "time": "07:05:00",
        "accessToken": "token-1",
    }
    assert server.requests[5][2] == {
        "ID": "31",
        "appVersion": "3.6",
        "accessToken": "token-1",
    }
    assert server.requests[6][2] == {"ID": "1", "accessToken": "token-1"}


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ({"Error": "Authentication failure"}, DolphinAuthError),
        ({"sessionToken": ""}, DolphinAuthError),
        ({"sessionToken": 5}, DolphinAuthError),
        (["sessionToken"], DolphinAuthError),
        (401, DolphinAuthError),
        (500, DolphinResponseError),
        ("<html>", DolphinResponseError),
    ],
)
async def test_app_login_failures(
    server: Server, app_client: DolphinAppClient, answer: Any, error: type[Exception]
) -> None:
    server.answers["login"] = answer
    with pytest.raises(error):
        await app_client.get_schedules("D1")
    # One attempt, never a loop of logins.
    assert [path for path, _, _ in server.requests] == ["/API/login.php"]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ({"Error": "cell_timeout"}, api.DolphinOfflineError),
        ({"error": "No such timer"}, DolphinResponseError),
        ({"Success": "failed"}, DolphinResponseError),
        ({}, DolphinResponseError),
        ([], DolphinResponseError),
        ("done", DolphinResponseError),
    ],
)
async def test_app_command_must_be_confirmed(
    server: Server, app_client: DolphinAppClient, answer: Any, error: type[Exception]
) -> None:
    server.answers.update(login={"sessionToken": "t"}, disableTimer=answer)
    with pytest.raises(error):
        await app_client.set_schedule_active("1", False)


async def test_app_settings_without_the_mode(
    server: Server, app_client: DolphinAppClient
) -> None:
    server.answers.update(login={"sessionToken": "t"}, getSettings={"other": 1})
    assert await app_client.get_fixed_schedule_mode("D1") is None
