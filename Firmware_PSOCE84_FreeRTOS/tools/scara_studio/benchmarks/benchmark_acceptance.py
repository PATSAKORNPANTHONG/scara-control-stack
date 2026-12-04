"""Offline P2 acceptance microbenchmark for editor and full history plot.

Run from the SCARA Studio project venv with ``QT_QPA_PLATFORM=offscreen``.
This measures local Qt/model work only; it does not open Modbus sockets or
represent live telemetry/network timing.
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import sys
import time
from dataclasses import replace
from importlib.resources import files

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import PySide6  # noqa: E402
from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from scara_studio.compiler import compile_project  # noqa: E402
from scara_studio.domain import validate_project  # noqa: E402
from scara_studio.legacy_telemetry import (  # noqa: E402
    LEGACY_STATUS_MAGIC,
    LEGACY_STATUS_WORDS,
    decode_legacy_telemetry,
)
from scara_studio.ui.legacy_telemetry_view import (
    TREND_SAMPLE_CAPACITY,
    TelemetryTrendPlot,
)  # noqa: E402
from scara_studio.ui.sequence_editor import SequenceEditor  # noqa: E402


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * percentile)))
    return ordered[index]


def _synthetic_program() -> dict:
    example = json.loads(
        files("scara_studio.data").joinpath("example.simulation.json").read_text(encoding="utf-8")
    )
    # 97 ordinary source cards + one Repeat card + two nested cards = 100.
    # The Repeat expands to 158 steps, yielding 255 instructions + END = 256.
    blocks = [
        {"id": f"bench_wait_{index:03d}", "type": "wait_time", "duration_ms": 1}
        for index in range(97)
    ]
    blocks.append({
        "id": "bench_repeat",
        "type": "repeat",
        "count": 79,
        "children": [
            {"id": "bench_repeat_a", "type": "wait_time", "duration_ms": 1},
            {"id": "bench_repeat_b", "type": "wait_time", "duration_ms": 1},
        ],
    })
    example["blocks"] = blocks
    return example


def run() -> dict:
    app = QApplication.instance() or QApplication(["scara-studio-acceptance-benchmark"])
    document = validate_project(_synthetic_program())

    started = time.perf_counter()
    compiled = compile_project(document)
    compile_ms = (time.perf_counter() - started) * 1000
    if compiled.instruction_count != 256:
        raise RuntimeError(f"Expected 256 compiled instructions, got {compiled.instruction_count}")

    started = time.perf_counter()
    editor = SequenceEditor(document.copy_data())
    editor.resize(1280, 760)
    editor.show()
    app.processEvents()
    editor_build_ms = (time.perf_counter() - started) * 1000
    if len(editor._items_by_id) != 100:
        raise RuntimeError(f"Expected 100 source cards, got {len(editor._items_by_id)}")

    node_ids = list(editor._items_by_id)
    selection_ms: list[float] = []
    highlight_ms: list[float] = []
    for index in range(80):
        node_id = node_ids[(index * 37) % len(node_ids)]
        started = time.perf_counter()
        editor.tree.setCurrentItem(editor._items_by_id[node_id])
        app.processEvents()
        selection_ms.append((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        editor.set_active_node(node_id, occurrence=index % 5)
        app.processEvents()
        highlight_ms.append((time.perf_counter() - started) * 1000)

    words = [0] * LEGACY_STATUS_WORDS
    words[0:10] = [LEGACY_STATUS_MAGIC, 2, 1, 0, 3, 0, 7, 0, 1, 0]
    words[22:25] = [60, 60, 60]
    words[92] = 0x0005  # valid + calibrated
    words[95] = 0x0008  # INA conversion-ready
    words[106] = 50
    words[109] = 5
    words[57:59] = [0, 12345]
    snapshot = decode_legacy_telemetry(words, received_monotonic_s=0.0)
    plot = TelemetryTrendPlot()
    plot.resize(QSize(1100, 700))
    plot.show()
    app.processEvents()

    started = time.perf_counter()
    for index in range(TREND_SAMPLE_CAPACITY):
        plot.add_snapshot(replace(snapshot, received_monotonic_s=index / 25.0))
    ingest_ms = (time.perf_counter() - started) * 1000
    app.processEvents()
    image = QImage(plot.size(), QImage.Format.Format_ARGB32_Premultiplied)
    started = time.perf_counter()
    plot.render(image)
    app.processEvents()
    paint_ms = (time.perf_counter() - started) * 1000

    measured_max_stall_ms = max(max(selection_ms), max(highlight_ms), paint_ms)
    result = {
        "status": "PASS" if measured_max_stall_ms < 200 else "REVIEW",
        "scope": "offline Qt/model benchmark; no network or device access",
        "machine": {
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "pyside6": PySide6.__version__,
            "cpu": os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or "unavailable in sandbox",
        },
        "limits": {
            "source_cards": len(editor._items_by_id),
            "compiled_instructions_including_end": compiled.instruction_count,
            "trend_capacity_samples": TREND_SAMPLE_CAPACITY,
            "trend_history_seconds_at_25_hz": TREND_SAMPLE_CAPACITY / 25,
        },
        "timing_ms": {
            "compile_256_instructions": round(compile_ms, 3),
            "editor_build_100_cards": round(editor_build_ms, 3),
            "selection_p50": round(statistics.median(selection_ms), 3),
            "selection_p95": round(_percentile(selection_ms, 0.95), 3),
            "selection_max": round(max(selection_ms), 3),
            "source_highlight_p95": round(_percentile(highlight_ms, 0.95), 3),
            "source_highlight_max": round(max(highlight_ms), 3),
            "ingest_3000_trend_samples": round(ingest_ms, 3),
            "render_3000_sample_trend_plot": round(paint_ms, 3),
        },
        "measured_max_ui_stall_ms": round(measured_max_stall_ms, 3),
        "ui_stall_threshold_ms": 200,
    }
    editor.close()
    plot.close()
    return result


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
