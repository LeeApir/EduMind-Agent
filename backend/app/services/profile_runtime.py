"""Lifecycle for the evaluation queue. No default provider or implicit authorization."""

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from app.services.evaluation_worker import EvaluationGateway, dispatch_evaluation
from app.services.learning_evaluation import Sessions, prune_evaluation, recover_evaluation
from app.services.learning_evaluation_policy import EvaluationPolicy
from app.services.personalized_scope import Designated

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EvaluationRuntime:
    policy: EvaluationPolicy
    gateway: EvaluationGateway


async def evaluation_worker(
    sessions: Sessions, runtime: EvaluationRuntime | None, designated: Designated | None,
) -> None:
    """Keep recovery and withdrawal cleanup running even with dispatch disabled."""
    clock = asyncio.get_running_loop().time
    cleanup_at = 0.0
    while True:
        try:
            if clock() >= cleanup_at:
                await prune_evaluation(
                    sessions, runtime.policy if runtime else None, designated=designated,
                )
                cleanup_at = clock() + 60
            if runtime is None:
                await recover_evaluation(sessions)
            else:
                await dispatch_evaluation(
                    sessions, runtime.policy, runtime.gateway, designated=designated,
                )
        except (SQLAlchemyError, OSError, ValueError, RuntimeError) as error:
            logger.warning("Evaluation worker interrupted (%s)", type(error).__name__)
        await asyncio.sleep(0.5 if runtime else 60)
