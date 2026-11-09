"""Un disco ilegible no debe impedir que el servidor reciba su aviso crítico."""
from unittest.mock import Mock

from psycode_agent.control import WebSocketControl


def control():
    result = WebSocketControl.__new__(WebSocketControl)
    result._request = Mock(return_value={"status_persisted": True})
    return result


def test_unknown_autonomy_omits_optional_field_and_preserves_disk_warning():
    instance = control()
    instance.status(remaining_seconds=None, free_bytes=0, operational_code="DISK_LOW", smile_last_sync=None)
    instance._request.assert_called_once_with("status", {
        "free_bytes": 0, "operational_code": "DISK_LOW", "smile_last_sync": None,
    }, "state")


def test_zero_autonomy_is_reported_as_zero():
    instance = control()
    instance.status(remaining_seconds=0, operational_code="STORAGE_CRITICAL")
    assert instance._request.call_args.args[1]["remaining_seconds"] == 0


def test_legacy_status_without_autonomy_remains_compatible():
    instance = control()
    instance.status(pending=1)
    instance._request.assert_called_once_with("status", {"pending": 1}, "state")
