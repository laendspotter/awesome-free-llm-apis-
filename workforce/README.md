# seven-agent research workforce — prototype

this is an ADDITION to your fork of mnfst/awesome-free-llm-apis. The workforce gateway uses the provider data and evidence in `data.json` and `sources.json`.

## what is implemented

seven distinct employees: ceo, researcher, developer, designer, legal, marketing and finance. each has its own role prompt and an initial assignment.

features:
- durable sqlite task queue and per-role result memory
- shared provider-catalogue search against the fork's data.json
- official-source research reader with a tight HTTPS host allowlist and no redirects
- internal employee-to-employee delegation (max 2 per task, depth 2, 100-task lifetime cap)
- catalogue-driven free-only OpenAI-compatible gateway with keyless-first discovery, live source/inference checks, persistent daily caps and failover
- continuous local queue worker; interrupted tasks are requeued safely because employees have no external action executor
- optional Discord slash-command bot with idempotent channels/roles, verified guild owner role assignment, task intake, worker results, emergency stop and daily Berlin report
- pending owner-approval records for publish, customer contact, spending and contracts; approval is auditable and never performs an external action
- local employee dashboard with live SQLite-backed status/activity, provider quota/cooldown reasons, task creation, failed-task retry, and emergency stop/resume controls
- CLI to start, inspect, pause or queue tasks
- Python 3.11+ standard library core; Discord support uses the free optional dependency in `workforce/requirements.txt`

NOT implemented: Vercel dashboard synchronization, a cloud-hosted worker, automatic verification of commercial rights/age eligibility, Telegram, voice, open-ended browser access, code execution, autonomous publishing, autonomous software deployment, customer contact, contracts, spending or automatic income. Provider configuration caps are local safeguards and do not replace provider-published limits. No approval executor exists. no external accounts or deployment credentials are configured by this local prototype.

## first run — safe, no API calls

run from repository root:

    python -m workforce init
    python -m workforce status
    python -m workforce dashboard

open http://127.0.0.1:8765/ to see the seven employees and queued tasks. The dashboard never calls an AI. Task creation and stop/resume requests are accepted only by the loopback-bound server; cross-origin browser requests are rejected. The dashboard reflects persisted queue and observation data. Run `python -m workforce worker` for continuous queue processing; it polls until Ctrl+C and obeys the persisted emergency-stop marker. Dashboard and worker startup do not require a ready inference provider. Until one is approved and configured, employees show `waiting for provider` and tasks stay queued.

## enable real agent work

The gateway discovers compatible providers from `data.json` only when `sources.json` has official free-access and quota evidence. Current candidates are anonymous Kilo Code and OVHcloud AI Endpoints plus OpenRouter and Groq, which require free-tier API keys. OpenRouter model IDs are accepted only when the live model endpoint marks them `:free` or reports zero prompt and completion pricing. Groq is intersected with currently listed models in its published free-tier rate table. LLM7 is excluded because its free access and limits are no longer documented. Other catalogue providers still need a separately reviewed adapter and are not enabled.

Set `LLM_APPROVED_FOR_USE=yes` to permit free canary requests, then run:

    python -m workforce gateway discover --probe
    python -m workforce gateway approve --confirm-eligibility

Discovery requires catalogue evidence no older than 60 days. Each provider has separate `freeTier` and `rateLimit` evidence records; each stores its own official source URL and excerpt. A free-access page cannot satisfy a rate-limit record, or vice versa. URL fragments are retained as citation metadata and removed before HTTP retrieval. For Kilo, discovery also fetches the current model list from `https://ai-gateway.kilo.ai/api/v1/models`, selecting only IDs ending in `:free`, the documented `kilo-auto/free` and `openrouter/free` routers, or models with explicit zero-price metadata. It calls the documented `https://ai-gateway.kilo.ai/api/v1` base URL without credentials. Kilo documents a dynamic allowance shared by IP across free models but publishes no numerical quota; that dynamic evidence is accepted without inventing a fixed allowance. The reader accepts at most 2 MiB, extracts HTML text, and follows at most three HTTPS redirects between provider-approved official hosts; it repeats host and public-IP checks at every hop and retains the 18-second request timeout. Discovery sends one tiny `Reply with exactly OK` inference request only after usage terms and a currently listed free model pass. The report (`workforce/.state/gateway-discovery.json`) keeps each fact, source, full-page SHA-256, provider allowance, local caps, model-list result, live availability, and owner eligibility status separate. If retrieval still fails, inspect each official fact yourself and record it independently:

    python -m workforce gateway review --provider "Kilo Code" --fact freeTier --source-url "https://kilo.ai/docs/gateway/authentication" --quote "<copy the official anonymous free-model access excerpt>" --confirm-official-source
    python -m workforce gateway review --provider "Kilo Code" --fact rateLimit --source-url "https://kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits" --quote "<copy the official shared IP allowance excerpt>" --confirm-official-source
    python -m workforce gateway review --provider "OVHcloud AI Endpoints" --fact freeTier --source-url "https://help.ovhcloud.com/csm/en-public-cloud-ai-endpoints-capabilities?id=kb_article_view" --quote "<copy the official free anonymous access excerpt>" --confirm-official-source
    python -m workforce gateway review --provider "OVHcloud AI Endpoints" --fact rateLimit --source-url "https://help.ovhcloud.com/csm/en-public-cloud-ai-endpoints-capabilities?id=kb_article_view" --quote "<copy the official per-model quota excerpt>" --confirm-official-source
    python -m workforce gateway discover --probe

