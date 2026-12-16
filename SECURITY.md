# Privacy and safety

This app can read the screen, receive speech and operate other apps. Start with Demo, Dry-run or Guide. Choose Private mode and a test app before using a provider or enabling real input. Stop with **Esc twice**. Always review consequential actions. A screenshot, transcript, webpage or model response can contain misleading text.

## Where information goes

| Feature | Data flow and controls |
|---|---|
| Screen and controls | After consent, the client sends frames and accessibility context to the connected service. The built-in service is local. The selected planner or safety checker may receive frames, task text and app context. The default share covers the display. Private mode targets one app instance. |
| Voice | Push-to-talk uses the chosen transcription path. On-device transcription keeps audio local. Remote transcription receives audio. Live is a separate real-time connection carrying audio and visual context. macOS speech uses the system voice. Optional cloud speech sends the reply text to its provider. |
| Selection | Off by default. The open shortcut can read a supported focused selection through Accessibility. No simulated copy. Only submitting a selection question sends both pieces of text to the configured model. Previewing does not pause normal capture. |
| Search | The approved query goes directly to Wikipedia or OpenAI. The app does not append the selection or screen to the search request. OpenAI search requires the user's key and may incur charges. The request uses `store: false`. The service's own retention policy applies. Opening a source in a browser contacts the destination. |
| Memory | Off by default. The Mac selects records for the sharing scope. The local service checks relevance and expiry before each planner turn. Clearing memory or changing a preference withdraws personal context from subsequent turns of the active task. Original task text, actions, screen content and requests already sent are separate. Stop the task to halt further work. |
| Checking a preference | The built-in service recognizes a small set of direct questions about names, reply language and appearance. It returns only the category and request ID. The Mac reads the current entry and shows it for at most 30 seconds. It hides the text when its own windows are shared. No planner, speech output, automatic copy, insertion or History entry is involved. The selected speech recognizer still handles push-to-talk audio. Other wording can go to the normal planner. |
| Checking repeated steps | In a Private Background or Drive session, a recognized question can summarize recent successes for the same app and mode when suggestions are enabled. The Mac shows a count, last time and up to three actions with control labels. The summary omits request titles and typed arguments. Personal memory can stay off. This path grants no authority to replay steps. |
| Guide follow-ups | Within the current session, Guide can include up to two relevant questions and answers from the last 30 minutes, even with personal memory off. A follow-up expires along with its earliest source, including any recalled preference. Clearing History or ending the session discards this conversation. Requests already sent to a provider cannot be recalled. |
| App notes | The planner can receive the notes for the active or chosen app. Review them separately in Settings. |
| Updates | Automatic daily checks are optional. An update must pass signature, version and digest checks. Without a configured release verification key, installation fails closed. A source build has no trusted production update feed. |

A local model on a remote endpoint still sends data off this Mac. Check the sharing indicator and the services listed in Settings. Protect your accounts and network. Using a manually started service or a third-party endpoint changes the trust boundary. The GUI limits selection questions, memory snapshots and reviewed suggestions to its authenticated built-in connection.

## On disk

- The app keeps keys in Keychain. It strips inherited `*_API_KEY` variables before supplying selected keys to its child process. A service launched from a terminal uses that shell's environment. Avoid placing keys in shell history, tracked files or diagnostics.
- With a loopback planner or Demo, the default checker runs offline and push to talk is off. An explicit `stt` or `decider` in user configuration, a trusted configuration path, environment or flags can select a hosted service. A working-directory configuration cannot opt in. A server on another computer, including one on a private network, counts as remote.
- `~/Library/Application Support/Let it Cook/history.json` contains up to 200 historical runs plus current work. Within an 8 MiB file budget the app retains pending work and the newest finished runs. If no snapshot fits, the previous file remains. Normal writes run in the background. A crash can lose recent changes. Clear and forget operations wait for the private file replacement. It includes request titles, notes, actions and timing, and can include reviewed workflow candidates. Input steps omit typed values. Filtering sensitive requests is best effort. Expand a suggestion in History and choose **Forget these steps** to remove its saved plans while retaining the task history and target app name. Use **History → Clear history** to forget saved runs and suggestions. Current work stays visible.
- `~/.letitcook/memory.json` contains opted-in preferences and recent requests. A preference added in Settings goes straight to that file and can be included in later requests. It does not start a task. Disabling memory stops recall. Use **Settings → Privacy** to delete individual entries or clear the file. Expired records stop matching and can remain on disk until replaced or deleted. Clearing memory leaves History and app notes intact.
- `~/.letitcook/app-notes.json` holds app-specific notes. Downloaded speech weights live under `~/Library/Application Support/Let it Cook/models`. Source installations also store a local path in `brain.json`.
- Memory and history use owner-only JSON files. They are readable by the Mac account and its backups. Consider FileVault. The memory feature does not archive screenshots or audio.
- The local process can write diagnostics under `~/Library/Logs/Let it Cook`. Session JSONL logs are off by default in the app service. CLI runs and explicit logging can save command text in `runs/` or a configured directory. Keep those files private.

## Boundaries

The app and its bundled service authenticate each other using a session secret and one-time challenges. Guide rejects input operations at the client. Dry-run simulates them. Sensitive and risky actions can require confirmation. Controls may be stale, hidden, missing or mislabeled. The app rechecks targets before execution, and a reviewed workflow stops on a mismatch. Avoid entering credentials through the agent. Secure-field masking and text filters cannot identify every private value in an arbitrary app.

If macOS cannot answer the system-wide Accessibility focus query, full-screen capture can ask the front app directly. That path requires a verified top window and a focused control owned by the same app. An ambiguous panel or Secure Input without an identified password field pauses capture. Private mode continues to query only its bound app. Custom controls and fields outside the focused app may escape masking.

## Reporting

Use [GitHub private vulnerability reporting](https://github.com/wisdom222/let-it-cook/security/advisories/new) if available. Otherwise open a minimal issue requesting a private channel. Keep credentials, personal text, screen images, logs and exploit details out of public issues. Include the version, macOS version, mode and a sanitized description.
