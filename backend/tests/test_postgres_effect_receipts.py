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
