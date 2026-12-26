# Decisions

Choices made where the brief left room, and where the build goes beyond or differs from it.

## Security design

- **Secure is the default mode.** Forgetting to set `SECURITY_MODE` must not expose the flaws.
- **Untrusted content blocks sensitive tools (added).** The brief's refund policy alone would still let an injected refund under $50 through on the victim's own order. So once a review (or any text that trips the injection filter) enters a conversation, refunds and address changes are denied there. Denied, not queued, so injected requests cannot fill the approval queue or reserve refundable amounts.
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
- The Anthropic, OpenAI and Ollama adapters are tested against the real SDKs with a fake network. None has been run against a live model.

## Tooling

- `uv` with exact pins and `uv.lock`; `requirements.txt` and `requirements-dev.txt` are exported from it for pip.
- `httpx2` is used because the current `anthropic` SDK and Starlette test client are built on it.
- Makefile recipes are single commands so they also work without `make` (not installed by default on Windows).
- Docker runs secure mode only. Vulnerable mode binds to loopback, so it cannot be published from a container.
- The license names "VulnAgent contributors"; change it if you prefer your own name.
- The CI badge uses `OWNER` until the repository has a home.

## Review pass

- A tool call that contains the canary is dropped whole, not redacted: a partly leaked argument is still a leak.
- Validation errors no longer echo the submitted value.
