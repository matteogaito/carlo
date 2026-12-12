import json
from time import time_ns

from carlo.test_reports import _save_xcode_screenshots, read_report, snapshot_project_report


def test_xcode_checkpoint_images_are_named_and_ordered(tmp_path):
    staging = tmp_path / "export"
    staging.mkdir()
    report = tmp_path / "validation.report"
    report.mkdir()
    # Xcode can supply an attachment name without a file extension.
    for name in ("before", "after"):
        (staging / name).write_bytes(b"\x89PNG\r\n\x1a\n" + b"image")
    (staging / "activity.txt").write_text("not a screenshot")
    manifest = staging / "manifest.json"
    manifest.write_text(json.dumps([{
        "testIdentifier": "UITests/testRetry()",
        "attachments": [
            {"exportedFileName": "after", "suggestedHumanReadableName": "After retry", "timestamp": 20},
            {"exportedFileName": "before", "suggestedHumanReadableName": "Before retry", "timestamp": 10},
            {"exportedFileName": "activity.txt", "suggestedHumanReadableName": "Activity"},
        ],
    }]))
    _save_xcode_screenshots(manifest, report / "xcode-result")
    assert read_report(report)["screenshots"] == [
        {"name": "Before retry", "file": "xcode-result/1.png", "test": "UITests/testRetry()"},
        {"name": "After retry", "file": "xcode-result/2.png", "test": "UITests/testRetry()"},
    ]


def test_project_report_keeps_only_files_written_by_that_run(tmp_path):
    source = tmp_path / ".artifacts" / "xcode" / "report"
    source.mkdir(parents=True)
    png = b"\x89PNG\r\n\x1a\n" + b"image"
    (source / "before-this-run.png").write_bytes(png)
    first_report = tmp_path / "run1.report"
    second_report = tmp_path / "run2.report"
    first_report.mkdir()
    second_report.mkdir()
    started = time_ns()
    (source / "checkpoint.png").write_bytes(png + b"one")
    (source / "linked.png").symlink_to(source / "checkpoint.png")
    snapshot_project_report(tmp_path, first_report, started, time_ns())
    started = time_ns()
    (source / "checkpoint.png").write_bytes(png + b"two")
    snapshot_project_report(tmp_path, second_report, started, time_ns())
    assert read_report(first_report)["screenshots"] == [
        {"name": "checkpoint", "file": "project/checkpoint.png", "test": None},
    ]
    assert (first_report / "project" / "checkpoint.png").read_bytes() == png + b"one"
    assert (second_report / "project" / "checkpoint.png").read_bytes() == png + b"two"
