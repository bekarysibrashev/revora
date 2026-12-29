"""Small integration boundary for the clinic-side ISSAI pipeline.

The standalone project owns model loading and audio inference.  Revora only
needs a stable, tenant-scoped result shape, so this adapter accepts the
standalone pipeline callables instead of importing its private modules or
duplicating their implementation.
"""

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Protocol


class IssaiPipelineUnavailable(RuntimeError):
    """Raised when the clinic-side pipeline is not installed or configured."""


@dataclass(frozen=True)
class IssaiSegment:
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None = None


@dataclass(frozen=True)
class IssaiResult:
    text: str
    segments: tuple[IssaiSegment, ...]
    engine: str = "issai"
    # Kept within the existing IAZ API's 20-character field limit.
    engine_version: str = "issai-pyannote3"
    diarization_available: bool = False


class _Transcript(Protocol):
    text: str
    words: Iterable[Any]


class _Diarization(Protocol):
    segments: Iterable[Any]
    available: bool


class IssaiPipelineAdapter:
    """Call the existing ISSAI functions and normalize their output.

    ``wav`` must already be a mono 16 kHz waveform, matching the standalone
    project's ``pipeline.stt.transcribe`` contract.  Audio downloading and
    tenant authorization remain Revora responsibilities.
    """

    def __init__(
        self,
        *,
        transcribe: Callable[[Any], _Transcript],
        diarize: Callable[[Any, str | None], _Diarization],
        merge: Callable[[Iterable[Any], Iterable[Any]], Iterable[Any]],
    ) -> None:
        self._transcribe = transcribe
        self._diarize = diarize
        self._merge = merge

    def process(self, wav: Any, *, hf_token: str | None = None) -> IssaiResult:
        transcript = self._transcribe(wav)
        if not transcript.text.strip():
            raise IssaiPipelineUnavailable("ISSAI returned an empty transcript")
        diarization = self._diarize(wav, hf_token)
        utterances = tuple(self._merge(transcript.words, diarization.segments))
        segments = tuple(
            IssaiSegment(
                start_ms=max(0, round(float(item.start) * 1000)),
                end_ms=max(0, round(float(item.end) * 1000)),
                text=str(item.text).strip(),
                speaker=str(item.speaker) if item.speaker is not None else None,
            )
            for item in utterances
            if str(item.text).strip()
        )
        rendered = "\n".join(
            f"[{segment.start_ms / 1000:.1f}–{segment.end_ms / 1000:.1f}] "
            f"{segment.speaker or 'НЕ ОПРЕДЕЛЁН'}: {segment.text}"
            for segment in segments
        )
        return IssaiResult(
            text=rendered or transcript.text,
            segments=segments,
            diarization_available=bool(diarization.available),
        )
