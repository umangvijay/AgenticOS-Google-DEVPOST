# Sandtable: candidate validation, production, URL and continuous hosting

Prepared 2026-11-19 for `agentos-devpost`, Cloud Run region `us-central1`.
This is a release preparation record, not evidence of deployment or promotion.

## Observed status

The public frontend candidate and API `/health` both returned HTTP 200 on
2026-11-19. The frontend title is **Sandtable — A workspace that builds its own
tools**. API health reports Sandtable, Firestore, Vertex, location `global`,
model `gemini-3.7-flash`, and commit `9362e16210297422eca8ca51745f66fc9104e826`.
Health does not prove inference, authentication, queue processing or workflow success.

Requested revisions: frontend `agentos-frontend-00005-jor`, API
`agentos-api-00014-pax`; worker pool `agentos-worker`. These identities come from
the supplied deployment history. Cloud Run control-plane readback is blocked:
this computer has no active gcloud account. No cloud settings, billing,
service names, domains, worker revisions or production traffic were changed.
See `docs/qualification/sandtable-cloud-readback-2026-11-19.json` for failed reads.

The candidate frontend was built with the **production API address**. Opening it
does not exercise the candidate API. Repository changes require new builds and
new revision IDs; promoting the historical candidates does not deploy this work.

Local validation completed: 128 focused backend tests, all 118 frontend tests,
frontend lint with zero warnings, type checking, and a Next.js production build
(48 generated pages). The new model/probe tests also passed with the pinned
Google Gen AI SDK 2.34.0. Existing frontend tests emitted handled network errors
for unavailable local/example hosts; their assertions passed. Live model
discovery recorded `DefaultCredentialsError`, and no paid inference was run;
see `docs/qualification/sandtable-model-discovery-2026-11-19.json`.

## Model catalog and access verification

`backend/services/gemini_catalog.py` is the shared source for the catalog and
default allow-list. The API returns `model_catalog` alongside the legacy
`available_models`. Enablement, documentation, lifecycle and actual project
access are distinct. The selector never claims live access verification.
Unknown IDs, retired IDs and specialized output types are rejected for workflow
selection even if placed in `GEMINI_ALLOWED_MODELS`.

The twelve reviewed workflow choices are:

| Family | Exact IDs |
| --- | --- |
| Gemini 4 | `gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-argon`, `gemini-4-carbon` |
| Flash | `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.5-flash`, `gemini-3-flash-preview` |
| Flash-Lite | `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite` |
| Pro Preview | `gemini-3.1-pro-preview`, `gemini-3.1-pro-preview-customtools` |

Google documents these models in its [catalog](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/google-models),
[Gemini 4 guide](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/start/get-started-with-gemini-4),
and [Pro 3.1 specification](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-1-pro).
Neon is [restricted to verified enterprise customers](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/4-neon).
Flash 3.6 retires on November 19, 2026, and Flash 3.7 on January 28, 2027,
according to the [lifecycle page](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/model-versions).
Live audio, image/video generation, embeddings and restricted cyber variants need
their own supported execution paths/access. Listing them is not implementation
of those capabilities. No made-up `hydron` alias is sent: the ID is Hydrogen.

Install the repository requirements in a release environment. `google-genai`
must be 2.34.0 or newer; the pre-existing local environment had 2.19.0.
The separate temporary SDK check used 2.34.0 without modifying that environment.

After `gcloud auth login`, inspect the deployment first:

```bash
python scripts/gcp/prepare_sandtable_release.py \
  --output /tmp/sandtable-release-readback.json
```

Read the API and worker service accounts from this fresh report. The accounts
in the previous chat are historical, not verified current identity. Standard
Vertex uses those attached service accounts and ADC, not a Gemini API key.
Check `roles/aiplatform.user` (or equivalent custom permissions), API enablement,
quota and project billing for **both** runtime identities. Do not export keys.

Run discovery and optional inference under each observed runtime identity:

