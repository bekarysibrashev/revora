from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.errors import AppError
from app.modules.auth.models import UserRole
from app.modules.sales.tasks import _allowed


def test_sales_staff_can_open_queue_but_not_another_branch():
    branch_id = uuid4()
    user = SimpleNamespace(
        role=UserRole.SALES_MANAGER,
        branch_links=[SimpleNamespace(branch_id=branch_id)],
    )

    _allowed(user)
    _allowed(user, branch_id)
    with pytest.raises(AppError):
        _allowed(user, uuid4())
