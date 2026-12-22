# Проверка контракта анализа звонка

Источник: `GET /api/v1/call-quality/calls` для списка и `GET /api/v1/call-quality/calls/{call_id}/analysis` для результата. `call_id` и `source_call_path` связывают результат с исходным звонком. `recording_url` из списка может отсутствовать или стать недоступным после обработки; это отдельный исход выборки, а не ошибка разметчика.

Возьмите 10–20 реальных звонков с доступной записью из разных дат и исходов. Для каждого вручную прослушайте запись, отметьте эталонные `result`, `contact_outcome`, `appointment_status`, `loss_reason_category`, `objection_category`, `promise`, `action_owner_role`, `action_due_at`, `next_action`, `reason`, `eligible` и при возможности `score`. При недостатке свидетельств используйте `unknown`/`null`, не угадывайте. Второй проверяющий разбирает расхождения. Не сохраняйте здесь аудио, расшифровку, телефоны, имена или медицинские сведения.

Для сопоставления с пациентом и случаем отдельно укажите `link_status`: `matched_case`, `matched_patient`, `unmatched`, `no_phone`, `not_checked`. Сопоставление нельзя выводить только из текста разговора: сверяйте идентификатор/хеш телефона и конкретный случай в разрешённом интерфейсе. Зафиксируйте `recording_status`: `available`, `missing`, `inaccessible` или `expired`. Отсутствующие записи остаются в знаменателе доли сопоставления и выводятся отдельно.

Одна строка JSONL (идентификатор примерный, без персональных данных):

```json
{"call_id":"00000000-0000-0000-0000-000000000001","recording_status":"available","link_status":"unmatched","gold":{"result":"unclear","loss_map_signals":{"contact_outcome":"unknown","loss_reason_category":"unknown"}},"predicted":{"result":"unclear","loss_map_signals":{"contact_outcome":"unknown","loss_reason_category":"unknown"}}}
```

Запуск: `python backend/tools/evaluate_call_contract.py sample.jsonl`. Скрипт считает точность каждого размеченного поля, ошибки по звонкам, долю сопоставления с пациентом/случаем и отдельно перечисляет недоступные записи. Пустая эталонная метка исключается из знаменателя поля. Результат нельзя объявлять точностью production до заполнения реальной выборки и проверки разметки.