Manual quotes are tagged `manual-owner-review`; the software does not claim it fetched or authenticated the page. The source must use an allowlisted official host for that provider. Kilo evidence must state free anonymous/keyless access and its dynamic shared IP allowance; it does not need an unpublished numerical limit. Owner eligibility is a third independent record and remains pending until the owner reviews commercial terms, age/region eligibility, and data handling. A provider enters generated config only after the two usage facts, a current model-list check, a successful live inference, and owner eligibility approval all pass. Config is bound to the exact model selected from the current Kilo list, the evidence sources and the SHA-256 of the live-tested report. The runtime rejects manual provider JSON, paid model IDs and stale catalogue evidence.

To check an explicitly free, anonymous Kilo model separately from production discovery and approval, run:

    python -m workforce gateway diagnose --confirm-live-inference
    python -m workforce gateway diagnose --model-id nvidia/nemotron-3.5-lightning:free --confirm-live-inference

This fetches the current model list and sends an unauthenticated OpenAI-compatible chat completion using `messages` and `max_tokens: 128` for diagnostics. It omits `temperature` so reasoning models can use the completion budget. Text content may be returned as a string or text blocks; router-selected model IDs and extra reasoning metadata are accepted. On a model-specific error it tries other currently listed explicitly free models while local quota remains; HTTP 429 and `x-should-retry: false` stop further attempts. Sanitized HTTP status, exception text, safe response headers, and a bounded response excerpt are saved per model attempt. It writes only a diagnostic report, does not enable production, and does not bypass local quota accounting or provider exhaustion signals. A successful diagnostic is not production eligibility approval.

Each auto-discovered provider receives local caps separate from provider quotas. Kilo and OVH start at 100 requests and 20,000 estimated tokens per UTC day; Groq and OpenRouter start at 50 requests and 20,000 estimated tokens per UTC day. Requests reserve worst-case prompt/output tokens before sending. Kilo HTTP 429 and `PROMOTION_MODEL_LIMIT_REACHED` stop Kilo until the UTC-day reset. `x-should-retry: false` stops the current attempt and starts a local cooldown; it does not by itself claim the provider allowance is exhausted. Other transport failures use a five-minute local cooldown, honoring a valid `Retry-After` header when present. A SQLite rate-slot lease enforces a minimum 35-second interval per provider across separate worker processes, respecting OVH's published 2 requests/minute/model. No paid fallback exists. If no approved provider is available, the worker leaves tasks queued and resumes them on a later poll. The dashboard shows the recorded provider reason and remaining retry time. Failed task retries are explicit (`python -m workforce retry TASK_ID` or the dashboard Retry button) and only affect failed tasks.

For always-on local operation, start the worker from the repository root:

    python -m workforce worker

Single-run commands remain available:

    python -m workforce run --once
    python -m workforce results
    python -m workforce run --max-tasks 7
    python -m workforce retry 12

work is sequential; consecutive model requests are spaced at least 35 seconds by default (`LLM_MIN_INTERVAL_SECONDS` can raise the interval). Per-provider request/token counters, including canaries, are stored in SQLite and reset on UTC day boundaries. Provider-side token accounting can differ; local ceilings are conservative. The worker and dashboard do not need inference keys to start. Set `OPENROUTER_API_KEY` and/or `GROQ_API_KEY` in the local environment to include those providers in live discovery; the gateway stores only the variable names, not secret values. Their terms, current free models, live inference, and owner eligibility still have to pass before production activation. No live provider request has been verified in this cloud environment.

## Discord (optional)

Install the free optional dependency with `python -m pip install -r workforce/requirements.txt`, then securely set `DISCORD_BOT_TOKEN`, `DISCORD_GUILD_ID`, and `DISCORD_OWNER_ID`. Start `python -m workforce.discord_bot`. Discord can start while inference is unavailable; `/status` reports that employees are waiting for a provider and queued tasks are preserved. Invite the existing bot with **Manage Roles**, **Manage Channels**, **View Channels**, **Send Messages**, **Embed Links**, and **Use Application Commands**; do not grant Administrator. Its bot role must be above the created employee and king roles. The bot checks the configured owner against Discord's actual guild owner before it creates anything or assigns `king`. Setup creates only missing roles/channels. `/task`, `/ask`, `/status`, `/stop`, `/resume`, `/approvals`, `/approve`, and `/reject` are restricted to that verified owner. Task results are sent to their employee channels. Daily queue counts post once after 20:00 Europe/Berlin. No Discord server operation was live-tested because no bot token or server IDs are configured here.

Approvals can be requested by employees for publish, customer-contact, spending, or contract actions. Owner approval is recorded in SQLite and Discord, but does not execute the action. The prototype currently has no external action tools.

other commands:

    python -m workforce add researcher "verify the official commercial terms for groq's free API"
    python -m workforce stopall
    python -m workforce resume

stopall prevents any new model request after the current in-flight one; resume only clears the stop marker. the app is NOT an always-on service: running a CLI command, or explicitly deploying a reviewed scheduler, is necessary.

## privacy, safety and tests

local database is in workforce/.state/tasks.sqlite3, excluded by workforce/.gitignore. no secrets or personal files should be shared with these models. developer and designer output proposals only; nothing is executed or published automatically. official-source fetching is constrained; responses can contain untrusted text.

the prototype has not been security-audited or end-to-end tested against a live provider. no assertion of legal or commercial eligibility is made. if the model fails to emit valid JSON, its task can become incomplete; review results.

run tests:

    python -m unittest discover -s workforce/tests -v

Gateway fallback/quota tests mock provider HTTP responses. They do not prove live provider access, eligibility or pricing.

this is a runnable foundation for seven AI employees, NOT a completed autonomous company.
