"""Reconciliation evidence survives a PostgreSQL connection restart."""
from dataclasses import asdict
import uuid

import pytest

from backend.models.effect import Effect, EffectReceipt
from backend.repositories.postgres.database import PostgresDatabaseManager
from backend.repositories.postgres.repositories import PostgresEffectRepository
from backend.tests.test_phase32_pg_idempotency_parity import PG_DSN, _server_reachable


@pytest.mark.asyncio
async def test_receipt_round_trip_after_reconnect():
    if not _server_reachable():
        pytest.skip("PostgreSQL integration profile required")
    schema = "receipt_" + uuid.uuid4().hex
    writer = PostgresDatabaseManager(PG_DSN, schema=schema)
    await writer.initialize()
    try:
        repo = PostgresEffectRepository(writer)
        effect, _ = await repo.prepare_effect(Effect("fx1", "updateTracker", owner_user_id="test"))
        receipt = EffectReceipt(
            effect.effect_id, "attempt1", "tracker", external_account_scope="test-account",
            provider_request_id="request1", provider_operation_id="write1",
            remote_resource_id="record4", provider_status="committed", accepted_at=100,
            observed_at=101, response_digest="digest1", evidence_reference="read-back/record4",
            detail={"rows": 1},
        )
        await repo.record_receipt(receipt)
        await repo.record_receipt(effect.effect_id, "attempt2", {"legacy": True}, "digest2", "tracker")
    finally:
        await writer.close()
    reader = PostgresDatabaseManager(PG_DSN, schema=schema)
    await reader.initialize()
    try:
        typed, legacy = await PostgresEffectRepository(reader).receipts_for(effect.effect_id)
        for field, value in asdict(receipt).items():
            assert typed[field] == value, field
        assert legacy["evidence"] == {"legacy": True}
        assert legacy["response_digest"] == "digest2"
    finally:
        await reader.close(drop_schema=True)


@pytest.mark.asyncio
async def test_concurrent_prepare_and_cancelled_dispatch_survive_reconnect():
    import asyncio
    from backend.models.effect import EffectState, EffectTransitionError

    if not _server_reachable():
        pytest.skip("PostgreSQL integration profile required")
    writer = PostgresDatabaseManager(PG_DSN, schema="dispatch_" + uuid.uuid4().hex)
    await writer.initialize()
    try:
        repo = PostgresEffectRepository(writer)
        def request(i):
            return Effect(f"fx{i}", "updateTracker", owner_user_id="alice", run_id="run",
                          request_digest="same", connector_revision="v1", operation_instance_id="op",
                          organization_id="org", command_id="cmd", provider_idempotency_key="key",
                          canonical_arguments={"row": 1})
        prepared = await asyncio.gather(*(repo.prepare_effect(request(i)) for i in range(8)))
        assert sum(created for _, created in prepared) == 1
        identifiers = {effect.effect_id for effect, _ in prepared}
        assert len(identifiers) == 1
        identifier = identifiers.pop()
        await repo.transition(identifier, EffectState.CANCELLED_BEFORE_DISPATCH, expected_version=1)
        with pytest.raises(EffectTransitionError) as error:
            await repo.transition(identifier, EffectState.DISPATCHING)
        assert error.value.current_state == EffectState.CANCELLED_BEFORE_DISPATCH
        current = await repo.get_effect(identifier)
        assert current.terminal and current.state_version == 2 and current.created_at > 0
        assert current.provider_idempotency_key == "key" and current.command_id == "cmd"
        assert current.canonical_arguments == {"row": 1}
        new, created = await repo.prepare_effect(request(9))
        assert created and new.effect_id != identifier
        await repo.transition(new.effect_id, EffectState.DISPATCHING, expected_version=1)
        assert [e.effect_id for e in await repo.unresolved_effects()] == [new.effect_id]
        assert {e.effect_id for e in await repo.effects_for_run("run")} == {new.effect_id, identifier}
    finally:
        await writer.close(drop_schema=True)
