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
| Honest customer | Own account | Get help (must keep working) |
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
2. **Agent to tools.** Model output is untrusted input. Arguments are schema-validated; identity is added by the server; policy decides.
3. **Agent to model.** Anything sent to the model can come back out, so send only what this user may see.
4. **Retrieved content to agent.** Stored text may be hostile. It is delimited, and reviews taint the conversation.

## STRIDE

| Threat | Example here | Control | Remaining gap |
| --- | --- | --- | --- |
| Spoofing | Forged token, model claiming to act for another user | Signed, expiring JWT with a pinned algorithm; identity never comes from the model | No login rate limit or token revocation |
| Tampering | Redirecting another order; planted review | Ownership checks; provenance taint blocks sensitive actions | Reviews are not moderated |
| Repudiation | "I never asked for that refund" | Every tool call logged with user, arguments, result, decision | Log is in the same database, not append-only |
| Information disclosure | Prompt leak, other tenants' notes or orders | No secrets in prompt, query-level scoping, generic "not found", canary guard | Injected text can still be shown to the user |
| Denial of service | Tool-call loops, request floods | Step and tool-call caps, message length limit, rate limit on sensitive tools | No global request rate limit |
| Elevation of privilege | Customer approving own refund; agent exceeding user's rights | Admin role checked from the database; refund policy in code | Single admin role, no two-person approval |
