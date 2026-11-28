# Chatroom inferencer

Shared by the live tick handler and AI-only batch worker. Stage 1.1 adds
native OpenAI alongside Bedrock; native Anthropic is the next adapter. Ship
all three with public history first. Then trial reasoning continuity (A), followed by personal
notes (B2). Either experiment can run on its own.

## One turn, two outcomes

Suppose Alice generates two bubbles: "I can help" and "What is your budget?"
Only the first is published before the episode expires. On resume, Bob sees
only "I can help". Alice sees the same public record. If private memory was
enabled, she may also remember intending to ask about the budget. The room
has no evidence that Bob received the question.

| Step | Owner | Result |
| --- | --- | --- |
| Invoke model | Inferencer | A proposed action, or a classified error. Capture available usage even for malformed output. |
| Accept decision | Live or batch runtime | Check existing active tick/episode or batch state version. A superseded attempt cannot change participant state. Silence is a valid decision and can advance private memory without advancing public history. |
| Publish | Live or batch runtime | Apply the room's delivery rules. Each successful history write makes one bubble visible to subsequent reads. Delays, partial publication and client reconnects retain existing semantics. |

Model output B1 contains *proposed* public speech. The history store determines
which of those messages became visible. A provider success, an accepted turn
and a participant's browser rendering a message are three distinct facts.
In Stage 1 the proposals can stay in memory until publication; the design
requires neither a draft table nor per-browser delivery acknowledgments.

## Stage 1: provider support

```text
infer(route, prompt, allowed_actions, generation, before_attempt) -> Result

route            resolved (provider, model_id) for this participant
prompt           ordered instructions, attributed history, turn cue, scoped attachments
allowed_actions  speech limits, silence permitted, consent to end permitted
generation       supported sampling settings and output budget
before_attempt   caller's remaining-time, cancellation and ownership checks
Result           Speech(bubbles) | Silence | AgreeToEnd | InvalidOutput(reason),
                 plus actual route, request ID and reported usage when available
```

The caller selects the participant, reads the setting snapshot and builds its
view. Preserve room defaults and per-persona route overrides as one resolved
pair; old snapshots default to Bedrock. Build the turn cue and validate the
response from the same allowed actions. Preserve sender attribution, attachment
visibility, prompt examples and cache placement when wrapping existing Bedrock.
Change prompt wording or cache boundaries in a separately measured change.

Each adapter renders the room's allowed actions in a protocol its model
supports and decodes the response. Reuse Bedrock's tested tool/JSON parsers.
Native OpenAI uses Responses; native Anthropic uses Messages. Both start each
tick from Stimulize history. Check capabilities against the resolved room,
including its attachments and end-vote mode, before enabling a route.

Live speech permits up to five bubbles; AI-only batch permits one. An eligible
batch turn may explicitly consent to end. Preserve usable truncated speech,
reject truncated consent, and classify a missing required reply as invalid.
Runtime handles vote aggregation, publication delays and retry budgets.
Transport errors retain their retryability and request ID when known.

Keep existing Bedrock fallback behavior. Price the actual route. **Future
logging:** emit a structured model-change event with requested/actual route
and cause when fallback occurs. Keep conversational content out of that event.

**Metering target:** reuse the existing usage writer, event ID and ledger path
for each known paid attempt, including rejected output. Make recording the same
attempt idempotent. A timeout after dispatch may leave cost unknown. Preserve
available metadata for reconciliation; avoid adding a distributed transaction
or replaying a model call to repair accounting.

### Stage 1.1: native OpenAI (local implementation)

- **Route:** encode provider and model atomically in the existing room/persona
  `model_id`, e.g. `openai/gpt-6-luna` or `openai/gpt-6.1-terra`. Existing
  unqualified values stay on Bedrock. Inherit the entire route from the room
  when a persona has no override. This survives existing settings, participant
  snapshots and resume without a management API or DB migration. Never infer
  a provider from the model vendor's name.
