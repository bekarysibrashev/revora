"""Сборка реплик из результата распознавания.

Перенесено из локального прототипа разбора звонка без изменения правил:
они выверены на реальных записях клиники, и менять их молча нельзя.

Здесь встречаются две независимые модели: распознавание говорит ЧТО
сказано и когда, диаризация — КТО говорил и когда. Ни одна не знает о
другой, поэтому склейка обязана быть устойчивой к тому, что их границы
никогда не совпадают идеально.

Правило простое и намеренно тупое: слово уходит тому говорящему, с чьим
сегментом оно перекрывается по времени сильнее всего. Не «кто был ближе»
и не «кто говорил до этого» — именно перекрытие, потому что только оно
опирается на измеренные величины, а не на догадку о ходе разговора.

Слово, не перекрывшееся ни с одним сегментом, не выбрасывается и не
приписывается соседу: оно помечается speaker=None и доезжает до отчёта
как есть. Потеря слова страшнее неизвестного говорящего — текст читает
человек, и дырка в реплике собьёт его сильнее, чем честное
«не определено».

Модуль намеренно чистый: ни сети, ни файлов, ни моделей, ни обращений к
базе. Поэтому его поведение проверяется тестами без единого мегабайта
весов и без живого провайдера.
"""

from dataclasses import dataclass, field

# Метка говорящего, которую провайдер ставит, когда разделение голосов не
# выполнялось. Она приходит извне, поэтому проверяется здесь, а не
# додумывается по месту.
UNKNOWN_SPEAKER = "UNKNOWN"

# Пауза, после которой реплика одного говорящего разрывается на две.
# Полторы секунды — заметная в разговоре остановка, но ещё не смена темы.
# Граница ИСКЛЮЧАЮЩАЯ: ровно 1.5 не делит, чуть больше делит.
GAP_SPLITS_UTTERANCE = 1.5


@dataclass(frozen=True)
class Word:
    """Слово с таймкодами — так их отдаёт пословное распознавание."""

    text: str
    start: float
    end: float


@dataclass(frozen=True)
class SpeakerSegment:
    """Отрезок, на котором диаризация услышала одного говорящего."""

    speaker: str
    start: float
    end: float


@dataclass
class Utterance:
    """Связная реплика одного говорящего."""

    speaker: str | None
    start: float
    end: float
    words: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(self.words)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    """Длина пересечения двух интервалов; 0, если они не пересекаются."""
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def assign_speaker(word: Word, segments: list[SpeakerSegment]) -> str | None:
    """Кому принадлежит слово: наибольшее перекрытие по времени.

    При точном равенстве перекрытий побеждает сегмент, начавшийся раньше.
    Это произвольно, но детерминированно: одинаковый вход обязан давать
    одинаковый разбор, иначе два прогона одной записи дадут разные отчёты
    и доверять им будет нельзя.
    """
    best_speaker: str | None = None
    best_overlap = 0.0

    for segment in segments:
        shared = overlap(word.start, word.end, segment.start, segment.end)
        if shared > best_overlap:
            best_overlap = shared
            best_speaker = segment.speaker

    return best_speaker


def merge(
    words: list[Word],
    segments: list[SpeakerSegment],
    *,
    gap_splits_utterance: float = GAP_SPLITS_UTTERANCE,
) -> list[Utterance]:
    """Собирает ПОСЛОВНОЕ распознавание в реплики по говорящим.

    Новая реплика начинается, когда сменился говорящий или когда внутри
    одного говорящего возникла пауза длиннее `gap_splits_utterance`.
    """
    utterances: list[Utterance] = []
    current: Utterance | None = None

    for word in words:
        speaker = assign_speaker(word, segments)

        starts_new = (
            current is None
            or current.speaker != speaker
            or (word.start - current.end) > gap_splits_utterance
        )

        if starts_new:
            current = Utterance(
                speaker=speaker, start=word.start, end=word.end, words=[word.text]
            )
            utterances.append(current)
        else:
            current.words.append(word.text)
            current.end = max(current.end, word.end)

    return utterances


def utterances_from_segments(
    segments: list[SpeakerSegment],
    texts: list[str],
    *,
    gap_splits_utterance: float = GAP_SPLITS_UTTERANCE,
) -> list[Utterance]:
    """Собирает реплики, когда провайдер уже вернул текст с говорящими.

    Так работает `gpt-4o-transcribe-diarize`: он отдаёт готовые отрезки
    «говорящий + текст + время», и каждый такой отрезок уже является
    репликой. Склеиваются только подряд идущие отрезки одного говорящего,
    по тому же правилу паузы, что и в пословном пути.

    Пословных таймкодов здесь нет, и выдумывать их нельзя: соблазн —
    разложить текст отрезка по словам пропорционально их длине и прогнать
    через `merge()`. Такое время выглядит точным, пользоваться им нельзя, а
    отличить его потом от измеренного невозможно.
    """
    utterances: list[Utterance] = []
    current: Utterance | None = None

    for segment, text in zip(segments, texts):
        speaker = None if segment.speaker == UNKNOWN_SPEAKER else segment.speaker
        words = text.split()
        if not words:
            continue

        starts_new = (
            current is None
            or current.speaker != speaker
            or (segment.start - current.end) > gap_splits_utterance
        )

        if starts_new:
            current = Utterance(
                speaker=speaker,
                start=segment.start,
                end=segment.end,
                words=list(words),
            )
            utterances.append(current)
        else:
            current.words.extend(words)
            current.end = max(current.end, segment.end)

    return utterances


def speaker_stats(utterances: list[Utterance]) -> dict[str, dict[str, float]]:
    """Сколько каждый говорил — подсказка модели при выборе ролей.

    Администратор клиники обычно говорит дольше и репликами длиннее, чем
    звонящий, но это статистика, а не закон, поэтому цифры уходят модели
    как подсказка, а не как готовый ответ.
    """
    stats: dict[str, dict[str, float]] = {}

    for item in utterances:
        key = item.speaker or "не определён"
        entry = stats.setdefault(
            key, {"seconds": 0.0, "words": 0.0, "utterances": 0.0}
        )
        entry["seconds"] += item.duration
        entry["words"] += len(item.words)
        entry["utterances"] += 1

    total = sum(entry["seconds"] for entry in stats.values()) or 1.0
    for entry in stats.values():
        entry["share"] = round(entry["seconds"] / total, 4)
        entry["seconds"] = round(entry["seconds"], 2)

    return stats


def format_timestamp(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"{int(minutes):02d}:{rest:05.2f}"


def render_dialogue(utterances: list[Utterance]) -> str:
    """Текст для человека и для модели: одна реплика — одна строка."""
    lines = []
    for item in utterances:
        speaker = item.speaker or "НЕ ОПРЕДЕЛЁН"
        lines.append(
            f"[{format_timestamp(item.start)}–{format_timestamp(item.end)}] "
            f"{speaker}: {item.text}"
        )
    return "\n".join(lines)


def plain_transcript(texts: list[str]) -> str:
    """Сплошной текст без говорящих — первый блок отчёта.

    Он остаётся полезным сам по себе, даже когда разделение голосов не
    вышло, поэтому собирается отдельно от реплик.
    """
    return " ".join(part.strip() for part in texts if part.strip())


def resolved_speakers(utterances: list[Utterance]) -> set[str]:
    """Говорящие, которых удалось определить. Пустое множество — значит
    разделения голосов фактически не было."""
    return {item.speaker for item in utterances if item.speaker}
