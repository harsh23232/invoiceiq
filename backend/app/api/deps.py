from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.services.balances import BalanceService
from app.services.policy import LoadedPolicy


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_policy(request: Request) -> LoadedPolicy:
    return request.app.state.policy


def get_balances(request: Request) -> BalanceService:
    return request.app.state.balances


SessionDep = Annotated[Session, Depends(get_session)]
PolicyDep = Annotated[LoadedPolicy, Depends(get_policy)]
BalancesDep = Annotated[BalanceService, Depends(get_balances)]