```bash
python scripts/gcp/verify_vertex_models.py \
  --project agentos-devpost --location global \
  --service-account "$API_SERVICE_ACCOUNT" \
  --inference --output /tmp/sandtable-api-models.json
python scripts/gcp/verify_vertex_models.py \
  --project agentos-devpost --location global \
  --service-account "$WORKER_SERVICE_ACCOUNT" \
  --inference --output /tmp/sandtable-worker-models.json
```

Impersonation requires existing permission to obtain service-account tokens; the
script does not grant roles. Alternatively run inside the deployed identity's
environment with ADC, recording that identity separately. Discovery alone is
not proof of access. `--inference` makes up to four small paid calls per model:
text, schema-constrained JSON, a synthetic tool call and a signed tool-response
round trip. It never executes external tools. Errors are categorized without
printing tokens or raw provider error messages. Nonzero exit means not all
requested inference probes passed. Restrict `--models` to a CSV of IDs when
rechecking failures. Local unit checks are not live project verification.

Only enable the intersection of models passing under API and worker identities.
Keep the same default and allow-list on API and worker. Environment values in
Cloud Run override repository defaults, so deploying a new image alone will not
expand an old two-model allow-list. Update only the relevant environment keys
with `--update-env-vars`, using a custom delimiter for CSV values. Never use
`--set-env-vars` or recreate secrets to perform this update. Do not change the
Vertex location from `global` merely because Cloud Run is in `us-central1`.
Price estimates require reviewed tariffs; do not invent prices for new models.

## Build and validate without changing production traffic

1. Record existing service/revision configuration, IAM, traffic splits, image
   digests, API/worker accounts, secret references, scaling, queue bindings and
   storage. The inspector saves safe configuration fields and fingerprints,
   not raw secret values. Full exports, if needed, belong in a private directory
   outside Git. Review the extensive pre-existing working tree before creating
   a release commit; do not label a dirty build with an unrelated commit SHA.
2. Run backend tests and frontend lint/tests/typecheck, then build immutable
   images from that release source. Preserve the current Google OAuth client
   ID in frontend build substitutions; do not replace it with an empty value.
   `_SITE_URL` now feeds `NEXT_PUBLIC_SITE_URL` for canonical/social metadata.
3. Deploy each API/frontend image with the dedicated image-only helper:

   ```bash
   SERVICE=agentos-api IMAGE="$API_IMAGE_DIGEST" \
     bash scripts/gcp/deploy-sandtable-candidate.sh
   SERVICE=agentos-frontend IMAGE="$FRONTEND_IMAGE_DIGEST" \
     bash scripts/gcp/deploy-sandtable-candidate.sh
   ```

   It requires immutable `image@sha256:...` references, existing exact service
   names, and uses `--no-traffic --tag=catalog-candidate`. It preserves service
   settings and leaves the historical `candidate` tag intact. It does not
   update the worker. Do not use the legacy `deploy-safe.sh` for this release:
   that script deploys immediately and treats workers as HTTP services.
4. If changing the API allow-list, use `gcloud run services update agentos-api`
   with `--update-env-vars`, `--no-traffic`, and the same new candidate tag.
   This creates another revision; inspect and test that final revision. Worker
   pool changes use the worker-pool lifecycle, not `run deploy`. A worker
   candidate that consumes the production queue can execute real work even
   when API traffic is zero; test it with isolated subscription/storage or
   an explicitly controlled workflow before replacing the active worker.
5. Test an authenticated browser session against the candidate API. Because
   `NEXT_PUBLIC_API_URL` and CSP are built in, use a separate validation frontend
   built with the candidate API URL, or an audited browser routing harness that
   records the exact target. Then rebuild/validate the release frontend with
   the permanent production API URL. Do not leave production clients pinned to
   a movable candidate API tag. CORS must include the exact validation and
   final frontend origins, preserving existing origins.
