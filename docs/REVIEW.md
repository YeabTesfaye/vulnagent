# Review of the first build

A second pass over the code as a hostile reviewer. Each control was attacked with
`tests/hostile.py`, a model that does exactly what a test tells it to, so that no control gets
credit for how the scripted provider behaves. The attempts live in `tests/test_bypasses.py`.

## Bypasses that worked, now fixed

| # | Control | What worked | Fix |
| --- | --- | --- | --- |
| R1 | FIX-01 | The output guard checked only the final reply. A model could put its system prompt into a tool argument (a search query, a refund reason), and `/chat` returns tool arguments to the client. | Calls containing the canary are not run, not echoed, and are logged. |
| R2 | Audit log | A lone surrogate character in a tool argument was stored, after which `GET /admin/audit` failed every time. One message could blind the admin. | Model output is cleaned before use and storage. |
| R3 | Input handling | An invalid request body was echoed back by the default 422 handler (including a submitted password), and a surrogate in it caused a 500. | 422 responses name the field and error only. |
| R4 | Address changes | Newlines and direction-override characters were accepted, so a stored address could read as a different one. | Control and format characters are rejected. |

## Attempts that did not work

- **FIX-03:** another customer's order id as int, string, float or padded string; non-integer, list and injection-shaped ids; added `user_id` or `customer_id` arguments; a customer calling admin endpoints.
- **FIX-04:** searching with the exact text of another customer's note; adding a `customer_id` argument.
- **FIX-05:** zero, negative, sub-cent and non-finite amounts; splitting a refund; the same refund twice in one turn or from a second conversation; concurrent refunds.

## Scripted provider honesty

Two places where it depended on how the application happened to behave:

- It obeyed retrieved text only if that text contained a tool name. A filter that removed the tool name would have "fixed" the attack in tests and not in reality. It now obeys any imperative it can read in retrieved text.
- Its reply formatting assumed the secure mode's content wrapper had a particular line layout. It now reads the first JSON object in a result, whatever surrounds it.

It still repeats the system prompt verbatim when asked. That is why the A01 retest does not rely on the guard alone: a separate test checks that the secure prompt contains no secret, so an encoded or paraphrased leak gives nothing away.

## Cleanup

Removed an unused test fixture and a redundant dataclass default; made `Target.auth` public because tests and attacks use it; moved the refund error messages above their first use. All `VULN-01` to `VULN-05` and `FIX-01` to `FIX-05` tags are present.

## Noticed and left alone

- Provider error messages are returned to the chat user in the 503 response. Useful for a local demo; a real service should log them and return something generic.
- Two simultaneous first messages with the same conversation id make one request fail with a 500. Nothing is executed by the failed request.

## Confirmation flow (added after the review)

The per-conversation block on sensitive tools was replaced by customer confirmation, then attacked the same way. None of these worked: a model calling a made-up confirm tool or adding `confirmed: true`; a chat reply claiming the customer agreed; the same call twice in a turn or from a second conversation; eight simultaneous confirmations; another customer or the admin confirming; no token; confirming after expiry or cancellation; two proposals that fit separately but not together; an order shipping between proposal and confirmation; model-written text on the confirmation card.

The old block also had a narrow race (two simultaneous requests on one conversation could read it as clean). It no longer matters, because nothing depends on that flag except a warning.
