# Design notes

## The Mac owns the interaction

The [Swift app](../app/Sources/LetItCookApp) owns onboarding, consent, shortcuts, Keychain and history. [LetItCookClient](../app/Sources/LetItCookClient) handles ScreenCaptureKit, Accessibility, audio, overlays and input. [LetItCookCore](../app/Sources/LetItCookCore) holds the wire types, geometry, command parser and local policies. The [Python service](../src/letitcook) handles speech recognition, planning, step checks and model adapters. Bundled sessions authenticate both ends before sharing data.

A spoken request goes through a short sequence.

1. At push-to-talk, bind the pointer to an eligible window and display. Recheck the target on release. A point belongs to one utterance. The visual marker can switch sides near edges and accounts for displays with negative origins.
2. Convert speech to text. [Direct commands](../src/letitcook/instant.py) handle exact, constrained requests. Simplified and traditional Chinese phrases share a small dictionary of actions. Quoted text and the spelling of named controls stay intact. A named control must be visible, enabled and unambiguous. A two-step search waits for a new accessibility table with the exact typed value before pressing Search. A changed value, stale target or uncertain result stops submission.
3. For broader requests, prepare a limited context for the configured planner. Route actions through the same [safety checks](../src/letitcook/safety/gate.py) and client permissions. Confirmations remain interactive. Never infer acceptance from a model answer or an image of the confirmation button.
4. Show feedback near the point. System speech provides spoken ranges. For streamed audio, the amount played drives an estimate of caption progress. Break text on grapheme boundaries and page it to fit. Stop and interruption clear old captions.

Selection questions and source lookup have their own paths. A selection requires deliberate preview and submission. Only a plain answer is displayed, even when the text resembles a command. Search uses a separate, ephemeral network session. Only provider source annotations produce clickable citations. A valid citation identifies a source and says nothing about whether a claim is accurate.

## Short speech on a Mac

[Local speech](../src/letitcook/audio/local_speech.py) reuses the bundled ONNX Runtime, NumPy and filter bank front end. The optional [SenseVoice Small](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) model by Alibaba (iic, FunAudioLLM) uses the [FunASR Model License](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE). The k2-fsa conversion is pinned to one revision. Both files are checked by SHA-256 during installation. No speech weights ship in the app.

One recognition model is held at a time. A language hint belongs to one utterance. SenseVoice uses 120 ms of boundary padding, literal text decoding and a speech event check. A confident tag or punctuation alone cannot make a request. At least one word fragment must reach a 0.4 posterior. Even after that noise check the recognizer can mishear a command. Long utterances split near a low-energy interval to bound temporary buffers. A rejected part invalidates the whole transcript.

With confirmations enabled, push-to-talk checks a supported two-step search before registering a task in Background or Drive. The pill displays the exact term up to 40 characters. Cancel, timeout, ambiguous quotes or a changed target stop the request. A prompt with no command ID reviews the transcript only. Approval leaves action checks in force. In Private mode the field and button must already match, and approval stays bound to that accessibility table. In Screen mode the foreground app must be known and unchanged at review. The configured planner can then receive the request. A model can still misunderstand its task. This review covers a small set of phrases and is independent of the menu bar's web lookup.

The local setting covers transcription only. A remote planner may receive text, and spoken answers can use an external voice provider.

## Personal memory and agent experience

The two features have separate controls. Both start off.

| Question | Personal memory | Reusable procedure |
|---|---|---|
| What is the evidence? | The user started a request or stated a preference. | Independent successful tasks in the same app and mode, with the same semantic steps. |
| What is stored? | Short text, sharing scope and time. | Request, target, control labels and roles, actions and a reference to the word used for a search. |
| How is it retrieved? | First filter by scope and age, then match the current request. | Check recent evidence in History and resolve each control against the live app. |
| What invalidates it? | A correction to a known preference, expiry, removal or a scope change. | A failed run, changed sequence, missing target, ambiguous control, stale evidence or disabling suggestions. |
| What can it authorize? | Nothing. Retrieved text is untrusted context. | A reviewed, confirmed attempt. Each step still goes through normal checks. |

