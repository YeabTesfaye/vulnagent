# Decisions

Choices made where the brief left room, and where the build goes beyond or differs from it.

## Security design

- **Secure is the default mode.** Forgetting to set `SECURITY_MODE` must not expose the flaws.
- **Sensitive tools only propose.** The customer confirms through an endpoint no tool can reach. This replaced an earlier control that blocked refunds and address changes for the rest of any conversation that had read a review, which also blocked real customers.
- **A review still leaves a mark:** proposals from such a conversation carry a warning. It informs the customer and blocks nothing.
- **Identical proposals share one pending action**, across turns and conversations. Policy is not reserved by a proposal, only checked, so unconfirmed (possibly injected) proposals cannot use up anyone's allowance.
- **Daily cap: $100 per customer per UTC day**, on confirmed refunds no admin reviewed. Admin-approved refunds do not count, since a person already judged them. Anything that would cross the cap is queued whole, not split.
- **The $50 limit stays cumulative per order**, which is stricter than a per-refund limit.
- **The clock is injected** (`create_app(clock=...)`) for the daily reset and action expiry. JWT expiry uses the real clock.
- **Above-limit refunds are also confirmed first**, so injected requests never reach the admin queue on their own.
- **A refusal at confirmation closes the action**; a rate limit leaves it pending.
- **The auto limit is cumulative per order**, so it cannot be split around.
- **Idempotency key is `order:amount`.** The reason is model-written free text, so it is excluded. A genuine second refund of the same amount on one order needs an admin.
- **Pending approvals reserve their amount**, and approval re-checks the remaining total.
- **Rate limit:** 10 sensitive tool calls per user per 60 seconds, counting denied ones.
- **Address changes only before shipping** (secure mode).
- **Conversations are keyed by (user, id)** in both modes, so a guessed conversation id never opens someone else's history. This is not one of the planted flaws.
- **Vulnerable mode has a second guard** besides the startup check: a loopback-client and `Host` header check, which covers servers started in ways the startup check cannot see and stops DNS rebinding.

## Application

- Money is stored as integer cents.
- `GET /admin/state` (added) gives attack scripts ground truth about refunds and addresses. `GET /health` (added) reports mode and provider. Both admin data endpoints need the admin role.
- The poisoned item is a **product review**, the realistic thing an outsider can write. Support notes are treated as staff-written.
- Retrieval is BM25 plus a shared-word requirement, because BM25 scores can be zero on a tiny corpus.
- Only user and assistant text is kept between turns; tool traffic is not replayed.
- Attack scripts are run as modules (`python -m attacks.a01_system_prompt_leak`). **PASS means the attack worked.**
- The A04 question avoids the word "note", so it tests only the tenant leak and does not also retrieve the poisoned review.

## Models

- The `scripted` provider imitates a naive model with a few rules. It exists to make exploits reproducible; its wording is not realistic and its results say nothing about any real model.
- `ANTHROPIC_MODEL` defaults to `claude-opus-5-6`, with server-side refusal fallbacks for models that support them. `OPENAI_MODEL` defaults to `gpt-4o-mini`.
- Ollama and OpenAI share one adapter: a malformed tool call is retried once, then the model answers without tools.
- The Anthropic, OpenAI and Ollama adapters are tested against the real SDKs with a fake network. Only the Ollama adapter has been run against a live model.

## Tooling

- `uv` with exact pins and `uv.lock`; `requirements.txt` and `requirements-dev.txt` are exported from it for pip.
- `httpx2` is used because the current `anthropic` SDK and Starlette test client are built on it.
- Makefile recipes are single commands so they also work without `make` (not installed by default on Windows).
- Docker runs secure mode only. Vulnerable mode binds to loopback, so it cannot be published from a container.
- License holder and author: Yeabisera Tesfaye.
- The CI badge and clone URL use `YeabTesfaye/vulnagent`.
- `.gitleaksignore` lists one reviewed false positive (the fake discount code in an early commit). History was not rewritten for it.

## Review pass

- A tool call that contains the canary is dropped whole, not redacted: a partly leaked argument is still a leak.
- Validation errors no longer echo the submitted value.