6. Verify sign-in, catalog loading, saving defaults, per-message overrides,
   actual model identity, structured outputs, tool loops, stream completion,
   and one real background workflow with observable worker pickup and durable
   results. Confirm both frontend/API pair compatibility and compatibility of
   the old production frontend with the new API during the rollout interval.
7. Inspect the final revision IDs with `--api-revision` and
   `--frontend-revision` arguments. Ready plus HTTP 200 is only a preliminary
   check. The inspector deliberately never sets `promotion_ready=true`.

## Production promotion and rollback (not executed)

The readback report contains exact review-only traffic commands and rollback
splits derived from **observed** resolved revision names. With no cloud access,
no rollback target is guessed. Immediately before promotion, re-read revision
digests, readiness and traffic, and compare them with the tested evidence.

After all application gates pass, promote the API by exact revision name,
verify the permanent API URL, then promote the frontend by exact revision name.
Do not use `--to-latest`: a concurrent deployment could select a different image.
If frontend verification fails, restore the recorded frontend traffic split,
then restore API traffic if required, checking backward compatibility and
in-flight workflow state. Traffic rollback does not reverse database writes,
external tool actions, or worker updates. Keep the prior worker revision and
its instance allocation in the release record for separate recovery.

## A permanent Sandtable URL without buying a domain

The existing hostname is Google-generated; `candidate---` identifies a revision
tag. Removing the tag does not rename the Cloud Run service. A permanent URL is
already available from `gcloud run services describe agentos-frontend
--project=agentos-devpost --region=us-central1 --format='value(status.url)'`.
That URL serves the configured production traffic, not necessarily the candidate.

The requested free-hostname direction is a new frontend service named
`sandtable` (or `sandtable-agentos-devpost`) inside project `agentos-devpost`.
Cloud Run services cannot be renamed in place: prepare a separately reviewed
clone of the frontend configuration and tested image, preserve runtime settings,
copy intended invoker access, verify the new URL and update API CORS,
`FRONTEND_BASE_URL`, OAuth authorized origins/redirects, and frontend site
metadata. Rebuilding metadata requires the now-known generated URL. Do not
delete the old service or redirect users until the new URL works end to end.
Google assigns the final hostname; do not advertise a guessed URL as deployed.
The project ID need not appear in the hostname. A new service is not a custom
domain and does not require buying one, but it can add usage charges.

If a domain is purchased later, Google recommends a global external Application
Load Balancer or offers Firebase Hosting. Native Cloud Run domain mapping is
Preview and not recommended for production. An external load balancer adds
cost, so it is not part of the current free-hostname plan. See Google's
[custom domain options](https://docs.cloud.google.com/run/docs/mapping-custom-domains).

## Hosting after the PC or Cloud Shell closes

Cloud Run executes on Google infrastructure after deployment. Neither the PC
nor Cloud Shell needs to stay open. HTTP services may scale to zero and start
again when a request arrives; minimum instances reduce cold starts and cost
money. Continuous background work requires a healthy running worker pool and
durable queues/storage. Confirm its manual instance count or autoscaling
minimum is above zero; do not infer this from API `/health`. See
[Cloud Run's resource model](https://docs.cloud.google.com/run/docs/resource-model)
and [worker pool scaling](https://docs.cloud.google.com/run/docs/configuring/workerpools/manual-scaling).

The free trial is **not permanent free hosting**. Google's trial closes when
90 days pass or the $300 credits are exhausted unless upgraded; resources then
stop. A valid billing account is required even when usage fits Free Tier.
Actual remaining credits, expiry and billing status have not been inspected.
Check Billing Overview, budget alerts, quotas and maximum instances. Worker
uptime, Vertex tokens, Firestore, queues, storage, builds and egress can consume
credits. Budget alerts do not cap spend. No billing upgrade or paid commitment
was made in this task. See [Google's trial terms and continuity guidance](https://docs.cloud.google.com/free/docs/free-cloud-features).