**Retain.** [MemoryStore](../app/Sources/LetItCookCore/Memory.swift) accepts user-started requests outside the first-run exercise. It separates stated preferences from ordinary requests. Users can also save a preference directly in Settings. Saving there works offline and adds no task or History entry. A change of scope discards an unfinished edit. The same privacy filters apply on write and disk reload. The service checks the snapshot again before indexing it. A new name, known reply language or light/dark appearance preference replaces the prior value in the same scope. A destination such as “Reply in Slack” stays a task. Requests to skip remembering a statement, likely dictation and obvious credentials are filtered on a best-effort basis. Updates become visible only after the file is written successfully. Private mode uses the chosen app's name as the storage scope. The running capture also checks process identity. Different profiles inside one app share the same named scope. For stricter separation, leave memory off.

**Recall.** On the Mac, discard out-of-scope, future and expired entries from the snapshot. Preferences are eligible for 365 days and recent tasks for seven days. Each collection holds at most 12 records of 200 Unicode scalars each. A snapshot has a combined 1,500-scalar limit. The [local index](../src/letitcook/server/recall.py) rechecks each deadline before building each planner turn, including later turns of the same task. Clearing memory or changing a preference withdraws personal context for the rest of that task. The next request can use the revised preferences. No timer is needed. It uses words, overlapping Chinese character pairs and a few bilingual topic names. It ranks matches by topic, type and recency. At most three stored entries and two relevant earlier user turns reach the normal planner. A language preference can apply across topics. A name requires a name-related question. A correction stands on its own. Explicit repeats can refer back to the previous task. Incidental words like “it” in “What is Let it Cook?” do not imply a repeat. There is no vector database, embedding service or extra model call. Lexical matching can miss paraphrases and can misread words with multiple meanings.

**Follow-ups.** Guide uses the same relevance check for up to two turns within the current conversation, including with personal memory off. This supports questions like “and then?” or “然后呢？” without assuming an unrelated question continues the thread. A mode change, clearing context or 30 minutes of age invalidates a turn. An outstanding answer cannot restore a cleared conversation or bring back a corrected preference. A request already sent can still be processed. Its original task, actions and screen context are separate from retrieved memory. Acting modes require memory to be enabled for conversational recall.

**Learn from outcomes.** A verified sequence is a compact description of what worked. [Recording](../src/letitcook/tasks/routines.py) extracts steps from observed actions. [History](../app/Sources/LetItCookApp/HistoryView.swift) looks for at least two matching successes in 30 days. It displays the target, count, controls and resolved text. Expanding the count reveals up to three other recent sources with times. Open another run to inspect its actions. “Forget these steps” removes the matching plans after confirmation. It keeps task history, other workflows and personal memory. Forgetting keeps the target app name as a boundary so older runs cannot silently restore a suggestion. New independent runs can establish fresh evidence. Replays do not add supporting evidence. No hidden model reasoning is collected. This version learns from tasks the user requests through the app. It does not record unrelated desktop activity.

**Variable terms.** Compare “search for Maple” and “search for Peach”. If both ran successfully in the same target and mode, using the exact same named search field and Search button in that order, History can offer an editable term. “搜索天气” and “搜索日历” work the same way. A single repeated term provides evidence only for the fixed sequence. The editable part accepts 2–40 English letters or 2–40 Han characters. The preview and the live command resolve the same word. No coordinates, arbitrary scripts or additional steps are learned.

**Reuse.** The user can try the steps in Dry-run or confirm them in the original acting mode. Confirmation is bound to the plan, session and mode. The service consumes the reviewed plan once. For a two-control search it checks both controls before typing, then checks the fresh field value before submitting. [Strict replay](../src/letitcook/server/routines.py) stops on a mismatch. It cannot silently improvise the next step. Erasing saved history removes the supporting records. Turning off suggestions forgets candidate plans.

## Research and licenses

