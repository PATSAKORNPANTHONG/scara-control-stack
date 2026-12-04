"""Fail-closed, acknowledgement-driven program upload workflow.

This module prepares one request at a time and never opens a transport.  The
caller must explicitly send each request and pass back its matching result.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from .compiler import CompileResult, compile_project
from .domain import ProgramValidationError, validate_project
from .protocol import (
    CAP_COHERENT_SNAPSHOT,
    CAP_SEQUENCER,
    CAP_VERIFIED_BINDING,
    CHUNK_WORDS,
    ControlRequest,
    ControlResult,
    Operation,
    UploadChunk,
    make_upload_chunks,
    missing_capabilities,
)


class UploadRejected(RuntimeError):
    """PLC rejected or could not verify a program upload stage."""


class UploadState(Enum):
    READY = "ready"
    WAIT_BEGIN = "wait_begin"
    WAIT_CHUNK = "wait_chunk"
    WAIT_COMMIT = "wait_commit"
    BETWEEN_REQUESTS = "between_requests"
    COMPLETE = "complete"


@dataclass(frozen=True)
class PreparedUpload:
    compiled: CompileResult
    chunks: tuple[UploadChunk, ...]
    upload_id: int


class ProgramUploader:
    """Builds one immutable request per matching PLC acknowledgement."""

    def __init__(self, session_id: int, boot_id: int, last_request_id: int,
                 last_commit_token: int, capabilities: int, max_instructions: int,
                 instruction_words: int, max_chunk_words: int,
                 calibration_fingerprint: int, tool_fingerprint: int) -> None:
        if not 1 <= session_id <= 0xFFFF_FFFF or not 1 <= boot_id <= 0xFFFF_FFFF:
            raise ValueError("A live session requires nonzero session and boot IDs")
        if not 0 <= last_request_id <= 0xFFFF_FFFF or not 0 <= last_commit_token <= 0xFFFF:
            raise ValueError("Last request ID/token out of range")
        self.session_id = session_id
        self.boot_id = boot_id
        self.capabilities = capabilities
        self.max_instructions = max_instructions
        self.instruction_words = instruction_words
        self.max_chunk_words = max_chunk_words
        self.calibration_fingerprint = calibration_fingerprint
        self.tool_fingerprint = tool_fingerprint
        self._request_id = last_request_id
        self._commit_token = last_commit_token
        self.state = UploadState.READY
        self.prepared: PreparedUpload | None = None
        self.pending_request: ControlRequest | None = None
        self._next_chunk = 0

    @property
    def last_request_id(self) -> int:
        return self._request_id

    @property
    def last_commit_token(self) -> int:
        return self._commit_token

    def _new_request(self, operation: Operation, **fields: Any) -> ControlRequest:
        if self._request_id >= 0xFFFF_FFFF or self._commit_token >= 0xFFFF:
            raise UploadRejected("Renew the session before request/token rollover")
        self._request_id += 1
        self._commit_token += 1
        return ControlRequest(operation, self._request_id, session_id=self.session_id,
                              boot_id=self.boot_id, commit_token=self._commit_token, **fields)

    def start(self, document_data: dict[str, Any], upload_id: int) -> ControlRequest:
        if self.state != UploadState.READY:
            raise RuntimeError("Uploader has already started")
        if not 1 <= upload_id <= 0xFFFF_FFFF:
            raise ValueError("upload_id must be a nonzero U32")
        document = validate_project(document_data, for_live=True)
        binding = document.data["machine_binding"]
        expected_calibration = int(binding["calibration_fingerprint"], 16)
        expected_tools = int(binding["tool_fingerprint"], 16)
        if expected_calibration != self.calibration_fingerprint:
            raise ProgramValidationError("PLC calibration fingerprint does not match this program")
        if expected_tools != self.tool_fingerprint:
            raise ProgramValidationError("PLC tool fingerprint does not match this program")
        compiled = compile_project(document, for_live=True)
        if compiled.instruction_count > self.max_instructions:
            raise ProgramValidationError("Program exceeds PLC instruction capacity")
        if self.instruction_words != 24 or self.max_chunk_words != CHUNK_WORDS:
            raise ProgramValidationError("PLC image/chunk format is incompatible")
        required = CAP_SEQUENCER | CAP_VERIFIED_BINDING | CAP_COHERENT_SNAPSHOT
        if (self.capabilities & required) != required:
            raise ProgramValidationError("PLC lacks required sequencer/binding/snapshot/completion capabilities")
        missing = missing_capabilities(compiled.image, self.capabilities)
        if missing:
            raise ProgramValidationError(f"PLC lacks required capability bits 0x{missing:04X}")
        chunks = make_upload_chunks(compiled.image)
        if not chunks or len(chunks) > 52:
            raise ProgramValidationError("Program upload chunk count is outside protocol capacity")
        self.prepared = PreparedUpload(compiled, chunks, upload_id)
        request = self._new_request(
            Operation.BEGIN_UPLOAD,
            upload_id=upload_id,
            program_revision=compiled.revision,
            total_image_words=compiled.total_words,
            image_crc32=compiled.image_crc32,
        )
        self.pending_request = request
        self.state = UploadState.WAIT_BEGIN
        return request

    def accept_result(
        self, result: ControlResult, *, defer_next: bool = False
    ) -> ControlRequest | None:
        """Consume an exact pending result, optionally deferring the next upload write."""
        if self.pending_request is None or self.prepared is None:
            raise RuntimeError("No upload request is pending")
        if result.boot_id != self.boot_id or result.session_id != self.session_id:
            raise UploadRejected("PLC boot/session changed during upload")
        if result.completed_request_id != self.pending_request.request_id:
            return None  # stale status or heartbeat result; keep waiting
        if result.result == 0 or result.result == 3:
            return None  # no result yet / matching request still pending
        if result.result != 1:
            raise UploadRejected(f"PLC rejected upload request: reason {result.reason}")
        if self.state == UploadState.WAIT_BEGIN:
            if (result.upload_state != 1 or result.staging_upload_id != self.prepared.upload_id or
                    result.next_chunk_index != 0 or result.received_words != 0):
                raise UploadRejected("PLC BEGIN_UPLOAD result does not match requested image")
            self._next_chunk = 0
            return self._next_after_ack(defer_next)
        if self.state == UploadState.WAIT_CHUNK:
            expected_count = min(CHUNK_WORDS, self.prepared.compiled.total_words - self._next_chunk * CHUNK_WORDS)
            if (result.upload_state != 1 or result.staging_upload_id != self.prepared.upload_id or
                    result.next_chunk_index != self._next_chunk + 1 or
                    result.received_words != self._next_chunk * CHUNK_WORDS + expected_count):
                raise UploadRejected("PLC chunk acknowledgement is out of order or has a wrong word count")
            self._next_chunk += 1
            return self._next_after_ack(defer_next)
        if self.state == UploadState.WAIT_COMMIT:
            compiled = self.prepared.compiled
            if (result.upload_state != 2 or result.active_revision != compiled.revision or
                    result.active_crc32 != compiled.image_crc32):
                raise UploadRejected("PLC active program revision/CRC does not match uploaded image")
            self.pending_request = None
            self.state = UploadState.COMPLETE
            return None
        raise RuntimeError(f"Unexpected uploader state {self.state.value}")

    def next_request(self) -> ControlRequest:
        """Create the next upload request after a deferred inter-stage action."""
        if self.state != UploadState.BETWEEN_REQUESTS or self.prepared is None:
            raise RuntimeError("Uploader is not between acknowledged upload requests")
        return self._send_next_chunk_or_commit()

    def make_heartbeat_request(self) -> ControlRequest:
        """Allocate a lease-renewal request before the next deferred upload stage."""
        if self.state != UploadState.BETWEEN_REQUESTS or self.prepared is None:
            raise RuntimeError("Heartbeat may be inserted only between acknowledged upload requests")
        return self._new_request(Operation.HEARTBEAT)

    def _next_after_ack(self, defer_next: bool) -> ControlRequest | None:
        if defer_next:
            self.pending_request = None
            self.state = UploadState.BETWEEN_REQUESTS
            return None
        return self._send_next_chunk_or_commit()

    def _send_next_chunk_or_commit(self) -> ControlRequest:
        assert self.prepared is not None
        if self._next_chunk < len(self.prepared.chunks):
            chunk = self.prepared.chunks[self._next_chunk]
            request = self._new_request(
                Operation.UPLOAD_CHUNK,
                upload_id=self.prepared.upload_id,
                program_revision=self.prepared.compiled.revision,
                total_image_words=self.prepared.compiled.total_words,
                image_crc32=self.prepared.compiled.image_crc32,
                chunk_index=chunk.index,
                chunk_words=chunk.words,
            )
            self.pending_request = request
            self.state = UploadState.WAIT_CHUNK
            return request
        request = self._new_request(
            Operation.COMMIT_UPLOAD,
            upload_id=self.prepared.upload_id,
            program_revision=self.prepared.compiled.revision,
            total_image_words=self.prepared.compiled.total_words,
            image_crc32=self.prepared.compiled.image_crc32,
        )
        self.pending_request = request
        self.state = UploadState.WAIT_COMMIT
        return request
