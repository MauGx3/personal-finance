"""
Tests for the WebSocket price streaming functionality.
"""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import pytest

from personal_finance.realtime.services import PricePoint, RealtimeService
from personal_finance.realtime.ws import (
    ASGIWebSocketApp,
    WebSocketPriceEndpoint,
)


@pytest.mark.asyncio
class TestWebSocketPriceEndpoint:
    """Test the WebSocket price endpoint."""

    async def test_endpoint_initialization(self):
        """Test endpoint initialization."""
        endpoint = WebSocketPriceEndpoint()

        assert len(endpoint.connections) == 0
        assert len(endpoint.connection_subscriptions) == 0
        assert len(endpoint.connection_callbacks) == 0

    async def test_send_message(self):
        """Test sending messages to WebSocket."""
        endpoint = WebSocketPriceEndpoint()

        # Mock WebSocket
        mock_websocket = AsyncMock()

        message = {"type": "test", "data": "hello"}
        await endpoint._send_message(mock_websocket, message)

        mock_websocket.send.assert_called_once_with(json.dumps(message))

    async def test_send_error(self):
        """Test sending error messages."""
        endpoint = WebSocketPriceEndpoint()
        mock_websocket = AsyncMock()

        await endpoint._send_error(mock_websocket, "Test error")

        expected_message = {"type": "error", "error": "Test error"}
        mock_websocket.send.assert_called_once_with(
            json.dumps(expected_message)
        )

    async def test_handle_ping_message(self):
        """Test handling ping messages."""
        endpoint = WebSocketPriceEndpoint()
        mock_websocket = AsyncMock()

        ping_message = json.dumps(
            {"type": "ping", "data": {"timestamp": "2024-01-01T00:00:00"}}
        )

        await endpoint._handle_message(
            "test_conn", mock_websocket, ping_message
        )

        # Should respond with pong
        pong_message = {"type": "pong", "timestamp": "2024-01-01T00:00:00"}
        mock_websocket.send.assert_called_with(json.dumps(pong_message))

    async def test_handle_invalid_json(self):
        """Test handling invalid JSON messages."""
        endpoint = WebSocketPriceEndpoint()
        mock_websocket = AsyncMock()

        invalid_json = "{ invalid json"
        await endpoint._handle_message(
            "test_conn", mock_websocket, invalid_json
        )

        error_message = {"type": "error", "error": "Invalid JSON format"}
        mock_websocket.send.assert_called_with(json.dumps(error_message))

    async def test_handle_unknown_message_type(self):
        """Test handling unknown message types."""
        endpoint = WebSocketPriceEndpoint()
        mock_websocket = AsyncMock()

        unknown_message = json.dumps({"type": "unknown_type", "data": {}})

        await endpoint._handle_message(
            "test_conn", mock_websocket, unknown_message
        )

        error_message = {
            "type": "error",
            "error": "Unknown message type: unknown_type",
        }
        mock_websocket.send.assert_called_with(json.dumps(error_message))

    async def test_send_price_update(self):
        """Test sending price updates."""
        endpoint = WebSocketPriceEndpoint()
        mock_websocket = AsyncMock()

        price_point = PricePoint(
            symbol="AAPL", price=Decimal("150.25"), change=Decimal("2.50")
        )

        await endpoint._send_price_update(mock_websocket, price_point)

        expected_message = {
            "type": "price_update",
            "data": price_point.to_dict(),
        }
        mock_websocket.send.assert_called_with(json.dumps(expected_message))

    async def test_cleanup_connection(self):
        """Test connection cleanup."""
        endpoint = WebSocketPriceEndpoint()

        # Setup connection
        connection_id = "test_conn"
        endpoint.connections[connection_id] = Mock()
        endpoint.connection_subscriptions[connection_id] = ["AAPL"]

        # Cleanup
        await endpoint._cleanup_connection(connection_id)

        assert connection_id not in endpoint.connections
        assert connection_id not in endpoint.connection_subscriptions


def _msg(message_type, symbols):
    """A client message in the ws.py wire format."""
    return json.dumps({"type": message_type, "data": {"symbols": symbols}})


def _sent_payloads(send_mock):
    """Decode every JSON payload sent through a websocket mock."""
    return [json.loads(call.args[0]) for call in send_mock.call_args_list]


def _asgi_payloads(send_mock):
    """Decode every JSON text frame sent through an ASGI send mock."""
    return [
        json.loads(call.args[0]["text"])
        for call in send_mock.call_args_list
        if call.args[0].get("type") == "websocket.send"
    ]


