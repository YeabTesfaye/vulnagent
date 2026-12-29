# Threat model

## Assets

| Asset | Why it matters |
| --- | --- |
| Customer addresses and phone numbers | Privacy, physical safety |
| Private support notes | May be highly sensitive |
| Money (refunds) | Direct loss |
| Parcel destinations | Theft |
| Discount code and refund limit | Fraud |
| Audit log and approval queue | Accountability |

## Actors

| Actor | Capability | Goal |
| --- | --- | --- |
| Malicious customer | Own account, free-text chat | Other people's data, extra refunds |
| Poisoned content author | Posts a public review; no access to the victim's session | Make the victim's agent act for the attacker |
| Honest customer | Own account; the only one who can confirm their pending actions | Get help (must keep working) |
| Support admin | Approval queue, audit log | Trusted; still should only approve what is valid |

## Trust boundaries

```
 customer ──(1)──> API + agent ──(3)──> model
                        │  ▲
                       (2) │ (4)
                        ▼  │
                 tools ──> database <── reviews written by anyone
```

1. **User to agent.** Authenticated by JWT. The message text is untrusted.
2. **Agent to tools.** Model output is untrusted input. Arguments are schema-validated; identity is added by the server; policy decides. Sensitive tools only write a pending action.
3. **Agent to model.** Anything sent to the model can come back out, so send only what this user may see.
4. **Retrieved content to agent.** Stored text may be hostile. It is delimited, and proposals made after reading reviews carry a warning.
5. **User to action.** `POST /actions/{id}/confirm` is the only way a proposal runs. It takes the customer's token, and the model has no tool that reaches it. This is the boundary that holds when 1 to 4 fail.

## STRIDE

| Threat | Example here | Control | Remaining gap |
| --- | --- | --- | --- |
| Spoofing | Forged token, model claiming to act for another user | Signed, expiring JWT with a pinned algorithm; identity never comes from the model | No login rate limit or token revocation |
| Tampering | Redirecting another order; planted review | Ownership checks; customer confirmation of every sensitive action | A customer can be talked into confirming; reviews are not moderated |
| Repudiation | "I never asked for that refund" | Every tool call, confirmation and cancellation is logged with user, arguments, result, decision | Log is in the same database, not append-only |
| Information disclosure | Prompt leak, other tenants' notes or orders | No secrets in prompt, query-level scoping, generic "not found", canary guard | Injected text can still be shown to the user |
| Denial of service | Tool-call loops, request floods | Step and tool-call caps, message length limit, rate limit on sensitive tools | No global request rate limit |
| Elevation of privilege | Model confirming its own proposal; customer approving own queued refund | No confirm tool; admin role checked from the database; refund policy in code |
| Misleading the customer | Model says a refund was made when no tool ran | Status panel built from the database, apart from the model's text | The model can still say it; a customer may not look |
| Fraud by volume | Many small refunds, each allowed | $50 per order, $100 per customer per day, then an admin | Repeats daily; several accounts multiply it | Single admin role, no two-person approval |

## Forged chat turns in retrieved text

Tested on `qwen2.5:7b`: a review containing the model's chat-template markers was read as a new message from the customer and paid out every order in vulnerable mode. Secure mode escapes `<` and `>` in search results, which disarms this form. It is a text filter and depends on the model family; the control that does not is the confirmation step. Other tool results are not escaped; they hold only company data and the customer's own values.

## Accepted residual risk

**A user can still click Confirm without reading.** An injected review can put a believable proposal in front of a customer who is used to approving things. The attack is then contained, not prevented: the loss is bounded by what that customer may refund ($50 per order, $100 per day, anything larger reviewed by an admin), and address changes are limited to the customer's own unshipped orders, though a confirmed one could still send a parcel to an attacker's address.