The Mac and Python implementation incorporates MIT-licensed [Freefall](https://github.com/walidboulanouar/freefall/tree/9f629e494186bab87a19731037c3d03981a15d91). See [LICENSE](../LICENSE). The following projects informed design choices. No source, assets or runtime services from these five projects are bundled.

| Reference and snapshot | What informed the design |
|---|---|
| [MacScreenCompanion](https://github.com/pradyut-das/MacScreenCompanion/tree/f33d1b8c5e036945365c61e310d10d985f5afdb9), MIT | A small indicator follows the user's intended point. Keep screen coordinates tied to a single request. |
| [Samuel](https://github.com/sambuild04/screen-voice-agent/tree/895a18e01c6133dd9eef1f8525da9fb200d58542), MIT | Short, readable captions reveal speech as it plays. Keep the completed answer available for reading. |
| [Thuki](https://github.com/quiet-node/thuki/tree/f3577592ea832bd46b4ae69a15661dcedce6faaf), Apache 2.0 | Preview a selection at the cursor. Separate asking about it from sending a search query. Show clickable source links beside the answer. |
| [Screenpipe](https://github.com/screenpipe/screenpipe/tree/6b8ed40d3a106ab21e449560e02d3ab6fe1fed40), Screenpipe Commercial License | The general design question was how to verify repeated work. Let it Cook derives suggestions from its own task acknowledgements and review UI. |
| [Hindsight](https://github.com/hindsightai/hindsight), MIT, Vectorize AI, Inc. | Distinguish observed events, personal facts and reusable conclusions. Prepare small summaries from evidence and give retrieval a budget. The reviewed main ZIP contains no Git metadata, so its exact revision is unknown. |

### Hindsight

The [retain](https://github.com/hindsightai/hindsight/blob/main/hindsight-docs/docs/developer/retain.md), [recall](https://github.com/hindsightai/hindsight/blob/main/hindsight-docs/docs/developer/retrieval.md) and [reflect](https://github.com/hindsightai/hindsight/blob/main/hindsight-docs/docs/developer/reflect.mdx) split gives each operation a different cost budget. A memory bank sets a boundary. Observations consolidate related evidence. A [mental model](https://github.com/hindsightai/hindsight/blob/main/hindsight-docs/docs/developer/mental-models.mdx) can put a frequently requested synthesis on the write path, with freshness checked before reuse.

That architecture supports semantic, keyword, graph and temporal retrieval with result fusion. Running a database and model-based extraction, ranking and reflection would add substantial work for a menu-bar app holding a few records. The Mac uses separate scopes, small indexes and explicit evidence checks. If paraphrase failures justify a larger approach, first test it against bilingual examples, false recalls, memory use, cold startup and p95 latency. Measure on the target Mac. Server documentation and local microbenchmarks measure different operations.

Three implementation details from the reviewed Hindsight source are useful here.

- [Source scope](https://github.com/hindsightai/hindsight/blob/main/hindsight-api-slim/hindsight_api/engine/source_scope.py) treats the source and its derived fact as separate disclosures. In Let it Cook, the planner can see matched preferences. Supporting runs stay in Mac History. Only the steps that the user approves are submitted for replay.
- [Retractions](https://github.com/hindsightai/hindsight/blob/main/hindsight-api-slim/hindsight_api/engine/reflect/retractions.py) account for missing evidence, which a cursor over newly added events can miss. With only 200 finished runs, the Mac can reevaluate evidence at review and again on confirmation. There is no second copy of a learned procedure to synchronize.
- [Consolidation](https://github.com/hindsightai/hindsight/blob/main/hindsight-api-slim/hindsight_api/engine/consolidation/triage.py) distinguishes corroboration from a changed conclusion. A repeat here adds confidence only when it succeeds independently. A change to a control invalidates earlier matches. The [source budget](https://github.com/hindsightai/hindsight/blob/main/hindsight-api-slim/hindsight_api/engine/source_facts.py) also illustrates why a long item should not crowd out a shorter one. The Mac skips entries that no longer fit its text budget.

### Screenpipe

The reviewed [license, section 5](https://github.com/screenpipe/screenpipe/blob/6b8ed40d3a106ab21e449560e02d3ab6fe1fed40/LICENSE.md) restricts integration, distribution, hosting and use of the licensed work to build competing products without a commercial license. There is no Screenpipe integration. Its [privacy description](https://github.com/screenpipe/screenpipe/blob/6b8ed40d3a106ab21e449560e02d3ab6fe1fed40/README.md#privacy-and-security) describes local storage of captured frames, audio, transcripts and the search index by default. Cloud AI, transcription, sync, exports, integrations and managed team storage have distinct external paths. The reviewed version describes PostHog analytics on by default and Sentry diagnostics with telemetry. Let it Cook has no dependency on these services. Its own data flows are listed in [SECURITY.md](../SECURITY.md).
