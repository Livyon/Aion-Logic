"""Unit tests voor AionLogicApiClient (Edge naar Cloud Gateway)."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from custom_components.aion_logic.api import (
    AionLogicApiClient,
    ApiAuthError,
    ApiConnectionError,
    ApiTimeoutError,
)


def _mock_session(status=200, json_data=None, json_exc=None, post_exc=None):
    """Bouwt een mock aiohttp.ClientSession voor geïsoleerde API tests."""
    session = MagicMock()
    if post_exc is not None:
        session.post.side_effect = post_exc
        return session

    response = AsyncMock()
    response.status = status
    if json_exc is not None:
        response.json.side_effect = json_exc
    else:
        response.json.return_value = json_data if json_data is not None else {}

    cm = AsyncMock()
    cm.__aenter__.return_value = response
    cm.__aexit__.return_value = False
    session.post.return_value = cm
    return session


async def test_activate_license_valid():
    """Test succesvolle licentieactivatie."""
    session = _mock_session(status=200, json_data={"valid": True, "message": "Actief"})
    client = AionLogicApiClient("CODE-123", session)

    res = await client.activate_license()
    assert res == {"valid": True, "message": "Actief"}


async def test_activate_license_invalid_raises_auth_error():
    """Test afwijzing van een ongeldige licentie."""
    session = _mock_session(status=200, json_data={"valid": False, "message": "Ongeldig"})
    client = AionLogicApiClient("BAD-CODE", session)

    with pytest.raises(ApiAuthError):
        await client.activate_license()

async def test_activate_license_network_and_timeout_raise_connection_error():
    """Test ClientError en TimeoutError tijdens licentieactivatie."""
    client_net = AionLogicApiClient(
        "CODE-123", _mock_session(post_exc=aiohttp.ClientError("dns error"))
    )
    with pytest.raises(ApiConnectionError):
        await client_net.activate_license()

    client_timeout = AionLogicApiClient(
        "CODE-123", _mock_session(post_exc=asyncio.TimeoutError())
    )
    with pytest.raises(ApiConnectionError):
        await client_timeout.activate_license()


async def test_activate_license_server_error_raises_connection_error():
    """Test HTTP 500 tijdens licentieactivatie."""
    session = _mock_session(status=500)
    client = AionLogicApiClient("CODE-123", session)

    with pytest.raises(ApiConnectionError):
        await client.activate_license()


async def test_make_request_handles_gateway_errors():
    """Test 403, ongeldige JSON, timeout en netwerkfouten op Gateway endpoints."""
    client_403 = AionLogicApiClient("CODE-123", _mock_session(status=403))
    with pytest.raises(ApiAuthError):
        await client_403.trigger_main_logic({"test": 1})

    client_html = AionLogicApiClient(
        "CODE-123", _mock_session(status=200, json_exc=ValueError("HTML response"))
    )
    with pytest.raises(ApiConnectionError):
        await client_html.trigger_main_logic({"test": 1})

    client_timeout = AionLogicApiClient(
        "CODE-123", _mock_session(post_exc=asyncio.TimeoutError())
    )
    with pytest.raises(ApiTimeoutError):
        await client_timeout.trigger_proactive_start({"test": 1})

    client_net = AionLogicApiClient(
        "CODE-123", _mock_session(post_exc=aiohttp.ClientError("unreachable"))
    )
    with pytest.raises(ApiConnectionError):
        await client_net.build_dashboard({"test": 1})


async def test_validate_connection_statuses():
    """Test de vier mogelijke statusuitkomsten van validate_connection."""
    assert await AionLogicApiClient(
        "C", _mock_session(status=200, json_data={"ok": True})
    ).validate_connection() == "valid"

    assert await AionLogicApiClient(
        "C", _mock_session(status=403)
    ).validate_connection() == "invalid_auth"

    assert await AionLogicApiClient(
        "C", _mock_session(post_exc=asyncio.TimeoutError())
    ).validate_connection() == "timeout"

    assert await AionLogicApiClient(
        "C", _mock_session(status=502)
    ).validate_connection() == "cannot_connect"
