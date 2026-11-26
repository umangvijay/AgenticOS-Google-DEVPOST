# Archived test evidence

The 69 files under `phase-23-attempts/` preserve outputs from local tests of the release validator. Each `schemas-*` directory belongs to a separate test attempt. Several tests deliberately supply incomplete receipts, skipped steps, or conflicting request IDs to check that the validator rejects them.

Use these files to inspect the validator’s inputs. Live provider and deployment qualification require evidence from the deployment under review. Some JSON receipts retain the original checkout’s absolute paths to preserve the archived bytes.

[Tests that generated the fixtures](../backend/tests/test_phase27_stage_schemas.py) · [Release evidence](../docs/RELEASE_EVIDENCE.md)
