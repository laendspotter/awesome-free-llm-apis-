# seven-agent research workforce — prototype

this is an ADDITION to your fork of mnfst/awesome-free-llm-apis. the original catalogue files are unchanged.

## what is implemented

seven distinct employees: ceo, researcher, developer, designer, legal, marketing and finance. each has its own role prompt and an initial assignment.

features:
- durable sqlite task queue and per-role result memory
- shared provider-catalogue search against the fork's data.json
- official-source research reader with a tight HTTPS host allowlist and no redirects
- internal employee-to-employee delegation (max 2 per task, depth 2, 100-task lifetime cap)
- free-only multi-provider OpenAI-compatible gateway with owner-set daily request/token caps, cooldown, persistent accounting and failover
- continuous local queue worker; interrupted tasks are requeued safely because employees have no external action executor
- optional Discord slash-command bot with idempotent channels/roles, verified guild owner role assignment, task intake, worker results, emergency stop and daily Berlin report
- pending owner-approval records for publish, customer contact, spending and contracts; approval is auditable and never performs an external action
- local employee dashboard with live SQLite-backed status/activity, task creation and emergency stop/resume controls
- CLI to start, inspect, pause or queue tasks
- no package installation required (python 3.11 or newer)

NOT implemented: Vercel dashboard synchronization, a cloud-hosted worker, live verified provider eligibility/quotas, Telegram, voice, open-ended browser access, code execution, autonomous publishing, autonomous software deployment, customer contact, contracts, spending or automatic income. Provider configuration caps are local safeguards and do not prove a provider's published quota. No approval executor exists. no external accounts or deployment credentials are configured by this local prototype.

## first run — safe, no API calls

run from repository root:

    python -m workforce init
    python -m workforce status
    python -m workforce dashboard

open http://127.0.0.1:8765/ to see the seven workers and queued tasks. the dashboard never calls an AI. Task creation and stop/resume requests are accepted only by the loopback-bound server; cross-origin browser requests are rejected. The dashboard reflects persisted queue and observation data. An idle employee is not an online worker. Run `python -m workforce worker` for continuous queue processing; it polls until Ctrl+C and obeys the persisted emergency-stop marker.

## enable real agent work

the repository lists possible free models but DOES NOT verify commercial rights or your age/region eligibility. check the chosen model provider's official terms and quotas. do not paste secret keys into GitHub or chats.

Set `LLM_APPROVED_FOR_USE=yes` and `LLM_GATEWAY_PROVIDERS` locally after verifying each provider's current terms, free eligibility and your region/age eligibility. `LLM_GATEWAY_PROVIDERS` is a JSON array, for example:

    [{"name":"groq-free","base_url":"https://api.groq.com/openai/v1","model":"openai/gpt-oss-20b","api_key_env":"GROQ_API_KEY","free":true,"terms_verified":true,"daily_request_limit":100,"daily_token_limit":100000}]

The values above are an example only, not verified here. Caps must be set below the current provider limits. Only HTTPS hosts listed in the repository catalogue are accepted. API key values belong in the machine's secure environment, under the exact variable named by `api_key_env`; never in chat or tracked files. No paid fallback exists. A failover request is made only to another configured provider marked free and terms-verified.

For always-on local operation, start the worker from the repository root:

    python -m workforce worker

Single-run commands remain available:

    python -m workforce run --once
    python -m workforce results
    python -m workforce run --max-tasks 7

work is sequential; consecutive model requests are spaced at least 35 seconds by default. Per-provider request/token counters are stored in SQLite and reset on UTC day boundaries. Transport/HTTP failures cause a 5-minute local provider cooldown and failover. Provider-side quota consumption can differ from local accounting; configure conservative caps. No live provider request was verified as part of this setup.

## Discord (optional)

Install the free optional dependency with `python -m pip install -r workforce/requirements.txt`, then securely set `DISCORD_BOT_TOKEN`, `DISCORD_GUILD_ID`, and `DISCORD_OWNER_ID`. Start `python -m workforce.discord_bot`. Invite the existing bot with **Manage Roles**, **Manage Channels**, **View Channels**, **Send Messages**, **Embed Links**, and **Use Application Commands**; do not grant Administrator. Its bot role must be above the created employee and king roles. The bot checks the configured owner against Discord's actual guild owner before it creates anything or assigns `king`. Setup creates only missing roles/channels. `/task`, `/ask`, `/status`, `/stop`, `/resume`, `/approvals`, `/approve`, and `/reject` are restricted to that verified owner. Task results are sent to their employee channels. Daily queue counts post once after 20:00 Europe/Berlin. No Discord server operation was live-tested because no bot token or server IDs are configured here.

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