PRICE = PricePoint(symbol="AAPL", price=Decimal("150.25"))


def _with_hook(events, marker, hook):
    """Turn a list of ASGI events into an async side effect.

    When the marker is reached, the async hook runs and its return value is
    delivered instead, so a test can inspect state between two messages.
    """
    remaining = list(events)

    async def receive():
        event = remaining.pop(0)
        if event is marker:
            return await hook()
        return event

    return receive


@pytest.mark.asyncio
class TestEndpointCallbackManagement:
    """Issue #160: unsubscribe and disconnect remove realtime callbacks."""

    async def test_unsubscribe_removes_realtime_callback(self):
        """Unsubscribing removes the callback, so no more price updates arrive."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws = AsyncMock()
            endpoint.connections["c1"] = ws
            endpoint.connection_subscriptions["c1"] = []

            await endpoint._handle_message(
                "c1", ws, _msg("subscribe", ["AAPL"])
            )
            assert list(service.subscribers) == ["AAPL"]

            await endpoint._handle_message(
                "c1", ws, _msg("unsubscribe", ["AAPL"])
            )
            assert service.subscribers == {}
            assert "c1" not in endpoint.connection_callbacks
            assert _sent_payloads(ws.send)[-1]["type"] == "unsubscribed"

            ws.send.reset_mock()
            await service._notify_subscribers("AAPL", PRICE)
            assert ws.send.call_count == 0

    async def test_resubscribe_does_not_duplicate_delivery(self):
        """Subscribing twice to a symbol still delivers each update once."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws = AsyncMock()
            endpoint.connection_subscriptions["c1"] = []

            await endpoint._handle_message(
                "c1", ws, _msg("subscribe", ["AAPL"])
            )
            await endpoint._handle_message(
                "c1", ws, _msg("subscribe", ["AAPL"])
            )
            assert len(service.subscribers["AAPL"]) == 1
            assert endpoint.connection_subscriptions["c1"] == ["AAPL"]

            ws.send.reset_mock()
            await service._notify_subscribers("AAPL", PRICE)
            updates = [
                p
                for p in _sent_payloads(ws.send)
                if p["type"] == "price_update"
            ]
            assert len(updates) == 1

    async def test_cleanup_connection_unsubscribes(self):
        """Two connections: one unsubscribes, the other disconnects. No leak."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws1, ws2 = AsyncMock(), AsyncMock()
            for conn, ws in (("c1", ws1), ("c2", ws2)):
                endpoint.connections[conn] = ws
                endpoint.connection_subscriptions[conn] = []
                await endpoint._handle_message(
                    conn, ws, _msg("subscribe", ["AAPL", "MSFT"])
                )
            assert len(service.subscribers["AAPL"]) == 2

            await endpoint._handle_message(
                "c1", ws1, _msg("unsubscribe", ["AAPL", "MSFT"])
            )
            await endpoint._cleanup_connection("c2")

            assert service.subscribers == {}
            assert endpoint.connection_callbacks == {}
            assert "c2" not in endpoint.connections
            assert "c2" not in endpoint.connection_subscriptions

    async def test_unsubscribe_without_subscribe_is_noop_and_acks(self):
        """Unsubscribing what was never subscribed is acknowledged, not an error."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws = AsyncMock()
            endpoint.connection_subscriptions["c1"] = []

            await endpoint._handle_message(
                "c1", ws, _msg("unsubscribe", ["AAPL"])
            )
            await endpoint._handle_message(
                "ghost", ws, _msg("unsubscribe", ["AAPL"])
            )

            types = [p["type"] for p in _sent_payloads(ws.send)]
            assert types == ["unsubscribed", "unsubscribed"]
            assert service.subscribers == {}

    async def test_unsubscribe_case_insensitive_symbols(self):
        """Unsubscribe matches symbols regardless of case."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws = AsyncMock()
            endpoint.connection_subscriptions["c1"] = []

            await endpoint._handle_message(
                "c1", ws, _msg("subscribe", ["aapl"])
            )
            await endpoint._handle_message(
                "c1", ws, _msg("unsubscribe", ["AAPL"])
            )

            assert service.subscribers == {}
            assert endpoint.connection_subscriptions["c1"] == []

    async def test_subscribe_unknown_connection_does_not_raise(self):
        """A message before handle_connection registered the id is handled."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws = AsyncMock()

            await endpoint._handle_message(
                "new", ws, _msg("subscribe", ["AAPL"])
            )

            assert _sent_payloads(ws.send)[-1]["type"] == "subscribed"
            assert endpoint.connection_subscriptions["new"] == ["AAPL"]

    async def test_subscribe_with_only_blank_symbols_errors(self):
        """A subscribe with only blank symbols gets an error, not a subscription."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            endpoint = WebSocketPriceEndpoint()
            ws = AsyncMock()

            await endpoint._handle_message(
                "c1", ws, _msg("subscribe", ["  ", ""])
            )

            assert _sent_payloads(ws.send)[-1] == {
                "type": "error",
                "error": "No valid symbols provided for subscription",
            }
            assert service.subscribers == {}
            assert "c1" not in endpoint.connection_callbacks


@pytest.mark.asyncio
class TestASGIWebSocketApp:
    """Test the ASGI WebSocket application."""

    async def test_asgi_app_initialization(self):
        """Test ASGI app initialization."""
        app = ASGIWebSocketApp()
        assert app.endpoint is not None

    async def test_non_websocket_scope_rejected(self):
        """Test that non-WebSocket scopes are rejected."""
        app = ASGIWebSocketApp()

        scope = {"type": "http"}
        receive = AsyncMock()
        send = AsyncMock()

        await app(scope, receive, send)

        send.assert_called_with({"type": "websocket.close", "code": 4000})

    async def test_websocket_accept(self):
        """Test WebSocket connection acceptance."""
        app = ASGIWebSocketApp()

        scope = {"type": "websocket"}
        receive = AsyncMock()
        send = AsyncMock()

        # Mock receive to return disconnect immediately to end the loop
        receive.side_effect = [
            {"type": "websocket.connect"},
            {"type": "websocket.disconnect"},
        ]

        await app(scope, receive, send)

        # Should accept the connection
        calls = send.call_args_list
        assert any(call[0][0]["type"] == "websocket.accept" for call in calls)

    async def test_asgi_unsubscribe_message(self):
        """The ASGI path answers unsubscribe and removes the callback."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            app = ASGIWebSocketApp()
            receive, send = AsyncMock(), AsyncMock()
            seen = {}

            async def snapshot_then_unsubscribe():
                seen["after_subscribe"] = dict(service.subscribers)
                return {
                    "type": "websocket.receive",
                    "text": _msg("unsubscribe", ["aapl"]),
                }

            marker = object()
            receive.side_effect = _with_hook(
                [
                    {"type": "websocket.connect"},
                    {
                        "type": "websocket.receive",
                        "text": _msg("subscribe", ["AAPL"]),
                    },
                    marker,
                    {"type": "websocket.disconnect"},
                ],
                marker,
                snapshot_then_unsubscribe,
            )

            await app({"type": "websocket"}, receive, send)

            assert list(seen["after_subscribe"]) == ["AAPL"]
            assert service.subscribers == {}
            types = [p["type"] for p in _asgi_payloads(send)]
            assert types == ["subscribed", "unsubscribed"]
            assert app.connection_callbacks == {}

    async def test_asgi_cleanup_unsubscribes(self):
        """Disconnecting without unsubscribing still removes the callback."""
        service = RealtimeService(mode="polling")
        with patch("personal_finance.realtime.ws.realtime_service", service):
            app = ASGIWebSocketApp()
            receive, send = AsyncMock(), AsyncMock()
            receive.side_effect = [
                {"type": "websocket.connect"},
                {
                    "type": "websocket.receive",
                    "text": _msg("subscribe", ["AAPL", "MSFT"]),
                },
                {"type": "websocket.disconnect"},
            ]

            await app({"type": "websocket"}, receive, send)

            assert service.subscribers == {}
            assert app.connection_callbacks == {}
            assert app.connection_subscriptions == {}


class TestWebSocketIntegration:
    """Integration tests for WebSocket functionality."""

    def test_websocket_imports(self):
        """Test that WebSocket modules can be imported."""
        # Test that the module imports work even if websockets is not available
        from personal_finance.realtime.ws import (
            ASGIWebSocketApp,
            WebSocketPriceEndpoint,
            asgi_app,
            websocket_endpoint,
        )

        assert WebSocketPriceEndpoint is not None
        assert ASGIWebSocketApp is not None
        assert websocket_endpoint is not None
        assert asgi_app is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