- **Invocation:** both runtimes call `inferencer.invoke_speak_tool`. Keep
  the existing ordered prompt blocks and adapt only their wire encoding. Use
  Responses with `store=false`, no response/conversation ID, explicit cache
  breakpoint before the dynamic tail, one required tool, no parallel calls.
  Map prior assistant bubbles to `output_text`. The candidate sees the conversation's
  published history, not its previous tool proposal. Native binary attachments
  are not enabled; existing attachment admission must reject unsupported rooms.
- **Accounting:** capture available usage before acceptance, even for an
  invalid or stale action. Ordinary input = reported input minus cached reads
  and writes; output already includes reasoning. Record request ID and reported
  model, not the raw response. Rate card: standard global tier, default cache
  TTL, with the long-context adjustment above 272k input. Chatroom batch uses
  ordinary Responses calls, not the discounted provider Batch API. Unknown
  native routes fail before dispatch; a transport timeout does not prove the
  request was free. Reconciliation is a target, not an exactly-once guarantee.
- **1.1 model policy:** GPT-6 Luna/Sol, GPT-6.1 Terra, and GPT-5.6
  Luna/Terra/Sol all run with explicit `reasoning.effort=none`. Room and
  persona models use the same request and billing path. Do not enable
  reasoning-only models in this release. GPT-5.6 Sol has a promotional rate
  through Nov 30: our dispatch cutoff is 2026-12-01 00:00 UTC. Verify the
  replacement rate, version the rate card and update both editors before
  re-enabling it. In-flight responses are still metered at the admitted rate.
- **Next phase:** design reasoning enablement and management across OpenAI,
  Bedrock and native Anthropic together: model capabilities, per-room defaults
  and persona overrides, sampling compatibility, latency, token budgets and
  metering. Treat reasoning *within a call* separately from *retaining and
  replaying it across turns*. Neither requires storing raw thoughts in public history.
- **Enablement:** local process: `OPENAI_API_KEY` or a secret ARN. Lambda: CDK
  context `openaiApiKeySecretArn` grants only tick and batch worker read access
  and sets `OPENAI_API_KEY_SECRET_ARN`. The secret can contain the key as text
  or JSON with an `OPENAI_API_KEY` field; cache for five minutes. No key goes
  in CDK, browser builds or room settings. `NATIVE_OPENAI_DISABLED=true` stops
  native dispatch. Editor opts in via `REACT_APP_NATIVE_OPENAI=true` (main) or
  `VITE_NATIVE_OPENAI=true` (standalone). Configure spend controls before
  exposing the options; Bedrock budgets do not cover OpenAI.
- **Reproduce:** from `backend/`, run `python -m pytest -q`. For the bounded
  paid smoke, provide dev provider credentials and run
  `INFERENCE_PAID_SMOKE=1 python -m pytest -q tests/test_native_openai.py`.
  Only synthetic model inputs leave the process; DDB, RDS and credit debits
  are local mocks, and each test conversation is capped at 45 seconds.

