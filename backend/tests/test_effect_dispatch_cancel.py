from unittest.mock import AsyncMock

import pytest

from backend.models.effect import Effect, EffectOutcome, EffectState, EffectTransitionError
from backend.services.effect_service import dispatch_effect


@pytest.mark.asyncio
async def test_cancel_between_prepare_and_dispatch_never_contacts_provider():
    repo = AsyncMock()
    repo.prepare_effect.return_value = (Effect("e", "updateTracker"), True)
    repo.transition.side_effect = EffectTransitionError("Cancelled", EffectState.CANCELLED_BEFORE_DISPATCH, 2)
    send = AsyncMock()
    result = await dispatch_effect(effect_repo=repo, operation_name="updateTracker",
                                   owner_user_id="alice", semantic_args={"row": 1},
                                   request_digest="request1", provider="tracker", dispatch=send, classify=AsyncMock())
    send.assert_not_awaited()
    assert result.outcome == EffectOutcome.REJECTED_BEFORE_DISPATCH
    assert not result.reconciliation_required
