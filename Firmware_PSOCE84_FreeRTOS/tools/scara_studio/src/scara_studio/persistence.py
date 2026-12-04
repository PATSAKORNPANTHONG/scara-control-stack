"""Portable project loading and atomic save service."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .domain import (
    ProgramDocument,
    ProgramValidationError,
    parse_project_bytes,
    validate_project,
)

PROJECT_SUFFIX = ".scara.json"


def load_project(path: str | Path, *, for_live: bool = False) -> ProgramDocument:
    project_path = Path(path)
    try:
        raw = project_path.read_bytes()
    except OSError as exc:
        raise ProgramValidationError(f"Could not read project {project_path}: {exc}") from exc
    return validate_project(parse_project_bytes(raw), for_live=for_live)


def save_project(path: str | Path, data: dict, *, for_live: bool = False) -> ProgramDocument:
    project_path = Path(path)
    validated = validate_project(data, for_live=for_live)
    project_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(validated.data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{project_path.name}.", suffix=".tmp", dir=project_path.parent, delete=False) as stream:
            temp_name = stream.name
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, project_path)
    except OSError as exc:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
        raise ProgramValidationError(f"Could not save project {project_path}: {exc}") from exc
    return validated
