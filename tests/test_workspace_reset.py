import asyncio
from asyncio.proactor_events import _ProactorBasePipeTransport
from types import TracebackType
from unittest.mock import Mock

from core.workspace_http import _reset_handler


def test_shutdown_reset_finishes_transport_cleanup():
    loop, sock, protocol, server = Mock(), Mock(), Mock(), Mock()
    transport = _ProactorBasePipeTransport(loop, sock, protocol, server=server)
    transport.close()
    reset = ConnectionResetError('peer reset')
    reset.winerror = 10054
    sock.shutdown.side_effect = reset
    try:
        transport._call_connection_lost(None)
    except ConnectionResetError as exc:
        # Native socket.shutdown has no Python frames. Remove the Mock frames.
        tb = exc.__traceback__.tb_next
        exc.__traceback__ = TracebackType(None, tb.tb_frame, tb.tb_lasti, tb.tb_lineno)
        _reset_handler(None)(loop, {'exception': exc})
    sock.close.assert_called_once()
    server._detach.assert_called_once_with(transport)
    loop.default_exception_handler.assert_not_called()
    transport._call_connection_lost(None)
    protocol.connection_lost.assert_called_once_with(None)


def test_unrelated_reset_keeps_previous_handler():
    loop, previous = Mock(), Mock()
    try:
        reset = ConnectionResetError('reset during request')
        reset.winerror = 10054
        raise reset
    except ConnectionResetError as exc:
        context = {'exception': exc}
        _reset_handler(previous)(loop, context)
        previous.assert_called_once_with(loop, context)
        _reset_handler(None)(loop, context)
        loop.default_exception_handler.assert_called_once_with(context)
