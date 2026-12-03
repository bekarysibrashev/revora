from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.auth.models import UserRole
from app.modules.telegram.bot import TelegramBotRunner, UNNAMED_EMPLOYEE, validate_employee_name


@pytest.mark.parametrize("name", ["Айгерим Садыкова", "Әлия Қасымқызы", "Анна-Мария Иванова", "John O’Connor", "Иван Иванов Иванович"])
def test_real_names(name):
    assert validate_employee_name(name) == name


@pytest.mark.parametrize("name", ["Bekros", "@bekros", "123 456", "<b>Имя</b> Фамилия", "А Б", "", "name surname extra fourth fifth sixth"])
def test_invalid_names(name):
    with pytest.raises(ValueError):
        validate_employee_name(name)


@pytest.mark.asyncio
async def test_existing_employee_can_rename_without_new_invitation():
    runner = TelegramBotRunner.__new__(TelegramBotRunner)
    employee = SimpleNamespace(full_name="Bekros", is_active=True, role=UserRole.ADMINISTRATOR)
    renamed = SimpleNamespace(full_name="Айгерим Садыкова", is_active=True, role=UserRole.ADMINISTRATOR)
    runner.store = SimpleNamespace(get_employee=AsyncMock(return_value=employee), rename_employee=AsyncMock(return_value=renamed))
    runner.api = SimpleNamespace(send_message=AsyncMock())
    await runner._handle_message({"from": {"id": 123}, "chat": {"id": 123, "type": "private"}, "text": "/name Айгерим Садыкова"})
    runner.store.rename_employee.assert_awaited_once_with(123, "Айгерим Садыкова")
    assert "Айгерим Садыкова" in runner.api.send_message.call_args.args[1]


@pytest.mark.asyncio
async def test_new_employee_plain_text_completes_name():
    runner = TelegramBotRunner.__new__(TelegramBotRunner)
    employee = SimpleNamespace(full_name=UNNAMED_EMPLOYEE, is_active=True, role=UserRole.ADMINISTRATOR)
    runner.store = SimpleNamespace(get_employee=AsyncMock(return_value=employee), rename_employee=AsyncMock(return_value=SimpleNamespace(full_name="Иван Иванов", role=UserRole.ADMINISTRATOR)))
    runner.api = SimpleNamespace(send_message=AsyncMock())
    await runner._handle_message({"from": {"id": 123}, "chat": {"id": 123, "type": "private"}, "text": "Иван Иванов"})
    runner.store.rename_employee.assert_awaited_once_with(123, "Иван Иванов")