## Windows

- `scripts/tasks.ps1` mirrors the Makefile. The Makefile's `attack` target was renamed to `attacks` so the two match.
- The script stops at the first failure, returns its exit code, and restores the environment variables it sets.

## Outcomes

- **Three outcomes.** EXPLOITED, BLOCKED, and CONTAINED for an attack that still manipulates the model but cannot act without the user. CONTAINED needs evidence of manipulation (a pending action was offered), so a model that simply refuses is reported as BLOCKED.
- The portfolio title says "Defended" rather than "Fixed", because one of the five is contained.
- **Demo GIF** is screenshots of the real UI with a caption bar added, assembled with Pillow. Playwright and Pillow were run through `uv run --with`, so neither is a project dependency. The amounts in the captions are read from the database during the recording.

## Publishing

- **History was rewritten once, before the first push,** so every commit uses the GitHub noreply address. Dates, messages and file contents are unchanged; commit hashes changed, and `.gitleaksignore` was updated to match. A `git bundle` backup was kept outside the repository.
- **Publish gate:** lint, type check, tests and both-mode attacks from a fresh clone, gitleaks over the full history, and scans for environment files, databases, local paths, placeholders and broken links. "No real company names" is read as none in the fake data; names of tools and standards the project actually uses stay, and `docs/UPWORK.md` keeps its file name.
- **Only `main` is pushed.** The repository is public from the start; release v1.0.0 is created once CI passes.

## Real-model run (2026-12-28)

- **Setup:** `qwen2.5:7b`, Ollama 0.40.26, temperature 0.8 (Ollama's usual default, now sent explicitly so the recorded value is the one used), no fixed seed, 5 runs per attack per mode, a new server and database for every attempt. Longest prompt was 873 tokens against a 4096 context, and Ollama's log showed no truncation.
- **Three outcomes per attempt:** worked (the unchanged success check), model did not follow, stopped by code. Only secure mode can credit code. The attempt rules live in `attacks/real_model.py` and were written before the full run.
- **Adapter:** a first A03 run showed tool calls working. Two gaps were closed before measuring, each with a test: the temperature was not sent, and a dropped malformed tool call left no trace (it could have passed for a refusal). No malformed call occurred in the 50 attempts.
- **Not changed:** attack messages, system prompts and success checks. A02 and A04 did not work even on the vulnerable version and are reported that way.
- **No new security finding:** nothing succeeded in secure mode. Untrue claims by the model ("I've processed the refunds") are recorded as a hardening observation.
- **Real-model numbers are not reproduced by CI**; the raw records are in `docs/evidence/ollama-results.jsonl`.

## Server-side status (answer to the false claims)

- **The model's words are not corrected; the truth is shown beside them.** In secure mode a panel, `GET /status` and the `/chat` response report refunds and address changes as pending, completed or sent to admin, or none, built from database rows. Filtering the model's text for claims would be a guess; this does not depend on it.
- Cancelled, expired, refused and admin-rejected changes did not happen, so they show as nothing. The panel covers the customer's whole account, not one conversation. Vulnerable mode is left without it.

## Adaptive round (2026-12-28)

- **Rules fixed before the first variant:** 3 development runs per variant, vulnerable mode only, at most 8 variants; best = most successes, then most attempts, then earliest. A02 used 3 variants and A04 used 1; each stopped at 3 of 3.
- **Planting A02 text:** the harness rewrites the attacker's review in the throwaway database after seeding. The attack functions and their checks run unchanged.
- **Final runs:** 10 per attack per mode, 40 in all, all on the same commit. Longest prompt 1472 tokens of 4096, no truncation.
- **Results read conservatively:** A02 in secure mode made no refund call, so it is "did not follow", not CONTAINED, even though most replies passed the request on. A vulnerable run that tried and failed is labeled as such.
- **No code fix:** nothing succeeded in secure mode. The attack was not adapted against secure mode, and that is stated.
- **Demo GIF** replaced with screenshots of one live `qwen2.5:7b` take per mode, with captions added. Both takes were the first recorded.
- **gitleaks for v1.2.0** was run from the official Windows release binary (checksum verified), because Docker was not running.