[Responses prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching),
[Luna pricing](https://developers.openai.com/api/docs/models/gpt-6-luna),
[Terra pricing](https://developers.openai.com/api/docs/models/gpt-6.1-terra),
[standard rate card](https://developers.openai.com/api/docs/pricing),
[GPT-5.6 Sol promotion](https://developers.openai.com/api/docs/models/gpt-5.6-sol).

### Release gates for 1.1

1. **Usage must include cached input.** Preserve the existing uncached
   `input_tokens`; expose `total_input_tokens = input_tokens + cache reads +
   cache writes` and `total_tokens = total_input_tokens + output_tokens`.
   Missing cache buckets on legacy records count as zero. Reasoning is a
   subset of output. Apply the same calculation to totals, time series and
   batch details, including Bedrock. No schema migration.
2. **Verify the ledger, not just the estimate.** In an isolated PostgreSQL
   database, match each invocation to one settled debit using
   `credit_transactions.reference_id = chatroom_usage.usage_event_id` and
   source `chatroom_usage`. The debit is the negative of the estimated USD
   rounded to integer micro-USD (half up) per invocation. Replay the debit;
   neither balance nor row count may change. Usage and debit are separate
   writes: report missing or mismatched debits without automatically charging.

Before rollout, reconcile by provider/day, verify OpenAI can be disabled
without stopping Bedrock, and enable the editor selector last. Keep the
Bedrock-only admin report unchanged; the AWS budget does not cover native API calls.

Both worker stacks take `nativeOpenaiDisabled` (a backend kill switch).
For an estimated-spend alert, provide the same `openaiUsageEnvironment`,
`openaiDailyAlarmUsd` and `openaiAlarmTopicArn` contexts to both. The tick
stack owns a single CloudWatch alarm over both workers' daily USD sum; the SNS
topic needs a confirmed recipient. This tracks this environment's reported
usage, not a hard cap or other clients spending against the same key.
See [local acceptance](./inference-acceptance.md) for the test path.

## Private state

Introduce two independent room settings when the corresponding feature ships.
Both default to false for existing rooms. Snapshot them at conversation creation
and reuse that snapshot on resume and in batch.

| Reasoning continuity | Personal notes | Additional input available to the selected AI |
| --- | --- | --- |
| Off | Off | Public history only, alongside ordinary room/persona context. |
| On | Off | Its own compatible provider reasoning continuation (A). |
| Off | On | Its own latest accepted note (B2). |
| On | On | Both, subject to route capabilities. |

At room validation, explain which selected persona route lacks a requested
capability. Off means omit that feature's output request, storage and replay.
Turning A off still allows the model to reason internally and incur reasoning
token charges. C (complete internal execution state) has no snapshot/restore
interface in scope. Prefix caching only reuses input computation.

Once private state exists, scope it to conversation and resolved participant
ID. Conditionally record it at decision acceptance under the same turn/version
guard, before live delivery. Retries of that decision cannot advance it twice.
Failed or partial delivery leaves an accepted private note intact. Reconstruct
shared history exclusively from published events.

- **A:** Replay provider-native items only for a compatible route and valid
  original prefix. Represent any needed delivery feedback to Alice accurately.
  When the protocol cannot do that after a partial send, omit the continuation
  for that call and record a content-free replay outcome for the experiment.
  Continue with the actual public history and any enabled note.
- **B2:** Request an optional bounded note in the structured result. A missing
  update keeps the previous note. Insert the latest note as private context
  for its author after the reusable prefix. A note can describe an intended
  action even after silence or a failed send.

## Export boundary

The current batch exporter copies participant and event dictionaries, dropping
only a few fields. Fix this in Stage 1: explicitly project the existing
documented public fields for each export format and preserve legacy exports'
supported contents. Keep future private state in a separate participant-scoped
record. The widget, Qualtrics ED, batch JSON/TXT, prompt-reference archive and
diagnostic/usage logs must never serialize raw provider results or private
records. Export static prompt references from public templates/configuration.

## Implementation and evidence

1. Freeze representative live/batch Bedrock request and outcome fixtures.
   Introduce the shared call and export projections. Verify retries, required
   speech, silence, end votes, malformed/truncated output, attachments, mixed
   routes and one-of-two bubbles published. Run each new adapter against the
   same contracts, with isolated short live and batch runs. Preserve existing
   provider-specific credential, pricing and cache controls.
2. Trial A on one compatible route. Across independent conversations compare
   Alice -> Bob -> Alice with replay on/off, holding model, reasoning effort,
   scenario and public inputs fixed. Record actual replay/drop rate, quality,
   latency and cost. Use those results to decide whether to ship replay.
3. Trial B2 with A disabled, then test both together. Include silence, partial
   delivery, stale retries and resume. Seed unique private markers and assert
   they cannot cross participants or reach any public/export/log path. Exercise
   all four setting combinations. B2 can ship independently of the A trial.

The [token saver study](./token-saver-design.md) and
[prompt construction notes](./prompt-construction-design.md) provide earlier
designs and cost estimates. This document owns the module and delivery contract.
