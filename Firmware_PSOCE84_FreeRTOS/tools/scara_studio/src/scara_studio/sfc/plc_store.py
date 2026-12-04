"""Offline reference for bounded, transactional PLC graph upload.

The active image survives an abandoned upload. Upload never starts execution.
Transport adapters must supply their validated boot/session identity on each call.
"""

from dataclasses import dataclass

from .plc_image import MAX_IMAGE_WORDS, CompiledPlcChart, PlcImageError, validate_plc_image


class PlcUploadError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class UploadIdentity:
    boot: int
    session: int
    transfer: int

    def __post_init__(self):
        if any(type(x) is not int or not 1 <= x <= 0xFFFFFFFF
               for x in (self.boot, self.session, self.transfer)):
            raise PlcUploadError("Upload identity requires nonzero UDINT fields")


class PlcImageStore:
    """Single-writer staging store; intended as a PLC implementation oracle."""

    CHUNK_WORDS = 128

    def __init__(self):
        self._active: tuple[int, ...] | None = None
        self._identity: UploadIdentity | None = None
        self._staging: list[int] = []
        self._length = 0
        self._crc = 0
        self._last_transfer: tuple[int, int, int] | None = None

    @property
    def active(self) -> tuple[int, ...] | None:
        return self._active

    @property
    def received_words(self) -> int:
        return len(self._staging)

    def _match(self, identity: UploadIdentity):
        if type(identity) is not UploadIdentity or identity != self._identity:
            raise PlcUploadError("Stale or foreign upload identity")

    def begin(self, identity: UploadIdentity, length: int, crc: int, *, idle: bool):
        if type(identity) is not UploadIdentity or idle is not True:
            raise PlcUploadError("Upload requires a validated identity and idle runtime")
        if type(length) is not int or not 32 <= length <= MAX_IMAGE_WORDS:
            raise PlcUploadError("Invalid image length")
        if type(crc) is not int or not 0 <= crc <= 0xFFFFFFFF:
            raise PlcUploadError("Invalid CRC")
        key = (identity.boot, identity.session, identity.transfer)
        replay = False
        if self._last_transfer is not None and key[:2] == self._last_transfer[:2]:
            delta = (key[2] - self._last_transfer[2]) & 0xFFFFFFFF
            replay = not 0 < delta < 0x80000000
        if self._identity is not None or replay:
            raise PlcUploadError("Transfer already pending or replayed")
        self._identity, self._length, self._crc = identity, length, crc
        self._last_transfer = key
        self._staging = []

    def chunk(self, identity: UploadIdentity, offset: int, words: tuple[int, ...]):
        self._match(identity)
        if (type(offset) is not int or type(words) is not tuple
                or not 1 <= len(words) <= self.CHUNK_WORDS
                or any(type(w) is not int or not 0 <= w <= 65535 for w in words)
                or offset < 0 or offset + len(words) > self._length):
            raise PlcUploadError("Invalid bounded upload chunk")
        if offset < len(self._staging):
            # Exact transport replay is harmless; overlap with different data is not.
            if offset + len(words) <= len(self._staging) and tuple(self._staging[offset:offset + len(words)]) == words:
                return
            raise PlcUploadError("Conflicting or partially overlapping chunk")
        if offset != len(self._staging):
            raise PlcUploadError("Out-of-order upload chunk")
        self._staging.extend(words)

    def commit(self, identity: UploadIdentity, *, idle: bool) -> tuple[int, ...]:
        self._match(identity)
        if idle is not True or len(self._staging) != self._length:
            raise PlcUploadError("Commit requires idle runtime and complete image")
        candidate = tuple(self._staging)
        try:
            info = validate_plc_image(candidate)
        except PlcImageError as exc:
            raise PlcUploadError(str(exc)) from exc
        if info.image_crc32 != self._crc:
            raise PlcUploadError("Committed image differs from Begin CRC")
        self._active = candidate
        self.abort(identity)
        return candidate

    def abort(self, identity: UploadIdentity):
        self._match(identity)
        self._identity = None
        self._staging = []
        self._length = self._crc = 0

    def invalidate_connection(self):
        """Disconnect/boot change discards staging, never resumes or starts a chart."""
        self._identity = None
        self._staging = []
        self._length = self._crc = 0


def upload_chunks(image: CompiledPlcChart):
    """Yield immutable, bounded chunks without network activity or retries."""
    if type(image) is not CompiledPlcChart:
        raise PlcUploadError("A validated compiled chart is required")
    for offset in range(0, len(image.words), PlcImageStore.CHUNK_WORDS):
        yield offset, image.words[offset:offset + PlcImageStore.CHUNK_WORDS]
