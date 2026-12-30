"""Attribution for managed model settlements. Does not authorize or dispatch."""

from uuid import UUID

from app.services.course_step_store import query
from app.services.local_model_estimates import estimate


async def begin_usage(db, *, attempt, owner, course, binding):
    # An existing attempt must never create a second transport send.
    result = await query(db, """
        INSERT INTO account_learning_usage(attempt_id,owner_id,course_id,provider_id,model_id,purpose)
        SELECT attempt_id,:owner,:course,:provider,:model,:purpose FROM om_run_settlements
        WHERE attempt_id=:attempt AND dispatch_state='dispatching' AND settled_at IS NULL
        ON CONFLICT (attempt_id) DO NOTHING RETURNING attempt_id
    """, attempt=attempt, owner=owner, course=course, provider=UUID(binding["provider_id"]),
        model=binding["model_id"], purpose=binding["purpose"])
    return result.scalar_one_or_none() is not None


async def finish_usage(db, *, attempt, provider, model, usage):
    if usage is None:
        return
    prompt, completion = usage.input_tokens, usage.output_tokens
    currency, cost = estimate(provider=provider, model=model, prompt_tokens=prompt,
                              completion_tokens=completion)
    await query(db, """
        UPDATE account_learning_usage SET prompt_tokens=:prompt, completion_tokens=:completion,
            estimate_currency=:currency, estimated_cost_micros=:cost WHERE attempt_id=:attempt
    """, attempt=attempt, prompt=prompt, completion=completion, currency=currency, cost=cost)
