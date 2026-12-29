from dataclasses import dataclass

import pytest

from app.modules.ai.call_quality.issai_adapter import (
    IssaiPipelineAdapter,
    IssaiPipelineUnavailable,
)


@dataclass
class Transcript:
    text: str
    words: list[object]


@dataclass
class Diarization:
    segments: list[object]
    available: bool = True


@dataclass
class Utterance:
    start: float
    end: float
    speaker: str | None
    text: str


def test_adapter_preserves_mixed_text_and_normalizes_timestamped_dialogue() -> None:
    adapter = IssaiPipelineAdapter(
        transcribe=lambda wav: Transcript("Сәлеметсіз бе, запиське жазайық", []),
        diarize=lambda wav, token: Diarization([]),
        merge=lambda words, speakers: [
            Utterance(0.12, 1.8, "SPEAKER_00", "Сәлеметсіз бе"),
            Utterance(1.81, 4.2, "SPEAKER_01", "запиське жазайық"),
        ],
    )

    result = adapter.process(object(), hf_token="test-token")

    assert result.engine == "issai"
    assert result.diarization_available is True
    assert [(item.start_ms, item.end_ms, item.speaker) for item in result.segments] == [
        (120, 1800, "SPEAKER_00"),
        (1810, 4200, "SPEAKER_01"),
    ]
    assert "Сәлеметсіз бе" in result.text
    assert "запиське жазайық" in result.text


def test_adapter_fails_closed_on_empty_transcript() -> None:
    adapter = IssaiPipelineAdapter(
        transcribe=lambda wav: Transcript("  ", []),
        diarize=lambda wav, token: Diarization([]),
        merge=lambda words, speakers: [],
    )

    with pytest.raises(IssaiPipelineUnavailable, match="empty transcript"):
        adapter.process(object())
