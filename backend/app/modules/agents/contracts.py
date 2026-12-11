from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

AGENTS = {
    "marketing": ("Маркетинг", "Реклама, стоимость обращений, гипотезы улучшения"),
    "sales": ("Продажи и качество", "Записи, отмены, незавершённая работа с обращениями"),
    "whatsapp": ("WhatsApp", "Содержание доступных диалогов и качество ответов"),
    "calls": ("Звонки", "Результаты анализа разговоров и возможности улучшения"),
    "data_quality": ("Контроль данных", "Свежесть и полнота подключённых источников"),
    "director": ("Руководитель отдела", "Приоритеты и проверка результатов работы отдела"),
}
# WhatsApp is intentionally excluded until its source is connected and verified.
# The director must run last so it can read the other reports for this period.
SCHEDULED_AGENTS = ("data_quality", "marketing", "sales", "calls", "director")
AgentKey = Literal["marketing", "sales", "whatsapp", "calls", "data_quality", "director"]


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent: AgentKey
    date_from: date
    date_to: date
    request_id: UUID

    @model_validator(mode="after")
    def valid_period(self):
        if self.date_from > self.date_to or (self.date_to - self.date_from).days > 92:
            raise ValueError("Выберите период не длиннее 93 дней")
        return self


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=200)
    observation: str = Field(min_length=2, max_length=1200)
    source_ids: list[str] = Field(min_length=1, max_length=8)
    confidence: Literal["low", "medium", "high"]
    proposed_action: str = Field(min_length=2, max_length=1000)
    success_check: str = Field(min_length=2, max_length=500)


class AgentReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=2, max_length=2000)
    limitations: list[str] = Field(max_length=12)
    findings: list[Finding] = Field(max_length=8)


class ScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    interval_hours: int = Field(default=24, ge=24, le=168)


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    finding_index: int = Field(ge=0, le=7)
    employee_id: UUID
