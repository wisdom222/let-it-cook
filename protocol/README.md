# Let it Cook session protocol

The Mac app connects to `ws://127.0.0.1:8785/v1/session` by default. The [JSON Schema](let-it-cook-protocol.v1.json) defines v1 messages, examples, media framing, commands and modes. `make test-protocol` checks Python events, Swift types and example decoding. Update the schema, both implementations and tests together.

- Text frames carry a JSON envelope with `type`, `id`, `session`, `ts` and `data`. Binary frames use a 13-byte header followed by media. Consult `x-media` for the layout.
- The bundled app and service exchange proofs over a fresh nonce during session creation. The raw secret stays out of the protocol. `platform`, when present, is `macos`.
- The protocol defaults to Dry-run. The app supplies an explicit mode. Guide rejects input and Drive requires consent. A client without confirmation UI must deny requests. Esc twice stops work. One Esc clears drawings.
- Private capture binds to the chosen app instance. A missing window yields no frame. Mismatched identity or a foreign frame stops capture. Secure text fields are excluded from the control table.
- `input.audio.end` and `input.text.append` can carry a pointer for one request. The client checks the target and coordinates before sending it. A cursor reported by `client.state` is separate from an explicit point.
- When `session.created.ptt_disabled` is true, the app leaves the push-to-talk microphone closed. The service discards push-to-talk audio from older clients and reports the setting at release. Live requires a separate request. `voice_local` means an on-device recognizer is enabled and Live is unavailable.
- `selection.ask` sends the question and quotation to an authenticated built-in session. `selection.answer` is display text. It bypasses task dispatch, command parsing, insertion, speech and memory. Web lookup is separate from this socket.
- `memory.set` carries lists of preferences and tasks for one sharing scope. Each has at most 12 entries, each entry has at most 200 scalars, and the combined limit is 1,500. The Mac includes an `expires` array of Unix seconds, one per preference followed by one per task. Its length must equal the combined entry count. The local service checks each deadline at retrieval. Older snapshots without expiry metadata are accepted for compatibility. An empty `text` clears context, including any pending result for conversational recall. Replacing the preference list also discards old conversational turns and pending results.

## Reviewed workflows

A client negotiates `routines` during session creation. A successful user-started planner task in Private mode may return a `routine` in its final `task.updated`. The app accepts 2–12 semantic steps with role and label, including a one-based word reference for a search term. It discards candidates that require replanning. For a single-term search, `search for Maple.` uses word 3 and `搜索天气。` or `搜尋 天氣` uses word 2. The search prefix is separate from the term even without a space. The terminal period or exclamation mark is excluded. Replacing a term changes only the confirmed request. A stored step never carries a separate text payload.

`routines.set` replaces the session's catalog without starting a task. After review the app sends a single plan and an exact `input.text.append` with `routine_only`. The service consumes the authorization before acting. A missing plan, changed control, refusal or uncertain acknowledgement stops the attempt. Normal safety and client checks still apply. The Mac's reviewed action never hands an unresolved step to a model.
