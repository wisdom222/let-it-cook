# Let it Cook

A macOS voice-controlled computer-use agent.

Point at something on your Mac, hold the talk shortcut and say what you want. Let it Cook can explain the screen, highlight a control or carry out a task. You can follow each step in the menu bar and stop with **Esc twice**.

## Try it on your Mac

Use macOS 14 or later, Swift 6 (Xcode or Command Line Tools) and [uv](https://docs.astral.sh/uv/) or Python 3.11+. Python 3.12 or 3.13 includes support for downloadable speech models.

```sh
git clone https://github.com/wisdom222/let-it-cook.git
cd let-it-cook
make install
make open
```

The build puts `Let it Cook.app` in `app/build/`, creates a Python environment in `.venv/` and records its location in `~/Library/Application Support/Let it Cook/brain.json`. Keep the checkout in place. A developer build uses an ad-hoc signature. Rebuilding can reset macOS permissions.

1. Pick **Demo** for a scripted dry run without a model account. Review what the app will share before connecting. macOS controls access to the screen, Accessibility and the microphone separately.
2. For real tasks, choose a model in **Settings → Models**. Options include a local Ollama vision model, a signed-in Codex CLI and API providers. API use can cost money. The app stores keys in macOS Keychain. Press **Apply** or Return to commit a service address or model ID. A blank ID uses that provider’s default. An unrecognized saved provider opens in Demo.
3. For speech, choose a transcription service or download a model in **Settings → Voice**. For Mandarin, try SenseVoice Small and select Chinese. Local transcription keeps push-to-talk audio on the Mac. A remote planner can still receive the transcript and screen context.
4. In **Settings → Privacy**, choose **Private mode** to share just one app. The default capture setting covers the display. Use a test window for your first task.

For app control, open **System Settings → Privacy & Security**. On macOS 26 and earlier, use **Accessibility**. On macOS 27.0–27.2, look under **Device Control and Data Access**. From macOS 27.3, look for [System & App Protection Override](https://support.apple.com/en-us/149699). If offered a choice, select only the apps you want Let it Cook to control.

## Use it

| Shortcut or control | What happens |
|---|---|
| Hold ⌃Space | Speak, then release to submit. The default moves to ⌃⇧Space if macOS uses ⌃Space for input sources. |
| ⇧⌘Space | Open the command box. With selection preview enabled, scroll through and edit selected text before asking about it. |
| Return or ⌥Return | Return submits the request. Option-Return inserts a new line. The field expands to four lines and scrolls for longer drafts. |
| Esc | Clear drawings. Press twice to stop the current task. |
| Read latest | Open the latest complete Live reply. New replies leave your reading position alone. You can scroll and copy the text. |
| `/search` followed by a query | Review the words and choose Wikipedia or paid OpenAI search. Follow numbered links in an OpenAI answer or expand a source to compare the wording. |
| History | Review actions and timing, clear completed runs or try a previous request in Dry-run. |

**Run a checklist.** With Live off, paste independent requests into the command box and press Return once. Try this in Dry-run first.

```text
- [x] Open Mail
- [ ] Open Notes
- [ ] Open Calendar
```

The built-in service skips checked items. The buddy shows progress through up to 20 open tasks. You can also start with `Tasks:` or `任务清单：` on its own line and number the requests from 1. Keep conditions and quoted passages together in a single request. Submit pointer actions, routines and `/search` separately.

Each started task gets its own history entry and may use the selected model. A question from the agent, a declined confirmation, a failure or Stop ends the list. Check History before resubmitting unfinished items. Earlier actions can already have taken effect.

In **Settings → General → Idle position**, choose **Follow cursor** or **Top right**. The buddy pauses as you move toward Stop. Pointing and action previews still move it to the target. Hiding the buddy keeps confirmations available. If the display layout changes during a confirmation, the app declines it.

**Drive** needs macOS Input Monitoring or Accessibility for the Esc shortcut. If the app can’t restore the input monitor, Drive stops and disconnects. Check the permission in System Settings → Privacy & Security before reconnecting. In modes that can run without the monitor, use the Stop control if Esc is unavailable. The command-line option `--no-tap` works only in dry-run.

**From Terminal**, `let-it-cook run` captures an entire display even in dry-run. Check the listed recipients first. Type `share` for one run, `remember` to save this setup, or press Return to cancel. Use Private mode in the Mac app to share a single app. `--accept-whole-screen` permits one command without the sharing prompt. `--yes-live` separately permits real input with `--live`.

**For MCP**, connect the Mac app first, then start `let-it-cook mcp`. Restart MCP if you reconnect the app or switch its sharing session. To allow a standalone dry-run without the app, start `let-it-cook mcp --accept-whole-screen`. This allows whole-display screenshots to reach the MCP client and configured models. Once MCP reaches the Mac service it can no longer start standalone capture.

Try “Scroll down half a page”, “Click the Search button”, “往下翻一页”, “向上滚动一点” or “点一下这里”. If speech recognition confuses “半页” and “半夜”, try “向下滚动半个屏幕” or “往上翻半個頁面”. A direct command can skip planning. Speech recognition, safety decisions and the target app can still add latency.

In **Private** mode, try “Press Save”, “Click Preview”, “点击保存” or “點按儲存” when the shared app shows that exact button. Short requests need one unambiguous, enabled button. If a search field and a button both say Search, say “Click the Search button”. With confirmations on, push-to-talk asks you to check the direction when Next and Previous or 下一步 and 上一步 appear together. A successful press confirms delivery. Check the app for the result.

For a named, edited document in TextEdit or Preview, try “Save this document” or “保存当前文档”. Use the built-in service in Background or Drive with the whole screen shared and no target app. When the Mac offers Save, Let it Cook checks the File menu and waits for the same document’s modified mark to clear. If the result is unverified, check the window before trying again.

For a Chinese search, quote the term and match the visible controls. Try “在搜索框输入‘天气’，然后点击搜索按钮。” or “在搜尋框輸入「天氣」，然後點擊搜尋按鈕。”

To search a site in your browser, try “Search GitHub for Swift packages” or “在谷歌搜索天气”. This shortcut supports Google, YouTube, GitHub and Wikipedia. Use the built-in service in Background or Drive with whole-screen sharing, no target app and Let it Cook’s windows excluded. Check the words and destination. Choose **Edit…** to correct the words once, then **Review**. Only **Now** approves the displayed search, even when optional confirmations are off. A redirect can prevent verification. Check the browser before trying again. Use `/search` for an answer with sources.

Right after a direct scroll, say “Again”, “A little more” or “再来一次”. The shortcut lasts 15 seconds and checks the app, display and input mode. A stop, another task or switching apps ends the shortcut.

“Open Music” or “打开音乐” starts the player. “Open my Music folder” or “打开音乐文件夹” opens the folder in Finder. “Open Home” shows your home folder and “Open Home app” launches Home. For “Open my Projects folder”, Projects must be a plain folder directly under your home folder. If several installed apps match at the same priority, the shortcut stops.

With the built-in service, share the whole screen without a target app and try “Open Safari and Mail” or “打开备忘录和日历”. Name two to four distinct common Mac apps. Let it Cook opens them in order and checks each launch before continuing. If the list stops partway through, the earlier apps stay open. In **Background**, keys can go to the last app opened while your own window stays in front.

In **Drive**, try “Switch to Safari” or “切换到访达”. The shortcut can launch an app if it’s closed. The Mac checks that the requested app came to the front. If it can’t verify the switch, check the app before trying again. In **Background**, the same request prompts you to use Drive and leaves the keyboard target alone.

Try “Open Bluetooth settings”, “打开键盘设置” or “打開藍牙設定” with the built-in service, whole-screen sharing and no target app. This shortcut opens a page without changing any settings. It supports Accessibility, Appearance, Bluetooth, Displays, Keyboard, Mouse, Notifications, Privacy & Security, Sound, Trackpad, Wallpaper and Wi-Fi. In Background and Drive, the Mac checks for the English or Chinese page title. If the page can’t be verified, check System Settings before trying again.

For a keyboard shortcut, say “Press Command plus Shift plus T” or type “press cmd+shift+t”. Use “press plus” for the plus key itself. Lock, log out and Force Quit shortcuts are blocked.

For one digit, try “Press number seven” or “按下数字七”. In Background and Drive with confirmations on, a direct push-to-talk request for a single letter, digit or End shows the key before pressing it. Check the key before choosing **Now**. Speech recognition can confuse “send” and “End”. Live and planned actions can follow different paths.

In **Background**, scrolling a window leaves the keyboard target alone. For “Reload”, “Go back” and similar shortcuts, the Mac checks that the receiving app can open both HTTP and HTTPS links. If keys go to another app, share the browser in Private mode and try again.

Type **Stop** or **停止** in the Mac app to cancel the current task, end Live and clear queued requests. Both work even while the service starts. “Stop the timer” remains a regular request.

To interrupt a task by voice, try “Stop now”, “停止” or “请停一下”. Speech recognition can miss a short command. **Press Esc twice** for a direct stop. A spoken stop in Live pauses screen sharing and keeps the microphone connected until you end Live.

Stopping screen sharing in the macOS menu ends the session and turns off the microphone. Sharing stays off across restarts. Choose **Resume sharing** in the Let it Cook menu to reconnect. For a temporary system interruption, the Mac tries the same display or private app up to five times. Pending clicks are discarded.

If you change your mind while holding the talk shortcut, release it and say the final request separately. The built-in service pauses on recognized corrections and negated actions such as “Zoom in, no, zoom out” or “先别点击这里”. Recognition errors can hide the correction. Use Stop to interrupt an action already in progress.

When your Mac locks, sleeps, starts the screen saver or switches users, the app disconnects and turns off the microphone. It drops pending requests and confirmations. After you return, reconnect or start a new request. Live stays off until you turn it on again.

For a spoken two-step search like “Type Maple into the search field, then press the Search button”, check the spelling in the confirmation before choosing **Now**. In Private mode with the built-in service, choose **Edit…** to fix the term, then **Review**. Check the new spelling before choosing **Now**. If editing is unavailable, cancel and type the command. This check is on by default in Background and Drive with the Safety toggle enabled. It covers the supported English and Chinese forms, including short unquoted Chinese words. Other phrasings and Live can still go to the planner without a spelling check.

In Private mode, point at a static label and say “Read this label” or “读一下这个标签”. You can also ask “What does the status label say?” when the app provides a matching accessible name. A unique readable value can be returned without a planner. Unsupported labels, sensitive values and ambiguous or missing targets stop the local read. Cloud transcription or spoken replies can still use the network if enabled.

For “What is this?” or “这个按钮有什么用？”, point before holding the talk shortcut. With the built-in service, a single Private window can supply the control’s name or help text locally. If needed, the answer model gets the question and a close-up around the point, which may include nearby text. A lost point requires a new gesture. These exact questions are read-only. Other wording or a transcription error may still invoke the screen planner.

For a question about general knowledge, try “Without looking at my screen, explain tides” or “不看屏幕，解释一下潮汐”. The built-in service sends only the question and a short instruction to the configured answer model. It can also recognize some self-contained questions automatically. Other wording or a transcription error may still lead to screen sharing. This shortcut leaves local capture, History and any active Live stream unchanged.

For general questions and questions about selected text, the buddy can show the opening words followed by an ellipsis while the answer arrives. Stop clears this preview. Only the finished answer can reach the answer card or speech. Pointing questions wait for the Mac to recheck the target.

**Dry-run** plans without posting input. **Guide** answers, points and draws. **Background** can interact with the target while you work. **Drive** takes control of foreground input after separate consent. **Live** streams audio and screen context to the selected real-time service while enabled. Check the sharing indicator and review confirmations.

Live reading requires the built-in service and excludes sessions that share Let it Cook’s own windows. The Mac keeps the open reply and at most one unread reply in memory until you disconnect, even after you turn off Live. Interrupted or incomplete transcripts and replies over 64 KiB are unavailable for reading.

If the planner is briefly unavailable before its first output, the built-in service can send the same screen and request to that planner once more. This can incur another charge. It checks the target and screen again and skips the retry if input is held, you interrupt or the service asks to wait longer than five seconds.

## Voice that stays on your Mac

In **Settings → Voice**, choose a downloaded model or connect your own Whisper server at `http://127.0.0.1:8178/v1`. Local recognition turns off Live. Whisper and SenseVoice accept a language hint for short commands.

After five minutes without a voice request, the built-in service releases the downloaded model from memory. It starts loading again as you speak. A short first request can take a little longer.

When the selected recognizer is unavailable, the built-in service can try one compatible model already installed on your Mac for recordings up to 25 seconds. Automatic language detection uses a multilingual Whisper backup. Choose Chinese, English, Japanese or Korean to make an installed SenseVoice model eligible. The original service may already have received the audio. Recovery uses no additional upload or download and leaves your selection unchanged. Turning off push-to-talk disables recovery.

For an optional last attempt, turn on **Settings → Voice → Retry with Apple Speech on this Mac** and grant Speech Recognition access. This requires a language that macOS can recognize on device. Automatic uses the Mac’s locale for this attempt. If a backup returns silence, retries end and the app shows the original error. The original target and confirmation checks still apply.

**Automatic** follows service settings. Demo and planners on this Mac (Ollama, LM Studio, vLLM or a loopback OpenAI-compatible endpoint) default to offline safety checks and typing. Choose a speech model to enable push to talk. **OpenAI (cloud)** explicitly sends audio to OpenAI. With a hosted planner, automatic speech can use OpenAI or DeepSeek. Live has separate controls and consent.

Quiet audio is valid. If the microphone stops delivering samples, push-to-talk warns after two seconds and closes after twelve. Repeat the full request if a partial recording was discarded. An active Live stream stops after a two-second microphone gap, a full audio queue or a failed connection. Check what already happened before starting Live again.

[SenseVoice Small](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) by Alibaba (iic, FunAudioLLM) supports Mandarin, Cantonese, English, Japanese and Korean. The optional 240 MB [ONNX conversion](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07) is maintained by k2-fsa. Review the [FunASR Model License](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE) before downloading. Each model has its own terms. Weights are separate from the app and its MIT license.

## What is remembered

- **Memory** is off on first launch. When enabled, the built-in service can send relevant recent requests and stated preferences to your chosen planner. In **Settings → Privacy**, save a preference such as “Reply in English” without starting a task. Check the app name or Screen scope above the field. Review expiry dates and delete individual entries there. To repeat a planned task in Background or Drive, say “Do it again” while its conversation is current. After stopping, reconnecting or making a private request, say the full request again.
- **Check a name before saving.** With Memory on and the built-in service connected, try “Call me Lin” or “请叫我小林”. Open the command box, correct the spelling in the full sentence and choose **Save** within 30 seconds. The card shows the chosen scope. Dismissing it leaves the old name in place.
- **Check a preference** by typing or holding the talk shortcut with the built-in service connected. Try “What’s my name?”, “我让你用什么语言回答？” or “Do I prefer dark or light mode?” For recognized questions, the command box shows your saved words, time and scope for up to 30 seconds. The planner is skipped. A cloud speech service still receives spoken audio if you selected it.
- **Repeated steps** is a separate opt-in. Turn on **Suggest repeated steps in History** and connect to one app in Private mode. After two matching successes in Background or Drive, expand the count in History to inspect or forget the suggestion. Ask “What do I usually do here?” or “我在这个应用里常做什么？” to check the most frequent steps in this app and mode.
- **Search in the shared app** with the built-in service and suggestions on. Keep Let it Cook’s own windows out of capture. Try `Search for "Swift UI"` or `搜索「iPhone 17 价格」` with a matching empty Search field and button. Keep the quotes. History can learn the controls once results are verified. It hides the term. Enter a new one, review both steps and confirm each attempt. Changed controls stop the run. An unconfirmed search may already have gone through.
- **History** stores local task titles, notes and timing separately. Input actions omit their text. Treat titles, workflow labels and notes as sensitive. Clearing history and clearing personal memory are separate actions.
- **Selection questions** use a read-only path. Turn on selection preview in **Settings → Privacy**, select text in a supported app and press ⇧⌘Space. Check the recipient and choose **Ask** to send the edited passage and your question. Each field allows 2,000 Unicode scalars. **Remove** clears both. Web search is separate. Neither path adds material to personal memory or turns an answer into a computer action.
- **Web sources** can have a link alone or a short search excerpt. Look for matching wording, a difference in figures or units, or no clear match. Check the source before relying on the answer. Missing evidence can offer one more search using your OpenAI key. Confirm separately to send the same query again.

See [Privacy and safety](SECURITY.md), [architecture and research notes](docs/design.md), [measurements](docs/performance.md) and the [wire protocol](protocol/README.md).

## Build and test

```sh
make venv            # development dependencies
make check           # repository checks, Python and Swift tests
make bench           # simulated speech tasks and local memory retrieval
make bench-speech    # installed SenseVoice model, local-stt extra and macOS voices
make dmg             # build and verify an Apple silicon disk image
make upstream-review # compare the reviewed upstream revision with main
```

The disk image bundles Python. Speech weights are downloaded separately when selected. A local image is ad-hoc signed unless release credentials are configured. It has no Apple notarization by default. See [Contributing](CONTRIBUTING.md) for build details.

## License

[MIT](LICENSE). This project includes software from [Freefall](https://github.com/walidboulanouar/freefall), copyright © 2026 Freefall contributors. The original copyright and permission notice are retained in the source and app bundle.
