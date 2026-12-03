"""Standalone offline unit tests for `tools/exchange_trace_fixture.py`.

Run with: python -m unittest discover -s tools -p test_exchange_trace_fixture.py -v
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

TOOLS_DIR = Path(__file__).parent.resolve()
REPO_ROOT = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))
import exchange_trace_fixture


def _load_capture_options() -> object:
    """Load `capture_options.py` directly without triggering integration HA imports."""
    module_path = REPO_ROOT / "custom_components" / "uplus_reborn" / "capture_options.py"
    spec = importlib.util.spec_from_file_location("uplus_reborn_capture_options", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakePeer:
    def __init__(self, device_id: str) -> None:
        self.device_id = device_id


class _FakeWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.drains = 0

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    async def drain(self) -> None:
        self.drains += 1


class _FakeTrace:
    def __init__(self, payload: dict[str, object], raw_buffers: list[bytes]) -> None:
        self._payload = payload
        self._raw_buffers = raw_buffers

    def export(self) -> dict[str, object]:
        return self._payload


class ExchangeTraceFixtureOfflineTests(unittest.TestCase):
    def test_limits_and_low_raw_budget_match_capture_options(self) -> None:
        capture_options = _load_capture_options()
        defaults = capture_options.DEFAULT_CAPTURE_PREFERENCES
        self.assertEqual(
            exchange_trace_fixture.LIMITS,
            {
                "operations": defaults.operations,
                "events": defaults.events,
                "raw_bytes": defaults.raw_bytes,
            },
        )
        low_raw = next(
            case
            for case in exchange_trace_fixture._LONG_HISTORY_CASES
            if case[0] == "6_low_raw"
        )
        _, hours, _, operations, events, raw_bytes = low_raw
        prefs = capture_options.CapturePreferences(
            operations=operations,
            events=events,
            raw_bytes=raw_bytes,
            duration=hours * 3600,
        )
        depth = capture_options.estimated_trace_depth(prefs, 15)
        self.assertEqual(depth, 21720)
        self.assertGreaterEqual(depth, hours * 3600)

    def test_long_history_writers_and_extra_report_counts(self) -> None:
        fixture = exchange_trace_fixture.ExchangeTraceFixture(
            None, None, _FakePeer("020000000001"), {}
        )
        expected_counts = {
            "4": 960 // 37,
            "6": 1440 // 37,
            "6_low_raw": 1440,
        }
        for name, _hours, polls, *_ in exchange_trace_fixture._LONG_HISTORY_CASES:
            writers = [
                fixture._long_history_writer(name, ordinal)
                for ordinal in range(1, polls + 1)
            ]
            active = [writer for writer in writers if writer is not None]
            self.assertEqual(len(active), expected_counts[name])
            target = fixture._extra_reports_reply if name == "6_low_raw" else fixture._reply
            self.assertTrue(all(writer == target for writer in active))

    def test_unmatched_envelope_only_rewrites_sequence_zero(self) -> None:
        payload = b"\x01\x02\x03\x04"
        source = b"src".ljust(32, b"\x00")
        device = b"020000000001".ljust(32, b"\x00")
        seq0 = (
            exchange_trace_fixture.HEADER.pack(0xFFFF0000, 0, source, device, 0, len(payload))
            + payload
        )
        rewritten = exchange_trace_fixture.ExchangeTraceFixture._unmatched_envelope(seq0)
        self.assertIsNotNone(rewritten)
        assert rewritten is not None
        magic, status, got_source, got_device, sequence, size = (
            exchange_trace_fixture.HEADER.unpack(
                rewritten[: exchange_trace_fixture.HEADER.size]
            )
        )
        self.assertEqual(
            (magic, status, got_source, got_device, size),
            (0xFFFF0000, 0, source, device, len(payload)),
        )
        self.assertEqual(sequence, 0xFFFFFFFF)
        self.assertEqual(rewritten[exchange_trace_fixture.HEADER.size :], payload)

        seq1 = (
            exchange_trace_fixture.HEADER.pack(0xFFFF0000, 0, source, device, 1, len(payload))
            + payload
        )
        self.assertIsNone(exchange_trace_fixture.ExchangeTraceFixture._unmatched_envelope(seq1))

    def test_extra_reports_reply_prepends_three_unmatched_frames_on_seq0(self) -> None:
        fixture = exchange_trace_fixture.ExchangeTraceFixture(
            None, None, _FakePeer("020000000001"), {}
        )
        payload = b"test"
        source = b"src".ljust(32, b"\x00")
        device = b"020000000001".ljust(32, b"\x00")
        seq0 = (
            exchange_trace_fixture.HEADER.pack(0xFFFF0000, 0, source, device, 0, len(payload))
            + payload
        )
        unmatched = fixture._unmatched_envelope(seq0)
        assert unmatched is not None

        writer0 = _FakeWriter()
        asyncio.run(fixture._extra_reports_reply(writer0, b"req", seq0))
        self.assertEqual(writer0.drains, 1)
        self.assertEqual(b"".join(writer0.chunks), unmatched * 3 + seq0)
        self.assertEqual(len(b"".join(writer0.chunks)), 4 * len(seq0))

        seq1 = (
            exchange_trace_fixture.HEADER.pack(0xFFFF0000, 0, source, device, 1, len(payload))
            + payload
        )
        writer1 = _FakeWriter()
        asyncio.run(fixture._extra_reports_reply(writer1, b"req", seq1))
        self.assertEqual(writer1.drains, 1)
        self.assertEqual(b"".join(writer1.chunks), seq1)

    def test_store_measurement_counts_retained_omitted_and_partial(self) -> None:
        payload = {
            "retained": {"operations": 2, "events": 5, "raw_bytes": 128},
            "omitted": {"operations": 1, "events": 3, "raw_bytes": 64, "metadata": 0},
            "operations": [
                {"partial": False, "data_hex": (b"x" * 64).hex()},
                {"partial": True, "data_hex": (b"y" * 64).hex()},
            ],
        }
        measured = exchange_trace_fixture.ExchangeTraceFixture._store_measurement(
            _FakeTrace(payload, [b"x" * 64, b"y" * 64])
        )
        self.assertEqual(measured["retained"], payload["retained"])
        self.assertEqual(measured["omitted"], payload["omitted"])
        self.assertEqual(measured["partial_operations"], 1)
        self.assertEqual(
            measured["json_metadata_and_framing_bytes"],
            measured["compact_json_bytes"] - 128 * 2,
        )
        self.assertGreater(measured["python_raw_object_bytes"], 128)
        self.assertGreater(
            measured["python_store_graph_bytes"], measured["python_raw_object_bytes"]
        )
        self.assertGreaterEqual(measured["additional_export_json_peak_bytes"], 0)

    def test_check_exchange_validates_wire_fragmentation_coalescing_and_alarms(self) -> None:
        tx_bytes = b"\xaa\xbb\xcc\xdd"
        rx_first = b"\x01\x02\x03\x04"
        rx_second = bytes(range(10, 22))
        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(
                data=SimpleNamespace(
                    upper=SimpleNamespace(phase="standby"),
                    lower=SimpleNamespace(phase="standby"),
                    alarms=object(),
                )
            )
        )
        fixture = exchange_trace_fixture.ExchangeTraceFixture(
            None, entry, _FakePeer("020000000001"), {}
        )
        fixture.wire.append(
            {
                "tx": tx_bytes.hex(),
                "rx": (rx_first + rx_second).hex(),
                "state_frame_length": 10,
            }
        )
        base_events = [
            {
                "event": "raw",
                "direction": "tx",
                "stage": "write_submitted",
                "byte_length": len(tx_bytes),
                "retained_bytes": len(tx_bytes),
                "omitted_bytes": 0,
                "data_hex": tx_bytes.hex(),
            },
            {
                "event": "raw",
                "direction": "rx",
                "stage": "read",
                "byte_length": len(rx_first),
                "retained_bytes": len(rx_first),
                "omitted_bytes": 0,
                "data_hex": rx_first.hex(),
            },
            {
                "event": "raw",
                "direction": "rx",
                "stage": "read",
                "byte_length": len(rx_second),
                "retained_bytes": len(rx_second),
                "omitted_bytes": 0,
                "data_hex": rx_second.hex(),
            },
            {
                "event": "state_observed",
                "context": {"decision": "uncorrelated", "decoded_snapshot": {"power": True}},
            },
            {
                "event": "state_observed",
                "context": {"decision": "correlated", "decoded_snapshot": {"power": True}},
            },
        ]
        trace = {
            "capture_state": "recording",
            "operations": [
                {
                    "partial": False,
                    "result": {"outcome": "received"},
                    "events": [
                        *base_events,
                        {"event": "alarm_observed", "context": {"decision": "correlated"}},
                    ],
                }
            ],
        }
        fixture._check_exchange(trace)
        self.assertEqual(fixture.receipt["raw_exchange"]["status"], "passed")

        missing_alarm = {
            "capture_state": "recording",
            "operations": [
                {"partial": False, "result": {"outcome": "received"}, "events": base_events}
            ],
        }
        with self.assertRaisesRegex(RuntimeError, "0x74 alarm observation"):
            fixture._check_exchange(missing_alarm)


if __name__ == "__main__":
    unittest.main()
