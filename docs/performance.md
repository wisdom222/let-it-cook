# Performance and footprint

Measured on an Apple M5 Mac, Darwin 25.6.0, Python 3.12.14. Baseline [Freefall 9f629e4](https://github.com/walidboulanouar/freefall/tree/9f629e494186bab87a19731037c3d03981a15d91). The comparisons below describe a development snapshot of Let it Cook 0.1.0. The suites use synthetic data and no real accounts.

## On-device transcription

The speech benchmark synthesizes 160 short mono clips with macOS `say` at 24 kHz. Each language has two voices and two rates (155 and 215 words per minute). The 20 phrases include 16 direct intents, two stops, one negation and one compound command. Timing covers one warm call to the real recognizer, including resampling and decoding. It excludes speech synthesis, endpoint detection, planning and execution. Tests use CPython 3.13.18 and CPU inference on the same Mac.

| Recognizer | Language | Matched text | Stop recognized | Correct direct intent | Warm p50 / p95 ms |
|---|---|---:|---:|---:|---:|
| Freefall Whisper Small, auto | Mandarin | 43/80 | 6/8 | 34/64 | 1122 / 9934 |
| Freefall Whisper Small, auto | English | 76/80 | 6/8 | 62/64 | 1126 / 1637 |
| Whisper Small, language hint | Mandarin | 49/80 | 8/8 | 37/64 | 977 / 1167 |
| Whisper Small, language hint | English | 77/80 | 6/8 | 63/64 | 993 / 1165 |
| SenseVoice Small, auto | Mandarin | 78/80 | 8/8 | 62/64 | 31 / 49 |
| SenseVoice Small, auto | English | 76/80 | 6/8 | 62/64 | 31 / 44 |
| SenseVoice Small, language hint | Mandarin | 76/80 | 8/8 | 60/64 | 34 / 46 |
| SenseVoice Small, language hint | English | 78/80 | 8/8 | 62/64 | 31 / 43 |

Text comparisons ignore capitalization, spaces and punctuation. Intent comparisons pass every recognizer's output through the same Let it Cook grammar, a simulated Search button and a Safari context. A correct intent is a proposed action or a request to read a label. The benchmark never executes one. The Freefall rows use its original recognition code only. Other services in either app may perform differently.

A later run with the traditional Chinese phrases enabled accepted two more correct Mandarin commands with the same Whisper language hint, reaching 39/64. Both transcriptions spelled “打开备忘录” as “打開備忘錄”. The text scores and 63/64 English intent score stayed the same, with zero wrong direct actions on this set.

Switching from the upstream multilingual Whisper Small option to SenseVoice Small with automatic detection reduced median transcription time by about 36× in both languages. This comparison changes model families. Keeping Whisper Small and adding a language hint improved the Mandarin results more modestly. Recorded peak process RSS was 1,428 MiB for the original automatic recognition, 1,169 MiB for Whisper with language hints and 622–659 MiB for SenseVoice. These figures include the interpreter and loaded test audio. Model load took 0.49–0.56 seconds for SenseVoice and 0.63–0.84 seconds for Whisper.

In this set, all four runs produced zero wrong direct intents, zero direct actions on stops or negative examples and empty results on a cough and silence. Some requests missed the direct path. A real planner may still receive them. Automatic detection missed two of eight English stop requests on both recognizers. Double-press Esc for a direct stop. The clips helped tune the boundary padding and text normalization. Synthetic voices and a small vocabulary are limited evidence for real speakers, background noise and new phrases.

To repeat after `make venv` on Python 3.12 or 3.13, review the [separate model terms](../README.md#voice-that-stays-on-your-mac). The first three commands require downloads. The benchmark itself runs locally with Tingting, Meijia, Samantha and Daniel installed.

```sh
uv pip install --python .venv/bin/python -e '.[dev,local-stt]'
.venv/bin/let-it-cook speech-model install sensevoice:small
.venv/bin/let-it-cook speech-model install whisper:small
make bench-speech
make bench-speech SPEECH_MODEL=whisper:small
.venv/bin/python scripts/bench_speech.py sensevoice:small --auto
```

For the original recognizer, put the reviewed Freefall revision's `src` directory on `PYTHONPATH` and point `FREEFALL_MODELS_DIR` to the directory containing the same Whisper model folder. Run `.venv/bin/python scripts/bench_speech.py whisper:small --reference --auto`. The script flags wrong direct actions, actions triggered by negative or stop examples, and failures on three extra audio fixtures. Transcription misses are reported separately.

### Service startup and model installation

With the bundled CPython 3.13.18, 20 alternating pairs of fresh processes compared [f250276](https://github.com/wisdom222/let-it-cook/commit/f250276) with deferred speech and HTTP imports. Median worker import and exit took 59.1 and 34.0 ms before loading weights. The service reported ready at 96.3 and 86.5 ms, then completed a synthetic “打开 Safari” request at 101.7 and 91.8 ms from launch. Each run used a fresh owner proof, a generated frame, a local checker and a dry-run receipt. Median service RSS after the receipt was 43.0 and 39.7 MiB. This excludes GUI launch, cloud connections and real app input.

Seven paired offline reinstalls of SenseVoice Small verified both SHA-256 digests. Keeping validated files in place reduced replaced file sizes from 239,549,735 bytes to zero and median install time from 102.4 to 80.1 ms. The byte counts describe changes of inode. Physical disk traffic depends on the filesystem.

### Stopping during speech model startup

A separate client opened an authenticated dry-run WebSocket and requested Stop over the Mac control socket for 1.3 seconds during each launch. It waited 6 ms after each acknowledgement. The first request also checked for the Paused label. Five alternating pairs per model used the same bundled CPython 3.13.18 and installed weights. Counts vary because the client waits for a reply.

| Model and service | Replies | Over 50 ms | Median of per-launch maxima (ms) | Worst (ms) |
|---|---:|---:|---:|---:|
| SenseVoice Small, ac77419 | 653 | 5 | 267.76 | 276.86 |
| SenseVoice Small, helper | 829 | 0 | 0.80 | 1.16 |
| Whisper Small, ac77419 | 585 | 9 | 308.01 | 379.58 |
| Whisper Small, helper | 832 | 0 | 0.65 | 1.03 |

These are control acknowledgements while loading models. No screen, physical input, planner or active recognition was involved. In separate runs, transcripts matched exactly on 20 Mandarin and 20 English synthetic requests per model. A correction during an early SenseVoice request initially caused a reload on every trial. Letting the old result finish briefly and discarding it avoided all 20 reloads. After repeated recognition the summed macOS physical footprint grew by about 22–25 MiB across the service and helper in this test.

Push-to-talk now checks 30 ms windows as audio arrives. A probe fed 40 ms packets with speech only in the final 100 ms of a two-minute recording. Across five trials with early transcription enabled, median release handling fell from 27.7 ms at [e22c32a](https://github.com/wisdom222/let-it-cook/commit/e22c32a) to 0.2 ms on bundled Python 3.13.18. The recognizer was a stub. With early transcription off, the same check moves work into packet handling. A separate test with the installed SenseVoice model preserved all 96 synthetic English and Mandarin transcripts, including 64 correctly recognized stops and 32 other phrases.

### Releasing idle speech models

After 26 short recordings and two longer ones (7.6 and 14.5 seconds), the helper at [d6d9adf](https://github.com/wisdom222/let-it-cook/commit/d6d9adf) kept 679 MiB for SenseVoice Small and 1,250 MiB for Whisper Small. These are macOS physical footprint readings for the helper alone. With [idle expiry](../tests/test_speech_process.py), both children exited. All 28 transcripts per model matched the previous build, including misses. This comparison shortened the idle period to 400 ms. A separate SenseVoice run with the normal timeout released a 620 MiB helper after 300.01 seconds. The main service stayed open. A new helper recognized “打开备忘录” in 37 ms after release.

We also replayed 20 synthetic recordings at conversational speed in 40 ms packets, using SenseVoice Small, four voices and two speaking rates. We rotated the order of three conditions for each recording and timed release to transcript. The first-packet test began without a loaded model. The release-only test disabled the first-packet preparation. Early recognition was enabled throughout.

| Model preparation | Ready by release | Median wait (ms) | Longest wait (ms) |
|---|---:|---:|---:|
| Already loaded | 20/20 | 34.0 | 40.9 |
| First packet | 17/20 | 35.8 | 126.5 |
| At release | 0/20 | 520.6 | 626.5 |

All three produced identical transcripts. Three fast stop or cancel requests finished before loading completed. The direct keyboard stop remains available. This test excludes microphone startup, planning and app control.

### Switching Mac apps by voice

Run `.venv/bin/python scripts/bench_speech.py sensevoice:small --switches --auto` with the [listed voices](../tests/fixtures/voice-bench/switches.json) installed. This test generates 24 kHz audio and feeds 40 ms packets to the push-to-talk recognizer, including its early transcription path. It scores the exact app proposed by the direct command parser, without controlling the Mac.

| Request style | English, before → after | Mandarin, before → after | Wrong app | Other speech triggering actions |
|---|---:|---:|---:|---:|
| Short, e.g. “Switch to Calendar” | 57 → 57 of 60 | 48 → 48 of 60 | 0 | 0/96 |
| Polite, including traditional Chinese names | 28 → 28 of 60 | 30 → 42 of 60 | 0 | 0/96 |
| Extra voices and distractors | 50 → 50 of 60 | 3 → 5 of 60 | 0 | 0/120 |

The same 672 clips went through a local session and the Swift parser and executor with a simulated foreground process. Compared with [862a66c](https://github.com/wisdom222/let-it-cook/commit/862a66c), correct proposals rose from 216 to 230 of 360. The simulated Mac verified 113 activations and rejected the other 117. Each rejected task stopped without a second launch. No model planner ran. Real misses can reach the planner.

Traditional names sometimes transcribe in simplified script, such as “系統設定” becoming “系统设定”. Exact aliases helped. The extra Mandarin voices (Flo and Eddy) frequently produced unrelated words. Even the length of silent audio mattered. Full recordings produced six matches in that group, compared with five using early transcription. These synthetic samples helped develop the grammar and do not predict real speaker accuracy.

### Opening a System Settings page

Run `.venv/bin/python scripts/bench_speech.py sensevoice:small --settings --auto` with the [eight listed voices](../tests/fixtures/voice-bench/settings.json). Repeat without `--auto` for language hints. The 640 synthetic clips use the same packet sizes as the app switch test. The first three columns of results compare parsers on identical automatic transcripts. Only direct requests for the correct page count.

| Voices | [Freefall 0.5.0](https://github.com/walidboulanouar/freefall/tree/548a00995765f6f5c8c3d8b6a3b9ddf98026ba88) | [adfbbad](https://github.com/wisdom222/let-it-cook/commit/adfbbad) | Revised | Revised with hint |
|---|---:|---:|---:|---:|
| Samantha, Daniel | 87/96 | 87/96 | 95/96 | 95/96 |
| Karen, Moira | 87/96 | 87/96 | 94/96 | 95/96 |
| Tingting, Meijia | 0/96 | 80/96 | 94/96 | 94/96 |
| Flo, Sandy (Mandarin) | 0/96 | 14/96 | 14/96 | 16/96 |

Exact names such as “notification” and “隐私权与安全性” helped. Flo and Sandy often produced unrelated transcripts even with a language hint. The revised parser proposed no wrong actions on the 384 requests or direct actions on the 256 distractors in either run. A generic app proposal in Freefall does not count as a page match. This development set tested neither planner recovery nor actual window navigation.

### Reviewing a browser search

Run `.venv/bin/python scripts/bench_speech.py sensevoice:small --sites --auto` and repeat without `--auto`. The [256 synthetic clips](../tests/fixtures/voice-bench/sites.json) use 40 ms packets. A match requires the requested host and the decoded term, ignoring letter case. An incorrect term needs correction before approval. The test never opens a site.

| Voices | Exact, automatic | Wrong term | Exact, language hint | Wrong term |
|---|---:|---:|---:|---:|
| Samantha, Daniel, Karen, Moira | 55/64 | 5 | 56/64 | 5 |
| Tingting, Meijia | 26/32 | 0 | 28/32 | 0 |
| Flo, Sandy (Mandarin) | 1/32 | 3 | 1/32 | 2 |

Neither run proposed a wrong host or a site review on the 128 distractors. The remaining requests had no direct match. Unmatched phrases can reach the planner. These examples informed development. Recognizing “搜寻” as a whole word fixed 14 terms on the automatic transcripts. Rejecting a second action even when “再点击” became “在点击” removed four false reviews. English speech still produced “swiftqi” or “swifty” for “Swift UI”.

### Speaking one digit

Run `.venv/bin/python scripts/bench_speech.py sensevoice:small --digits --auto` for the [640 Mac speech clips](../tests/fixtures/voice-bench/digits.json). Both sets informed development. The test scores key proposals after 40 ms audio packets, before review. A different action such as scrolling counts separately from a key press.

| Language | Correct keys at [bcfb624](https://github.com/wisdom222/let-it-cook/commit/bcfb624bbcec103f7805ff19131fc223725feb22) | Revised | Wrong key for a digit | Key proposed for other speech |
|---|---:|---:|---:|---:|
| English | 20/160 | 131/160 | 0 | 3/160 |
| Mandarin | 0/160 | 113/160 | 0 | 0/160 |

“Press send” became “press end” twice and “Press seventy” became “press 7” once. With language hints, 242/320 digit requests matched and 2/320 distractors produced key proposals. Misses can still reach the planner.

A second test sent the same audio through a local Drive session with automatic recognition and a Swift event recorder. A simulated user approved only the intended key. All 244 matches produced one key down and one key up each. All three refusals stopped before input. Changing the simulated foreground process after approval blocked all 244 attempts in a separate run. No real keys were posted. A user can still approve a misheard key.

### Asking about memory by voice

Run `.venv/bin/python scripts/bench_speech.py sensevoice:small --memory --auto` and repeat without `--auto`. This set synthesizes 160 clips with the same four voices and two rates. It tests recognition and the direct question parser. It never opens a user's records or calls a planner.

| Language and recognition | Correct category | Wrong category | Lookups on other utterances | Warm recognition p50 / p95 ms |
|---|---:|---:|---:|---:|
| Mandarin, auto | 40/40 | 0 | 0/40 | 37.5 / 55.1 |
| English, auto | 38/40 | 0 | 0/40 | 35.9 / 53.5 |
| Mandarin, language hint | 40/40 | 0 | 0/40 | 39.0 / 70.9 |
| English, language hint | 38/40 | 0 | 0/40 | 42.2 / 65.3 |

The clips ask for a name, a reply language, an appearance preference or a frequent workflow. Distractors include negations, compounds, statements and questions about other people. Both settings missed the same two English clips. One decoded “light” as “like” and one ended in “this a” instead of “this app”. The parser avoids guessing which record to display. Unmatched requests can follow the normal planner path. Speech recognition could drop a negation in other recordings. A zero count here is limited to these synthetic clips.

### Classifying a spoken preference

A separate development probe used 24 English and 24 Mandarin statements with two macOS voices per language (Samantha, Daniel, Tingting and Meijia), each at 155 and 215 words per minute. SenseVoice Small ran without a language hint. The Swift classifier saw the same 192 transcripts at [7bb4cf2](https://github.com/wisdom222/let-it-cook/commit/7bb4cf27697044fe1767777c89468de9e6c90856) and after the change. The probe inspected which preference the Mac would update before review. It did not save anything.

| Intended category | Earlier | Revised |
|---|---:|---:|
| Name | 27/32 | 31/32 |
| Reply language | 7/32 | 29/32 |
| Appearance | 6/16 | 11/16 |
| Skip memory | 32/32 | 32/32 |
| Other, including calls, questions and compound requests | 44/80 | 80/80 |

The sample informed the rules. Each recording counts once. Categorization rose from 116/192 to 183/192. Only 23/32 name transcripts matched the original words after ignoring punctuation, spaces and capitalization. Examples include Lin becoming Lynn and 小林 becoming 小玲. These data cover synthetic speech and a narrow vocabulary. A correct category gives no guarantee about the spelling of a saved fact.

A separate authenticated loopback check replayed the Samantha 155 and Meijia 215 clips for those two errors. In both cases the old preference stayed on disk until the test explicitly saved a correction in the Mac app state. Reloading the temporary file and asking again both produced the corrected spelling. Screen capture, input monitoring and planner access were disabled. This exercised the review path with simulated user decisions.

### Requests to skip memory

A separate set used Daniel, Karen, Tessa, Meijia and Tingting at 161 and 211 words per minute with automatic SenseVoice Small recognition. Each voice read eight requests to skip memory and twelve phrases about other people, calls and reminders. Each phrase was also tested as written. The [previous build](https://github.com/wisdom222/let-it-cook/commit/e920cf6c4a49c16189a5b89224a69f162ccc70af) recognized 40/80 spoken opt-outs and proposed eight name reviews for unrelated requests, including 叫我记得带伞. The sample informed the revised filters.

The Python filter and Swift probe agreed on all 200 transcripts after the change. A test recorded each request in a disposable directory, read back the file and checked the Mac History title and notes. All written opt-outs and 78/80 spoken opt-outs kept the text out of both places. Two recordings of 这个请求不要记 ended with 寄 instead of 记 and were eligible to be saved. None of the 120 spoken distractors matched a lookup or name review after the change. This test covers local filtering. A recognizer can still lose the user's intent. Planner input, action metadata and provider retention are separate. See [SECURITY.md](../SECURITY.md).

### Corrections during a spoken command

The same voices and rates as the opt-out test read 160 changes of mind, alternatives and compound commands plus 120 negations. We compared the same transcripts on [77fe3a4](https://github.com/wisdom222/let-it-cook/commit/77fe3a47c71d668cffb736f0b9a224f24cb6b1ff) and the revised grammar. These 280 clips informed development. A separate 120 positive clips used Moira, Samantha, Meijia and Tingting at 170 and 227 words per minute. The comparison used a Safari context and a synthetic Search button. It counts proposed direct actions before confirmation, application lookup or execution.

| Spoken input | Earlier direct matches | Revised direct matches | Revised requests to restate |
|---|---:|---:|---:|
| Corrections and alternatives | 63/160 | 3/160 | 99/160 |
| Negations | 0/120 | 0/120 | 0/120 |
| Ordinary requests, including planner tasks | 69/120 | 69/120 | 0/120 |

The three remaining proposals were to open “mail notes” or “mail nod notes” after the recognizer dropped or changed a word. On this Mac none resolved to an app in a read-only lookup. No application was opened. A matching name on a different Mac would produce a different result. Non-matches can still reach the planner unless explicitly paused. The table does not measure planner behavior or Live speech.

A later Background test used Tingting, Meijia, Samantha and Daniel at 168 and 217 words per minute. Each service received the same 544 SenseVoice Small transcripts. The harness intercepted direct actions, approvals and planning before execution.

| Development sample | Freefall 67d3757 | Let it Cook 7738e8f | Revised |
|---|---:|---:|---:|
| Negations and corrections paused before planning, of 248 | 0 | 65 | 248 |
| Direct proposals on those recordings | 8 | 0 | 0 |
| Correct direct commands in a simulated Safari context, of 136 | 38 | 101 | 101 |
| Whole-utterance stops, of 40 | 18 | 38 | 38 |

None of 120 comparison requests gained a pause. Four more Mandarin voices gave 700 usable clips, with four silent clips excluded. On 320 negations and corrections, the pause count rose from 14 to 110. Eleven transcripts were empty and 199 still reached the planning boundary. One “别点搜索按钮” became “搜索” with 99.8% average word-piece confidence. We kept the original speech threshold. A separate [text regression](../tests/test_point_and_name.py) checks quotes, control names and conditional wording. Unquoted dictation containing a correction can require restatement.

A second pass sent all 568 negations and corrections as 40 ms packets from the Swift client over a local WebSocket. Both app versions produced identical transcripts. No planner key, capture, microphone or input was enabled. With warm recognition, release to feedback for the first group took 32.01 / 46.63 vs 30.98 / 44.06 ms (median / p95). The extra voices took 32.48 / 58.27 vs 32.38 / 59.12 ms. These are synthetic bursts, with missing-key feedback for planner-bound requests. The change adds 34 runtime lines.

On a later set of 432 Mandarin negations and corrections, Freefall 67d3757, [fa9f704](https://github.com/wisdom222/let-it-cook/commit/fa9f704) and a four-line extension paused 0, 208 and 237 respectively. They received the same local SenseVoice transcripts. A damaged verb can still leave an exact app name or pointing target. The new check can only ask for a repeat. All 432 positive and comparison requests kept the same routing in both Let it Cook versions. No negation or correction produced direct input in any version.

In a Swift client replay at 155 and 215 words per minute, pauses rose from 124 to 140 for Tingting and Meijia, 38 to 48 for Flo and Eddy and 46 to 49 for the held-out voices Reed and Sandy. Each pair had 144 trials. The clients used the same final transcripts, with 19 empty and 176 still reaching the missing-key boundary after the change. Early and full audio gave different transcripts on 29 trials. Warm release to feedback took 32.17 / 65.11 and 34.20 / 67.96 ms (median / p95). No live planner or user input was involved. The clips were synthetic.

### Quiet speech after a pause

We compared [e7f2cec](https://github.com/wisdom222/let-it-cook/commit/e7f2cec) with a ceiling on the noise estimate after early transcription starts. Five macOS voices read English and Mandarin commands at 155 and 215 words per minute. We added a 480 ms pause and low background noise at two levels. Across 10, 20, 30, 40 and 47 ms packets, the old code kept the first transcript in 86 of 100 trials with a gradually louder second clause. The new code discarded it in all 100. Both reused all 200 early transcripts when the background stayed steady or rose by only 2.5 dB.

We then ran SenseVoice Small on the CPU with 40 ms packets. In 20 gradually louder corrections, direct proposals for the first command fell from 17 to zero. In nine transcripts the recognition missed a correction word. Let it Cook now requests clarification when two recognizable app launches run together without a clear conjunction.

We repeated the test with six other voices, different apps and rates of 178 and 226 words per minute. Each row counts local routing decisions. We used one of these results to refine how the app handles a misheard conjunction.

| Spoken intent | Trials | Earlier direct proposals | Revised direct proposals | Revised requests to repeat | Empty | Left to planner |
|---|---:|---:|---:|---:|---:|---:|
| Change the requested app | 72 | 12 | 0 | 35 | 1 | 36 |
| Open a second app as well | 72 | 9 | 0 | 3 | 2 | 67 |
| Open one app | 48 | 26 | 26 | 0 | 1 | 21 |

The remaining 36 corrections can still be misunderstood. The test stopped at routing and used no planner, live microphone or application input.

### Pointing and scrolling in Mandarin

Six Mac voices at 168 and 217 words per minute read 51 gestures, 20 negations and corrections and 20 distractors. On the same SenseVoice Small transcripts, the Freefall 67d3757 service proposed no local gestures. Let it Cook 50dde03 proposed 53 of 204 correctly for Tingting and Meijia and 5 of 408 for the other four voices. The [revised grammar](../tests/test_point_and_name.py) reached 163 and 11 respectively. A separate 32 clips using “半个屏幕” or “半个页面” all matched. These are development samples.

The Mac client sent those recordings and 63 window replacements to the local service in 40 ms packets. Both versions produced identical transcripts across 1,187 trials. The test used simulated windows, an accessible button, synthetic frames and a recording event sink. It checked the target, button, click count, wheel distance and post-scroll feedback. No microphone, real input, screen capture or planner was enabled.

* Correct direct completions rose from 58 to 206 of 644. All 63 window replacements stopped before input. Of 240 negations and corrections, 117 paused, 12 produced no speech and 111 reached the planner boundary. None triggered direct input.
* Three of 240 distractors produced incorrect scrolls, up from zero. Speech recognition changed “往上翻半夜” to “往上翻半页”. The text parser rejects “半夜”. In a separate 40-clip homophone stress test, 11 transcripts ended in a valid page command. No fuzzy spelling substitutions are applied.
* On the 58 shared successes, release to simulated completion took 31.90 / 38.51 ms before and 33.40 / 43.21 ms after (median / p95). With an accessibility table the 57 main-group clicks took 28.87 / 38.85 ms. With the table withheld, all requested confirmation and took 150.82 / 157.97 ms with an immediate test reply. The 120 ms wait for controls remains.

Across 35,221 text cases, all 8,960 previous direct matches kept their arguments and all 4,080 pauses were preserved. Median parsing of 48 existing Chinese gestures fell from 2.48 to 1.27 μs. The runtime changed by −17 lines. The measured benefit is coverage, with no demonstrated overall latency gain.

### Mac microphone processing

The client chooses the input device's sample rate and channel count, falling back to the node format if the hardware format is unavailable. Each converter reuses an output buffer while its required capacity stays constant. The chunker copies native little-endian samples in blocks. In a separate comparison with [Freefall 4ddb9ab](https://github.com/walidboulanouar/freefall/tree/4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee), 6,000 synthetic buffers at six rates (8–96 kHz), one or two channels and fixed or varying lengths produced identical converted samples and packets.

The benchmark feeds 1,280 buffers per run, equivalent to 27.3 seconds of audio. Three sets of 25 optimized runs per version used both run orders. The figures are the medians of the three set medians and the three set p95s, in milliseconds of processing time.

| Scope | Freefall p50 / p95 | Let it Cook p50 / p95 |
|---|---:|---:|
| 512 samples per buffer, 24 kHz mono, packetizing only | 18.77 / 20.23 | 0.095 / 0.097 |
| 1,024 frames per buffer, 48 kHz stereo, conversion, level and packetizing | 25.64 / 26.87 | 2.35 / 2.47 |

The combined path took about one eleventh of the previous processing time in this test. Saving about 23 ms spread over 27 seconds primarily reduces CPU work. It does not shorten the 40 ms packet interval or include device startup, recognition, networking or planning.

```sh
mkdir -p .scratch
swiftc -O -whole-module-optimization app/Sources/LetItCookClient/Audio.swift app/scripts/bench_audio.swift -o .scratch/bench-audio
.scratch/bench-audio
```

### Interrupted recordings

An offline Drive test joined “Do not” or “不要” to a request to open Notes, Calendar or Calculator. Four Mac voices at 155 and 215 words per minute gave 24 pairs, each tested twice. Each version received the same audio over a local WebSocket with warm SenseVoice Small, early recognition off and simulated acknowledgements. We supplied the same recognizer to Freefall. No planner key, actual app launch or real microphone was involved.

| Requests | [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d375713405aab12cea4bc5eadab121d822af71) | Let it Cook 8392122 | With continuity checks |
|---|---:|---:|---:|
| Correct direct commands on 48 positive requests | 24 | 48 | 48 |
| Direct commands on 48 intact negations | 0 | 0 | 0 |
| Direct commands on 144 broken recordings | 48 | 96 | 0 |
| Broken recordings sent for recognition | 144 | 144 | 0 |
| Release to rejection on broken input, median / p95 | — | — | 0.42 / 0.84 ms |

The faults were an odd byte after the negation, a missing prefix with a length mismatch, and a missing 40 ms packet. Freefall routed all 24 positive Mandarin trials to the unavailable planner. In Let it Cook, one intact “不要打开日历” transcribed as “不要大开日历” on both repetitions and also reached that boundary. These are fault injections. They cannot estimate how often a microphone or connection fails.

With the Swift app and local service connected, 800 injected transport faults ended with a repeat prompt, 400 client cancellations or capture problems stopped locally, and only 200 intact recordings reached a test recognizer. The client released every retry. In 210 separate Live transitions, a tone before acknowledgement appeared in 209 silent continuations before the fix and none afterwards.

Across 8,100 generated buffers at nine rates, all 11,340 packets and meter readings matched 8392122 byte for byte. Including sample-clock checks in the stereo test above raised median processing time from 2.34 to 2.46 ms per 27.3 seconds of audio. The change added 55 runtime lines.

### Audio conversion

The Live benchmark reads complete mono WAV frames and sends 40 ms chunks on demand. In a simulated 120-second run, peak traced Python allocations above the input fell from 5,912,193 to 7,476 bytes. Across sample rates, partial chunks and early stops, all 2,124 wire packets and 3,912 speech boundaries matched the previous implementation. In a separate CLI test, 48 pairs of synthetic English and Mandarin requests with pauses from 0 to 815 ms produced identical recognition inputs and 65 identical final transcripts. Sharing WAV validation, snapshots and metering removed 14 runtime lines.

For the standalone CLI, a simulated microphone thread sent 12,000 numbered buffers across four sample rates in order. With the event loop stalled for a separate burst of 12,000 buffers, peak traced allocations fell from 15,313,497 to 175,174 bytes. The CLI now stops on a backlog over five seconds, an overflow, a damaged buffer or an unexpected end. During early recognition it dropped all 180 faulty requests and kept 60 intact requests. In 20 simulated corrections it waited for a clear second request. These [input checks](../tests/test_mic_feedback.py) added 32 runtime lines. They used a fake recognizer and no microphone or Mac input.

The Mac sends 24 kHz PCM16 to the local recognizer, which expects 16 kHz floats. A fixed 3-to-2 conversion avoids building two time axes and interpolating in double precision. On the same bundled interpreter, old and new buffers matched byte for byte for 1,211 input lengths at seven rates, including clipped samples, odd byte counts and partial triples. Repeating the 160-clip SenseVoice set with both language settings gave the same text and intent scores.

| Synthetic 24 kHz audio | Alternating pairs | Median conversion time, before → after | Peak traced allocations, before → after |
|---|---:|---:|---:|
| 1 s | 500 | 138 → 13 µs | 907 → 126 KiB |
| 10 s | 100 | 1,308 → 115 µs | 9,063 → 691 KiB |
| 60 s | 30 | 9,211 → 840 µs | 54,376 → 3,816 KiB |

These measurements cover conversion only. The largest savings are in temporary arrays for long speech. The process also holds the recording, model and inference buffers. The short command improvement is a fraction of a millisecond.

For Live PCM16, a separate converter produced identical bytes for 12,030 packets across six rate pairs. Median time for a 40 ms packet at 24 kHz converted to 16 kHz fell from 97 to 26 µs.

### Audio processing with macOS Accelerate

The [native converter](../src/letitcook/audio/_pcm.py) works in blocks of at most 6,144 samples. We compared it with [Freefall 07f9462](https://github.com/walidboulanouar/freefall/commit/07f9462) and [61bc3a3](https://github.com/wisdom222/let-it-cook/commit/61bc3a3) on bundled Python 3.13.18. Across 13,500 buffers, including 1,500 tested on five threads, PCM output and levels matched the previous implementation. Cases included extreme samples, partial triples, odd final bytes in Live and lengths around block boundaries.

Median microseconds per call over 24 rotating batches after warm-up were as follows.

| Operation at 24 kHz | Freefall | 61bc3a3 | Accelerate |
|---|---:|---:|---:|
| RMS level in dBFS, 30 ms | 19.29 | 9.65 | 1.72 |
| Live conversion to 16 kHz, 40 ms | 77.46 | 21.44 | 2.88 |
| File conversion to 16 kHz, 40 ms | 21.15 | 20.88 | 2.81 |
| File conversion to 16 kHz, 15 s | 7,912 | 7,834 | 319 |
| Live conversion to 16 kHz, 1 ms | 2.26 | 1.16 | 2.13 |

Native call overhead costs time on tiny inputs. With a 120-second file, peak traced Python allocations above the input fell from 13.8 MB to 8.1 MB for file conversion and from 6.12 MB to 0.12 MB for the level check. The framework loads on first use. These figures exclude device I/O, transcription and model latency.

The [CLI detector](../tests/test_voice_snapshots.py) now retains up to 210 ms before the first voiced packet, plus the whole onset. In 528 synthetic cases over four rates, 22 packet durations and six lengths of leading silence, both baselines clipped the start of 192 recordings. All 528 kept the complete sound after the change. After a flush, 50 ms of fresh sound triggered a premature restart in 176 of 176 trials before and zero after.

For [Live frame pacing](../src/letitcook/live/agent.py), measuring every sample took 1.71 µs per 40 ms packet compared with 7.20 and 3.74 µs for the older estimates. The reference checks RMS above 1% of full scale over windows up to 100 ms. On 3,675 packets from 160 synthesized English and Mandarin clips at 155 and 215 words per minute, the older estimates flagged three extra packets. On 3,840 shifted packets near the threshold, they missed four and flagged five extra. When sound began after at least 100 ms of silence, both missed all 320 above-threshold bursts. The current check matched the reference throughout, including 320 quieter controls. These results measure when to refresh the shared screen. They do not measure recognition of human speech.

### Spoken captions

Advancing through the text once preserved all 63,719 visible updates across 3,000 generated replies. With simulated immediate playback, processing a long English reply in 2,500 chunks took 43.5 ms before and 0.73 ms after. For a Mandarin reply in 945 chunks the times were 6.1 and 0.39 ms. These timings exclude screen rendering and playback. An offline Mac audio engine also reproduced 4.8 million samples over 5,000 restarts without sending audio to speakers.

Seven [Live interruption cases](../tests/test_live.py) used simulated Gemini and OpenAI streams, including delayed and duplicate cancellation. Over 240 trials per case, Freefall 67d3757 and Let it Cook 8aa5141 each forwarded 1,680 stale audio packets and lost or mixed 720 subsequent replies. The revised service forwarded none and preserved all 1,680 new replies. PCM payload dropped from 26.61 to 17.74 MB. Processing one interrupted Gemini packet sequence took 50 / 61, 52 / 66 and 45 / 52 µs (median / p95). Median CPU times were 50, 52 and 44 µs with peak process memory near 39 MiB. The change adds 19 runtime lines.

A separate test sent 700 interruptions per build over a local socket to the Swift client and rendered the next buffer through AVAudioEngine offline. At 8aa5141, 400 buffers had wrong samples and 300 final texts were missing or incorrect. The revised service produced 700 matching buffers and captions, with no premature full caption. The test used synthetic data and no screen, model or microphone. It cannot measure how quickly a remote service detects speech or an output device falls silent.

The [cloud speech test](../app/Tests/LetItCookClientTests/GuideTests.swift) now withholds the rest of the audio until the first packet reaches the player. An injected stream also delivered bursts of 1, 2, 4, 8 or 16 packets and stopped from the first playback callback. At fb76c40, 240 of 300 stops and 240 of 300 immediate restarts handed a total of 3,120 extra packets to the recording sink. Checking cancellation before each packet reduced that count to zero. All 300 ordinary streams played in order on both builds. The standard fetcher normally yields one packet at a time.

We also paused a synthetic sink while another thread stopped speech. At [62b3633](https://github.com/wisdom222/let-it-cook/commit/62b36334f6df8d6412133d566ba8e87585125579) the flush overtook all 300 handoffs (100 each at 2, 4,800 and 14,402 bytes). Serializing the handoff with the flush prevented all 300 conflicts. In a separate offline AVAudioEngine run, stopping the engine with queued silence affected the first 960 samples after restart in 100 of 100 trials. Resetting the player node on restart produced 100 exact matches. No physical audio device, cloud voice or network was involved.

Reading PCM16 directly into the float buffer removed a temporary sample array. Converting 960 samples took 178 ns before and 43 ns after. At 2,400 samples the times were 315 and 114 ns. These are medians from 25 alternating pairs of optimized Swift batches of 2,500 and 1,000 conversions respectively, after two warm-up pairs. They measure conversion into a preallocated buffer with the level meter off. The [offline tests](../app/Tests/LetItCookClientTests/SpokenReplyTests.swift) check the optional meter and unaligned input.

### Live playback

The Mac limits echo matches by both the played sample positions and the completion times of their buffers. In 20,000 synthetic trials with irregular gaps, the previous check silenced 6,595 of 8,190 copies older than 400 ms. The revised check passed all 8,190 through unchanged. Both silenced all 11,810 recent copies. The [boundary tests](../app/Tests/LetItCookClientTests/LiveEchoTests.swift) include 20 to 40 ms packets, a gap between callbacks and a microphone packet spanning two buffers. This tests the timing of near-exact copies, without recording a microphone.

An offline AVAudioEngine and a loopback WebSocket replayed 140 sessions. At 6136069 the client returned all 280 attenuated playback packets. With the echo check it silenced 274 of 280 during concurrent Swift tests, then 280 of 280 on each of three isolated repeats. The fixture waited 18 ms for playback callbacks. All runs preserved the other 1,120 packets byte for byte, including unplayed audio, overlapping voices, short tails, interruptions and push-to-talk. The [tests](../app/Tests/LetItCookClientTests/LiveEchoTests.swift) use manual rendering with no hardware input or output.

On a separate set of 1,296 synthetic Mandarin and English samples, the [matcher](../app/Sources/LetItCookClient/LiveEcho.swift) silenced all pure copies at gains of 0.04 to 0.97 in either polarity and lags up to 400 ms. It preserved all 1,296 mixtures with a second speaker 24 dB below the reply. A reflection at 12% gain delayed by six samples reduced suppression to 4 of 1,296. This check is for near-exact feedback. It does not establish speakerphone performance. Optimized Swift took about 24 µs per 40 ms packet at the median with a full reference.

### Live text and reading

An offline probe sent 40 answers each at 48, 360 and 800 fragments. English, simplified and traditional Chinese, emoji and combining marks were split every 2, 4 or 6 Unicode scalars. Freefall 67d3757 and Let it Cook 2966450 retained only the last 400 scalars of all 80 long answers. With [byte offsets](../protocol/README.md), all 120 matched. At 800 fragments the serialized events occupied 7.97 MB, down from 65.83 MB in both earlier versions.

With a local WebSocket and Swift client, 32/96 answers matched before and 96/96 after. For 800 fragments in a burst, client elapsed time fell from 93.35 / 264.99 to 24.20 / 24.45 ms (median / p95), median process CPU from 130.37 to 41.69 ms, bubble updates from 801 to 2 and peak RSS from 45.72 to 42.22 MiB. The first update still took about 0.08 ms. Mixed old and new connections retained rolling captions. Another 3,000 generated replies produced 38,156 complete spoken prefixes. The change adds 102 runtime lines. These tests cover local delivery and layout with simulated events. They exclude model generation, network latency and on-screen paint.

### Missed and false voice stops

Run `.venv/bin/python scripts/bench_speech.py sensevoice:small --interruptions --auto` and repeat without `--auto`. The [challenge set](../tests/fixtures/voice-bench/stops.json) uses 40 ms packets and the push-to-talk recognizer. The short set pairs six stop phrases with 14 distractors per language at 145, 195 and 235 words per minute. The test sends no commands.

| Language | Detection | Recognized stops | False stops |
|---|---|---:|---:|
| English | Automatic | 76/108 | 7/252 |
| English | Language hint | 78/108 | 9/252 |
| Mandarin | Automatic | 36/36 | 0/84 |
| Mandarin | Language hint | 36/36 | 0/84 |

On short clips, “Stop now” scored 18/18 in each setting. “Halt” scored 0/18. The false stops were “stock” or “start” recognized as “stop”. This set deliberately includes sound-alikes. Press Esc twice for a direct stop.

On 600 additional clips, accepting explicit phrases like “Cancel this task” increased stops from 2/200 to 152/200 with automatic detection. Both versions also stopped once on 400 distractors (“Stock now”). The first voices scored 36/40 English and 34/40 Mandarin. With different voices and rates the scores were 76/80 and 6/40. A language hint raised the latter pair to 77/80 and 8/40, with two false stops. Some Mandarin clips lost the last word of “停一下音乐”, so “停一下” alone still does not stop the task.

For the standalone CLI, a local test supplied 30 ms chunks of synthesized speech plus 600 ms of silence through the voice activity detector. Daniel, Samantha, Tingting and Meijia spoke at 165 and 205 words per minute with automatic SenseVoice recognition. The stop callback fired on 30 of 32 English and 32 of 32 Mandarin requests. None of the 96 comparison phrases triggered it. Both misses were Daniel at 205. “Stop” produced no transcript and “Please stop” became “please scott”, which the offline check treated as a request. No planner or real input ran during this test.

The four `wait` groups add 396 clips. A Swift client sent each recording over a local socket in 40 ms packets while a simulated task was running. With automatic SenseVoice Small recognition, [00ee8a9](https://github.com/wisdom222/let-it-cook/commit/00ee8a9) stopped on 0/132 requests and 3/264 distractors. Checking the full request for phrases like “Wait, stop” and “等等，停止” and trimming digital silence produced 62/72 English stops, 27/60 Mandarin stops and 0/264 false stops. Three extra Mandarin voices accounted for all 33 Mandarin misses. These clips informed the change. On the original 1,086 clips correct stops rose from 265 to 267 of 346. False stops stayed at 8/740.

SenseVoice now skips consecutive zero samples at the edges before splitting long audio. With 24 synthetic commands per condition, adding five seconds of digital silence at the start left all 24 transcripts correct and reduced median warm CPU transcription from 78 to 25 ms. At 25 seconds the old split yielded an empty segment and lost all 24 requests. The new split recovered all 24. With no added zeros the medians were 22 and 23 ms. Background noise will usually prevent this shortcut. No microphone, planner or real app input was used.

## From speech to completion

Run `make bench RUNS=8 SEED=23`. For the baseline, run `python scripts/bench_speed.py --label upstream --runs 8 --seed 23` from that revision with its `src` on `PYTHONPATH`. Both runs use the same recorded speech fixtures, voice endpoint detector, simulated Mac application, 300 ms transcription delay, 1,200 ms planner first-token delay, 400 ms safety decision and 15% jitter. The simulation exercises the actual session, planner dispatch, safety checks and acknowledgements. It cannot measure live speech recognition quality, cloud model accuracy or real app responsiveness.

| Scenario | Baseline p50 / p95 ms | Let it Cook p50 / p95 ms | Planner calls per request, before → after | Successful runs, before → after |
|---|---:|---:|---:|---:|
| Type a query and press Search | 3056 / 3237 | 1392 / 1672 | 1 → 0 | 8/8 → 8/8 |
| Click Search | 2979 / 2982 | 1221 / 1264 | 1 → 0 | 8/8 → 8/8 |
| Read a named label | 2450 / 2605 | 830 / 872 | 1 → 0 | 8/8 → 8/8 |
| Scroll down | 872 / 888 | 874 / 891 | 0 → 0 | 8/8 → 8/8 |
| Find in a non-browser fixture | 4044 / 4137 | 4050 / 4141 | 1 → 1 | 8/8 → 8/8 |

Median completion was 2.20× faster for search, 2.44× faster for the button and 2.95× faster for reading a visible static label. The other timings are close to baseline. Reading the named label required no model frames. The two controls each reduced model-bound frames from four to one. The safety decision still sees a frame in this setup.

The historical Find and Scroll scenarios above changed internal state without drawing the result. The current fixture draws a Find field and includes it in the accessibility table. Scrolling moves rows after the simulated render delay. Two four-trial pairs alternated the previous and corrected fixtures against the **same** Let it Cook runtime at 4ba7d92 (Find only, seed 23). Median first action took 2,068 and 2,071 ms. Median completion took 3,974 and 2,633 ms. The older fixture made the service wait out its 1.5 second screen response timeout. This difference measures the fixture correction. Use one fixture version for both sides of any new comparison.

For search, the median interval between first visible feedback and the first action fell from 1,216 ms to 22 ms. This interval is `action_ms - feedback_ms` per trial in the JSON output under `.scratch/perf`. It excludes endpointing, transcription and all later work. That local improvement and these small trials cannot establish a fivefold improvement in overall capability.

### Keeping input on the intended Mac app

We replayed 690 Live and MCP requests through the bundled service with a simulated Mac. Both builds sent all 270 valid commands. The [prior build](https://github.com/wisdom222/let-it-cook/commit/8fa9d0b6d6d2ce80c243feee8090f346e6c1a628) also sent 420 clicks, double clicks, moves, drags and scrolls after a change in foreground, recipient or frame ownership. The new checks sent zero. Median time from the simulated status update to local dispatch rose from 2.92 to 3.62 µs on valid requests. These counts measure dispatch, before any client refusal or physical input.

A local socket connected the service to the Mac client with simulated foreground changes and an event recorder. All 400 current Drive actions and 320 current Background actions reached the recorder. The client rejected 1,200 stale Drive attempts and 1,920 stale Background attempts. In 240 additional Background cases the service already knew the keyboard recipient differed from the foreground browser and sent no shortcut. These tests exclude actual input, app response and macOS permission changes.

A browser check used the same setup with real Launch Services queries for six installed apps and synthetic process assignments. In each mode, 168 browser requests reached Safari or Chrome in the recorder. All 336 requests assigned to Mail, Xcode, TextEdit or Calculator stopped before input, as did 168 changes during lookup. All 288 explicit key requests and global shortcuts retained their usual behavior. Registration for both web schemes alone cannot prove what a shortcut will do in the current window.

### Checking the browser Find bar

The same 14 English cases ran 96 times per Python service with simulated Mac replies. They included a delayed confirmation, an explicit key request, stale or unrelated focus and switching away and back. Each request sent one chord. Each service processed 5,457,600 bytes of synthetic JPEGs with no planner calls.

| Service | Unsupported completions / 1,056 | Expected completions / 288 | Immediate replies p50 / p95 ms | Median CPU ms | Peak process MiB |
|---|---:|---:|---:|---:|---:|
| Freefall 67d3757 | 1,056 | 288 | 0.36 / 0.52 | 0.32 | 46.9 |
| [Let it Cook 270e897](https://github.com/wisdom222/let-it-cook/commit/270e897) | 1,056 | 288 | 0.36 / 0.55 | 0.31 | 47.3 |
| With a focus check | 0 | 288 | 0.39 / 0.54 | 0.35 | 47.3 |

Separately, a local Swift client and Python service replayed 1,296 requests in Background and Drive. An offscreen AppKit Find field supplied its role, subrole, placeholder and enabled state. The browser, focus, window tree and key delivery were simulated. All 72 valid transitions and 32 explicit chords completed, 1,160 uncertain actions stayed unverified and 32 non-browser recipients received no input. An unchanged view took about 380 ms including polling. Real browsers, unsupported languages and speech remain outside this test.

### Finding text in a Mac document

Each service processed 128 Background requests per condition in four languages or scripts. The harness reported a front TextEdit window. It mapped the planner’s single ⌘F command and the direct AX action to the same hidden AppKit menu item. Every run opened the native Find bar and moved the window’s first responder. Window identity, AX focus and the two 128 × 96 frames were simulated. Only the direct route ran the Swift menu checks. The planner and checker returned fixed answers. No network, real typing or model tokens were involved.

| Service | No added delay, p50 / p95 ms | 100 ms planner first token, p50 / p95 ms | Planner / checker images per request | Median Python CPU ms, no delay | Peak Python MiB, no delay |
|---|---:|---:|---:|---:|---:|
| Freefall 67d3757 | 6.65 / 7.71 | 123.69 / 128.07 | 2 / 1 | 1.03 | 46.0 |
| [Let it Cook 0e8fcca](https://github.com/wisdom222/let-it-cook/commit/0e8fcca) | 6.50 / 6.96 | 123.94 / 127.47 | 1 / 1 | 0.93 | 45.9 |
| Native menu | 8.72 / 9.44 | 8.49 / 8.89 | 0 / 0 | 0.73 | 46.0 |

The checks cost about 2 ms against an instant scripted answer. The gain depends on the avoided planner wait. Each service received 2,558 JPEG bytes per request. Model inputs used 4,010, 2,558 and zero image bytes respectively. The runtime grew by 183 lines.

Across 2,608 local socket requests in Background and Drive, 152 valid transitions completed, 1,296 stopped before input and 1,160 remained unverified. Those included 144 simulated timeouts after the menu opened. No action was repeated. A separate mock with 18 ms reads on a deep path returned in 18–27 ms after a stop scheduled at 5 ms, down from 210–243 ms in the first menu prototype.

With warm SenseVoice Small, 34 of 40 English and 66 of 152 Mandarin synthetic requests reached the menu. Tingting and Meijia accounted for 58 of 76, Flo and Eddy for 8 of 76. Release to completion on hits took 37 / 75 ms in English and 41 / 57 ms in Mandarin (median / p95). None of 312 distractors triggered direct input. Unmatched requests stopped at the missing planner key. This measures local recognition and routing. Live applications, human voices and planner fallback remain untested here.

### Verifying Save in a Mac document

An isolated Swift client passed [native menu requests](../app/Tests/LetItCookClientTests/FindMenuTests.swift) between a Python service and a hidden AppKit window. The fixture used the actual Accessibility close button and modified flag. It simulated the foreground process, AX transport, save handler and two 128 × 96 frames. Baseline key delivery called the handler directly for an enabled matching shortcut. Nothing reached a real app or wrote a document.

In 27 cases across four menu languages or scripts and two input modes, all three services completed the 16 normal or delayed saves. The scripted planner always requested ⌘S and its checker always predicted completion. Freefall and the earlier Let it Cook accepted all 200 cases without sufficient evidence. The native route blocked 120 before dispatch and marked the other 80 unverified after one attempt. Cases included a replaced document, disabled or remapped Save, a dialog, a missing mark and an edit that reappeared. These cases deliberately test an overconfident checker. They do not estimate everyday error rates.

Each timing cell covers 48 successful Background requests after two warm-ups. The first-token delay applied only to the scripted planner. The configured safety check still ran on the native route.

| Service | No added delay, p50 / p95 ms | 100 ms first token, p50 / p95 ms | Planner / checker images per request |
|---|---:|---:|---:|
| [Freefall 07f9462](https://github.com/walidboulanouar/freefall/commit/07f946267b24154658c5506bef07ae13e83a074e) | 1006.6 / 1008.9 | 1107.7 / 1113.0 | 2 / 2 |
| [Let it Cook 0075996](https://github.com/wisdom222/let-it-cook/commit/0075996) | 0.7 / 1.0 | 103.4 / 104.6 | 1 / 2 |
| Native Save | 30.2 / 34.6 | 28.2 / 34.3 | 0 / 1 |

Freefall waited one second for a second look after a shortcut. The native route polls the same document, starting at 20 ms and stopping after 1.2 s. This costs time against an immediate scripted answer. The timings exclude speech recognition, cloud latency and real disk I/O.

### Editing before Save

An offline comparison using the [session test fixture](../tests/test_input_target.py) exercised [3019fa1](https://github.com/wisdom222/let-it-cook/commit/3019fa1) and the version with edit-and-save checks. Each received the same 23 scripts in English, Spanish, Simplified Chinese and Traditional Chinese in Background and Drive. The 184 trials per version used synthetic frames and input receipts. The scripted checker generally assumed success, with separate trials for rejection, low confidence and a changed screen.

| Observed across 184 requests | 3019fa1 | With final Save checks |
|---|---:|---:|
| Valid requests with one edit, one Save and completion, out of 40 | 24 | 40 |
| Valid requests that skipped Save | 16 | 0 |
| Completions without enough evidence, out of 144 | 112 | 0 |
| Repeated edit or Save | 16 | 0 |
| Planner calls | 208 | 200 |
| Content checks | 200 | 80 |

With the checks, 112 requests ended unverified and 32 stopped. Waiting for a save can require an extra planner call where the earlier service accepted an unfinished task. A successful native save still needs a content check. These counts exclude safety scoring and measure orchestration only. They cannot establish accuracy on actual documents or live model latency.

### Checking a JSON value before and after Save

We ran 256 scenarios twice with a hidden AppKit window, simulated Accessibility responses, a menu handler and a recording input backend. Background and Drive each used four menu languages. The same build used either the ordinary Save checks or the additional named JSON requirement. The handler cleared a window’s edit mark without writing to disk.

| Scenario | Ordinary Save | JSON check |
|---|---:|---:|
| Confirmed valid saves out of 32 | 32 | 32 |
| Save actions sent in 120 cases with an invalid or unreadable target, document or value | 112 | 0 |
| Clean results in 104 other failures, including a changed value after Save | 8 | 0 |

A clean result alone describes the edit mark. The [session](../tests/test_input_target.py) also needs the property check for supported JSON requests. In 48 separate queue trials, four valid inputs reached the recorder, while all 44 changed targets or invalid shortcuts stopped before input. A separate comparison against Python JSON decoding with duplicate top-level keys rejected agreed on 10,876 synthetic strings, including 3,125 matches. These tests exercise routing and validation with fixtures. They do not measure real editor task success.

### Checking a tab change

Each service received 2,304 synthetic Background requests for next, previous and new tabs or the corresponding explicit chords. The 16 cases per chord ran 48 times. No model ran. Each service received 9,280,368 JPEG bytes and issued one chord per request. All kept the 288 matching immediate or delayed receipts and 144 explicit key requests. The other receipts included a wrong direction, old command ID, changed recipient, unrelated focus and wrong input route.

| Service | Unsupported completions of 1,872 | Matching receipt p50 / p95 ms | Median Python CPU ms | Peak Python MiB |
|---|---:|---:|---:|---:|
| Freefall 67d3757 | 1,872 | 0.35 / 0.48 | 0.30 | 47.6 |
| [Let it Cook 51363e2](https://github.com/wisdom222/let-it-cook/commit/51363e2) | 1,872 | 0.36 / 0.54 | 0.32 | 54.7 |
| With selection checks | 0 | 0.35 / 0.50 | 0.31 | 54.7 |

A separate local client and service test used [AppKit tabs](../app/Tests/LetItCookClientTests/FindBarTests.swift) with identical labels. It simulated window identity, Accessibility transport and input, with no real keystrokes or user apps. Of 3,782 requests, 350 completed, 672 stopped before input and 2,760 remained unverified. An immediate expected change took 4.00 / 5.96 ms in Background and 3.40 / 5.12 ms in Drive (median / p95). Explicit chords made no extra Accessibility reads. These measurements exclude real browser latency and do not establish which browsers expose standard tab groups. The change adds 140 runtime lines.

### Checking a scroll on the Mac

A local AppKit experiment rendered a scroll view offscreen, sampled each frame with the Mac client's `FrameGate`, and supplied the JPEG and metadata to a session with a simulated command acknowledgement. Two sets of 44 and 120 transitions informed the checks. On the second set, an early version recognized 58 of 60 scrolls and accepted 10 unrelated side-panel updates. The revised check considers both the changed region and how many thumbnail rows changed near the requested position.

With those checks fixed, a separate 1024 × 704 set varied text, contrast, viewport, step size, compression and pointer position. It included 60 list movements and 60 updates such as blinking cursors, buttons and unrelated panels. We alternated the [acknowledgement-only version](https://github.com/wisdom222/let-it-cook/commit/2b95ec1b2489a20ffa50ae2d1cca3b6f58f41296) and the revised version twice. Both recognized all 60 movements. The old version credited all 60 unrelated updates and the new version credited none. Median processing time for the movements was 0.85 and 1.13 ms before, 1.43 and 1.49 ms after. Frames in this test were already available at acknowledgement. It used a 12 ms timeout for negatives.

With `scripts/bench_speed.py --scenario scroll --busy-screen --busy-ms 60 --runs 5 --seed 23`, all five trials finished without a planner call. Median time from action to completion was 159 ms, including 150 ms of simulated rendering. A command with no visible response waits up to the configured response timeout (default 1.5 seconds). These checks measure visible change near a scroll. They cannot prove its direction or distance, or distinguish every animation from a scroll.

Four later AppKit sets included adjacent lists, blinking cursors, moving progress bars, dark backgrounds, wide margins and faint text. The service checked a synthetic acknowledgement and the Mac client's changed rectangle. Across 2,208 unrelated movements, [0fc3f07](https://github.com/wisdom222/let-it-cook/commit/0fc3f07512a0b20771a6e2f0a8630ac0f6207d14) credited all of them. Checking the column under the pointer credited none. Confirmed target movements went from 2,195 to 2,194 of 2,208. Most misses involved repeated labels or a narrow column of changing digits. All four sets informed development.

With the same column check, 12 alternating batches of 96 offscreen 1280 × 800 JPEGs compared full decoding plus separate scroll samples with sampling during validation. Median batch time per frame for receipt and comparison fell from 3.55 to 0.98 ms. Receipt alone took 1.81 and 1.01 ms. Exact repeats took about 12 µs in both. Eight distinct frames retain 125 KiB of grayscale pixels at this size, in addition to the original JPEGs. The app still uses the original images for planning and privacy checks.

### A spoken request through a simulated app

Another run at commit 20f6f80 replaced the 300 ms delay with warm, automatic recognition of each scenario spoken by macOS Samantha at 175 words per minute. The simulation used the same planner and safety delays, the push-to-talk endpoint at 100 ms after speech, and seed 23. All 20 PCM inputs matched across all three runs by SHA-256. Each scenario used one synthesized utterance with four noise tails. The app, action acknowledgements and cloud model behavior were simulated. The table gives median milliseconds from the end of speech to the simulated result.

| Scenario | Freefall Whisper Small | Let it Cook Whisper Small | Let it Cook SenseVoice Small |
|---|---:|---:|---:|
| Read a named label | 2,472 | 803 | 148 |
| Scroll down | 804 | 940 | 114 |
| Click Search | 3,222 | 1,320 | 529 |
| Find in a non-browser fixture | 3,996 | 5,964 | 3,342 |

All four trials in each cell matched the expected words and the fixture's result. The small sample and variable Whisper timing limit these comparisons. The fifth task required typing and submitting the case-sensitive name “Jev”. It passed only 1/4, 0/4 and 0/4 times respectively. The scripted planner sometimes typed the expected word despite incorrect speech recognition. These counted as misses. SenseVoice transcribed “jv” four times. A new field value matching that transcript could still be the wrong name.

Replaying all 12 search transcripts through the revised service stopped six with misplaced quotes. The other six displayed the recognized spelling. With the simulated user declining, none started a planner request, created a task or posted input. A person who approves a misheard term can still submit it. Synthetic latency tests approve confirmations immediately and exclude human review time.

### Six Mac voices against Freefall 67d3757

[Freefall](https://github.com/walidboulanouar/freefall/tree/67d375713405aab12cea4bc5eadab121d822af71) and [Let it Cook](https://github.com/wisdom222/let-it-cook/commit/273543791162ee7d24c6d9808c2bdd9bd9b0538e) each received 120 identical PCM inputs, checked by SHA-256. The five scenarios above used Samantha, Daniel, Karen, Moira, Rishi and Tessa, two rates (155 and 215 words per minute) and two seeded noise variations. Recognition ran on a warm CPU with automatic language detection and CPython 3.13.18. The planner, safety delays, Mac and immediate approvals were simulated. No human review time is included.

A match requires both the expected words (ignoring case, punctuation and spacing) and the expected result, including case for the search term. Times below are p50 / nearest-rank p95 milliseconds from the end of speech to completion for trials that matched in all three runs.

| Task | Common matches | Freefall Whisper Small | Let it Cook Whisper Small | Let it Cook SenseVoice Small |
|---|---:|---:|---:|---:|
| Read a label | 24/24 | 2923 / 3532 | 1227.5 / 1942 | 133 / 228 |
| Scroll | 24/24 | 1292 / 1599 | 1410 / 1890 | 286 / 309 |
| Click Search | 24/24 | 3436.5 / 3935 | 1484 / 2143 | 558.5 / 628 |
| Open Find | 20/24 | 2972 / 3468 | 2930.5 / 3498 | 1929 / 2060 |
| Search for “Jev” | 0/24 | — | — | — |
| Pooled | 92/120 | 2934.5 / 3884 | 1507 / 3317 | 308.5 / 2008 |

Both Whisper runs returned the same transcripts on all 120 inputs. On the 92 common matches Let it Cook used 20 planner turns and 84 model frames, down from 68 and 204. Median completion was 1.95× faster with Whisper and 9.51× with SenseVoice. The latter changes recognizer family. Both comparisons exclude every search trial.

Across all 120 inputs the word-and-result scores were 116, 95 and 92 respectively. The Freefall script always typed “Jev”, even though Whisper returned “Jev” once, “jev” 20 times and “Jav” three times. Let it Cook preserved the spelling in well-formed requests. Its one exact write ended without confirmation of the result. SenseVoice returned “jv” 17 times. These scripted scores cannot establish real planner accuracy. A separate Swift and Python trial verified that a simulated user could edit “jv” to “Jev” and approve the corrected term before submission. Human edits do not count as recognition successes.

### Checking the screen while a verdict is pending

The Mac service now checks the window identity and ordered control rows locally when a verdict arrives. A simulated verifier returned 0.99 in 912 cases covering early and explicit completion, partial tables and input timestamps. Both versions accepted all 144 stable views. When the view changed during verification, [e7b9b1a](https://github.com/wisdom222/let-it-cook/commit/e7b9b1abca6fc65f9c9006a2934a090627b80d8a) accepted 632 of 768 stale answers. The new service accepted zero. The prompts were byte-for-byte identical.

With 150 controls, checking a stable view and preparing the prompt once took 78.69 µs, down from 121.95 µs. These are medians of 16 alternating batches of 400 calls after two warm-ups on the bundled Python 3.13.18. The measurement excludes real model latency and capture.

### Checking a submitted search

On one Mac we replayed the same saved English search through each Python service with synthetic 480 × 320 frames, Accessibility tables and acknowledgements. Each build ran 48 repetitions of 12 cases in Private Background. The harness used a local test decider, no planner or tokens, and a 55 ms response limit. Only the new build consumes the simulated window check. A delayed result appeared after 14 ms.

| Service | Unsupported completions in 432 negative cases | Wrong terms submitted | Immediate result p50 / p95 ms | Delayed result p50 / p95 ms |
|---|---:|---:|---:|---:|
| [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d375713405aab12cea4bc5eadab121d822af71) | 432 | 48 | 0.96 / 1.25 | 0.96 / 1.35 |
| [Let it Cook 15bd367](https://github.com/wisdom222/let-it-cook/commit/15bd367) | 432 | 48 | 0.70 / 0.89 | 0.70 / 1.01 |
| With result checks | 0 | 0 | 2.68 / 4.18 | 19.35 / 21.89 |

Both earlier builds returned before the delayed result. All three reported completion on the 144 positive cases including explicit empty results. With checks, 96 wrong-field or failed searches stopped and 336 missing, stale, unchanged, unrelated, wrong-term or replacement-window results remained unconfirmed. Missing frames took 59.7 / 61.0 ms with the short test limit. The default limit is 1.5 s. The three runs used 7.37 / 7.37 / 7.17 MB of supplied JPEGs, peak process memory of 47.4 / 46.7 / 47.7 MiB and median CPU time per request of 0.87 / 0.62 / 2.81 ms. In separate continuous batches of 640 immediate successes per build, the new median was 0.77–1.06 ms. These are service measurements including harness work.

A second test used real Accessibility reads, writes and presses in transparent AppKit test windows over the Swift client’s local connection. It supplied gray frames and used a 150 ms test limit. Across 297 direct, reviewed and saved requests in English and both Chinese scripts, 81 results were confirmed, 54 requests stopped and 162 remained unconfirmed. All 270 presses occurred once. Immediate results took 21.9 / 39.2 ms including the fixture’s response. The test covers neither live screen capture nor recognition in arbitrary apps. A result rendered only as pixels or with an unfamiliar heading can remain unconfirmed.

We then delayed delivery of each press acknowledgement until the service had received both the result and a second identical frame with an unchanged table. The same isolated AppKit setup ran 162 requests per build. [ff48e37](https://github.com/wisdom222/let-it-cook/commit/ff48e37) lost the receipt and timed out on all 36 positive and 18 explicit failure cases. Checking the original read through continuous identical frames recognized all 54. Median / p95 time from request to outcome for these cases fell from 182 / 195 ms to 19 / 38 ms with the 150 ms test limit. Both builds left 90 inconclusive cases unverified, blocked 18 submissions after a changed field and pressed exactly once in the other 144. This measures one message ordering under a forced delay. It does not estimate how often this happens during typical use.

### Search while a footer moves

We repeated 1,152 Private Background searches per build with simulated Mac receipts, 128 × 96 masked images and four requests in English and both Chinese scripts. Direct commands and reviewed templates ran with two, four or seven intervening frames. The animation ran after typing, during button review or after the press. Tests included an animation that returned to the original image.

| Observation | [f1303bf](https://github.com/wisdom222/let-it-cook/commit/f1303bf) | [Checking the control rows](../tests/test_search_result.py) |
|---|---:|---:|
| Completed with the footer moving | 0/144 | 144/144 |
| Completed with identical frames | 72/72 | 72/72 |
| Pressed after a broken or changed view | 0/600 | 0/600 |
| Claimed completion with a bad result read | 0/336 | 0/336 |

Neither build repeated an action. A separate local WebSocket replay with `scripts/bench_speed.py` used 872 × 576 images, a 120 ms render delay, an animation every 60 to 250 ms and scripted safety checks of 70 to 250 ms. Completed animated searches rose from 4/24 to 24/24. All four static searches finished on each build. An unrelated change within the band of controls can still stop submission. These checks exclude live speech, physical input and real model latency. A further 24,000 generated sequences gave identical decisions on the ordinary whole-frame check.

### Learning a search without its term

On the same Mac with Python 3.12.14, four quoted requests included `Swift UI`, `M4 Mac mini` and both Chinese spellings of an iPhone price query. The Private Background fixture supplied 480 × 320 JPEGs, Accessibility rows and receipts. A scripted planner always typed the requested term, pressed Search and announced success, even after an incorrect write. This tests how much the service can verify independently. A real planner may respond differently.

| Short request | False completions / 320 | Submissions after a wrong write / 64 | Planner calls / 448 | JPEG bytes sent to planner | Immediate p50 / p95 ms |
|---|---:|---:|---:|---:|---:|
| Freefall 67d3757 | 320 | 64 | 512 | 2,123,040 | 1.08 / 1.18 |
| [Let it Cook db9db87](https://github.com/wisdom222/let-it-cook/commit/db9db87) | 320 | 64 | 448 | 1,835,456 | 0.83 / 0.94 |
| Quoted shortcut | 0 | 0 | 0 | 0 | 0.84 / 0.92 |
| Reviewed template | 0 | 0 | 0 | 0 | 0.77 / 0.86 |

Each path confirmed 128 positive cases including explicit empty results. The new paths stopped 128 wrong-field or failed searches and left 192 unrelated, missing or unattested responses unconfirmed. The longer two-step instruction already passed these checks at db9db87. It and the new shortcut each produced 128 reusable candidates. Replays produced none. The client still supplied 5.30 MB per 448 attempts on each new path, versus 5.58 MB on the two earlier short paths.

Timing uses separate batches of 500 immediate results per row with zero planner delay. Median CPU times were 0.97, 0.75, 0.78 and 0.71 ms. Peak process memory was 49.5–50.0 MiB. Eight extra trials per path gave median planner text counts of 1,330, 1,278, 0 and 0 using `o200k_base`. With a simulated 50 ms first-token delay, medians over 32 immediate results were 55.8, 57.1, 0.81 and 0.75 ms. These service timings include the fixture and exclude real capture, speech, human review and network latency. Planner counts exclude safety checks.

A separate Swift and Python test exchanged protocol messages over pipes, with simulated controls and no desktop input. Across English, simplified and traditional Chinese in Background and Drive, 840 verified tasks supplied pairs of independent examples. Of 420 reviewed attempts, 120 completed, 120 stopped and 180 remained unconfirmed. The harness checked History after writing and reloading it, withdrawal on failure or deletion, and omission of terms from summaries and files. The change adds 238 net runtime lines across both languages, including compatibility with prior plans. See [regression cases](../tests/test_routine_query.py).

### A search in a real macOS window

On the same Mac, a development harness linked the debug client to the local service and the project's FixtureApp. It supplied one 24 kHz clip of Samantha at 155 words per minute saying “Type maple into the search field, then press the Search button.” The bundled Python 3.13.18 runtime used warm SenseVoice Small. The harness approved only the expected term, denied planner calls and read back the field and result through Accessibility. Four blocks of 12 runs alternated the two builds in A–B–B–A order, clearing the field between runs. Both used Private mode and a 4 fps stream.

| Interval | f0a7ddd median / p95 ms | With a post-write snapshot median / p95 ms |
|---|---:|---:|
| Confirmed field write to button press | 236 / 308 | 89 / 127 |
| Supplying the clip to task completion | 333 / 409 | 187.5 / 232 |

All 24 searches per build returned successful native insert and press acknowledgements and the expected text. The new client asks for one fresh image if the window has yet to send a frame after a successful Accessibility write. It uses the same app filter, password masking and geometry checks as the stream. The two baseline blocks delivered 50 frames in total and the two revised blocks delivered 51. These timings exclude speech duration, human review and read-back. They measure one repeated phrase in one app. The preceding Freefall comparison uses a different test.

#### When a queued frame arrives during a snapshot

We repeated the same verified search against [7623218](https://github.com/wisdom222/let-it-cook/commit/76232187aca30b0d17aa8388df2c881b948c57e9). Each row covers four blocks of 32 in A–B–B–A order, 64 searches per version. In the first set we varied the delay after the empty field's Accessibility table arrived. In the other two we aimed for a collision with the next stream frame by supplying the clip 140, 147 or 154 ms after capture of the empty field, after the first trial in each block.

| Timing | Write to press, earlier → revised p50 / p95 ms | Clip to completion, earlier → revised p50 / p95 ms |
|---|---:|---:|
| Variable delay | 100 / 108 → 99 / 110 | 198.5 / 210 → 199 / 223 |
| Near a frame boundary | 103 / 341 → 97 / 115 | 200.5 / 433 → 193 / 232 |
| Same boundary test with idle heartbeat protection | 101 / 335 → 95 / 127 | 204 / 426 → 190 / 257 |

All 384 searches passed read-back. A stream frame captured before the snapshot request could arrive late, cancel the snapshot and cost another 250 ms at 4 fps. Preserving the refresh reduced long waits near that boundary. The variable-delay set showed no clear speedup. The final version also lets a due heartbeat proceed while a snapshot is outstanding. In its 64 boundary trials, one write-to-press interval exceeded 170 ms, including 179 ms in an Accessibility read.

#### A button request between a frame and its control list

A Mac client sent “Click the Search button” as soon as it sent each frame, before reading the new Accessibility table. The client used Private Background mode, a 350 ms heartbeat and the project's FixtureApp. A warm-up press set the result label to a stable value. We alternated the service from [be42df0](https://github.com/wisdom222/let-it-cook/commit/be42df09fdd3255f2f3ccacc17f23e690f0dbd30) and the revised service in A–B–B–A order with 24 requests per block. Neither service could call a planner.

All 96 requests arrived in that gap. The earlier service requested a planner 48 times. The revised one completed all 48 requests with one native button acknowledgement each, with median latency of 22.5 ms and p95 of 35 ms from sending text to task completion. A separate 12-request trial without warm-up completed 11 actions. It stopped once when the first press changed the result label. A task can wait up to 120 ms for a pending control list, then requires the same table and layout. These trials measure direct execution during a timing conflict. They exclude transcription and cannot measure what a planner would have accomplished.

### Following the shared window

The optional [frame guard](../src/letitcook/privacy.py) now counts brightness outside one or more windows in one masked histogram. Both builds matched an independent pixel count across 3,312 synthetic checks, including overlaps, clipping and pixels at the threshold. On three 1280 × 800 window layouts, median time per check including JPEG decoding fell from 3.91–4.17 ms to 1.05–1.58 ms. At 1920 × 1080 it fell from 7.88–8.41 ms to 2.09–3.21 ms. This guard supports isolated tests and pointer benchmarks. The Mac masks private windows before encoding.

On a Mac with one active display, the same FixtureApp window moved 80 points horizontally and 60 vertically, then back. Each version ran 12 moves twice, in alternating order with delays of 50 to 1,320 ms between receiving a correct frame and moving again. The timer measured from the Accessibility move to a frame with the correct new crop. The old-frame column counts all intervening frames with the previous crop.

| Private capture | Correct crops | Median ms | p95 ms | Old frames |
|---|---:|---:|---:|---:|
| [Periodic checks](https://github.com/wisdom222/let-it-cook/commit/b3496e6) | 24/24 | 652 | 1,005 | 20 |
| Check the mask’s window list before encoding | 24/24 | 193.5 | 323 | 0 |

Separate tests simulated switching between 1× and 2× displays, including identical output dimensions, a failed update, a move back, and late pixels and password scans. Physical multi-display behavior still needs a second monitor.

### Asking about a point

Each build ran 1,440 spoken Guide requests on the same Mac with a 1,280 × 800 synthetic JPEG, 148 or 149 Accessibility rows and a scripted recognizer. The timer ran from speech release through the task outcome, including simulated Mac checks and a loopback OpenAI-compatible service. Each of five groups had 288 requests.

| Build | Model calls | Full frames / control tables | HTTP body bytes | Name p50 / p95 ms | Crop needed p50 / p95 ms |
|---|---:|---:|---:|---:|---:|
| [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d3757) | 1,440 | 1,440 / 1,440 | 367,454,784 | 3.28 / 7.00 | 3.30 / 7.01 |
| [Let it Cook 7c985a7](https://github.com/wisdom222/let-it-cook/commit/7c985a7) | 1,440 | 1,440 / 1,440 | 367,665,024 | 3.04 / 3.64 | 3.05 / 3.57 |
| Verified point | 288 | 0 / 0 | 3,276,912 | 0.43 / 0.53 | 3.80 / 4.41 |

All 576 names and help messages came from the Mac. All 576 lost or replaced points stopped. Earlier builds answered those too. Cropping cost extra local time. Median CPU time for the crop group was 3.08 / 2.84 / 3.64 ms, peak process memory across groups was 92.8 / 73.4 / 72.2 MiB and median crop-group text tokens were 3,951 / 3,992 / 62 (`o200k_base`, excluding images and wrappers).

A separate Swift and Python socket test with simulated windows and speech gave 72 local and 144 cropped answers, 648 stops and zero inputs. In 144 stops the crop was already shared before the target changed. No remote answer quality was measured. In a scale experiment, Mac Vision read 304 of 456 synthetic English and Chinese labels at native size, 349 at 1.5×, 344 at 2× and 332 with a 640-pixel long edge. We supplied the language, ignored spaces and letter case and used these samples to choose a 288-pixel limit. Very small text remained unreliable. The app adds no OCR pass.

### Answering without a screen

On the same Mac, each Guide session had a synthetic 1,280 × 800 JPEG and 150 Accessibility labels. A loopback HTTP server recorded the actual requests to an OpenAI-compatible model and returned a scripted “OK”. We repeated 12 self-contained questions and six screen questions 48 times per service. Each took one request and generated no input. All 288 screen questions per build retained their image and controls.

| 576 self-contained questions | Frames / prompts with labels | Total HTTP body bytes | Text tokens p50 | Local time p50 / p95 ms | CPU p50 ms |
|---|---:|---:|---:|---:|---:|
| [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d3757) | 576 / 576 | 148,663,488 | 3,999 | 2.64 / 3.04 | 2.44 |
| [Let it Cook 7e4730f](https://github.com/wisdom222/let-it-cook/commit/7e4730f) | 576 / 576 | 148,765,440 | 4,039 | 2.48 / 2.81 | 2.29 |
| Text-only replies | 0 / 0 | 181,248 | 28.5 | 0.70 / 0.84 | 0.58 |

The local timer includes the fixture’s request parsing and image decoding. Peak process memory was 81.1 / 70.4 / 75.9 MiB. A separate count used `o200k_base` on message text only. It excludes image tokens and message wrappers. No remote inference, answer quality or capture savings were measured.

In 88 additional phrasings, the first pass routed 26 of 32 general questions and all eight explicit requests for no screen to the reader. Two of 32 screen questions and one of 16 commands also went there. The latter three now stay on their original paths. Both this set and an earlier set of 84 have informed the rules. An unrecognized question can still reach the screen planner.

### Reviewing selected text

At 95b9ad0 the command box showed two lines of a 49-line selection and named the configured model even when the connected service reported a different destination. With the editor, a 360-point-wide offscreen panel exposed the full passage and shrank from 444 to 356 points. A [layout test](../app/Tests/LetItCookAppTests/PopoverLayoutTests.swift) edits line 90 without changing the question.

Across 180 synthetic edits, the Mac payload builder, local WebSocket and simulated model agreed on every edited passage and question. Removed suffixes, source names and previous memory were absent. All 180 command-shaped answers remained text. Another 360 attempts with stale origins or web search syntax sent nothing. Local send-to-reply time was 2.68 / 3.44 ms (median / p95). The harness supplied a synthetic selection and sent prepared payloads directly. It excluded live Accessibility reads, authorized submission from another app, model generation and external networking. The change adds 57 runtime lines.

### Comparing search excerpts

At 60c5618 the same inline citation appeared for matching, missing, unrelated and numerically different excerpts. The [reader](../app/Tests/LetItCookCoreTests/WebLookupTests.swift) now distinguishes these cases. Three synthetic development sets passed after tuning for spacing, multiple quantities, abbreviations and adjacent references (768, 45 and 60 cases). These measure formatting and literal comparison only.

In optimized Swift, 100 parses of a 1,762-byte reply with six references took 0.09 / 0.09 ms before and 0.27 / 0.34 ms with comparison (median / p95). At 250,934 bytes with 32 references and distinct excerpts, 20 runs took 1.10 / 1.13 vs 35.69 / 36.62 ms. Very short sentences raised the latter to 82.25 / 85.01 ms. Peak process memory across the sets rose from 9.4 to 20.6 MiB. Identical excerpts are processed once per URL.

In 120 rounds with 48 offscreen view rebuilds the simulated sender received the expected 600 requests, including service errors. Double submission, unapproved follow-ups, early cancellation and old replies produced no extra requests. Public Wikipedia returned links. Paid responses, dialog actions and window transitions were simulated. The change adds 166 runtime lines.

### Inspecting the same view

Each service ran 960 two-turn Guide requests with a scripted planner, synthetic 1,280 × 800 JPEGs and a simulated Accessibility hint. Seven changes covered the display, scale, crop, number of windows, a replacement at the same bounds, a switch back and a change to the requested pixels. Both [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d3757) and [Let it Cook e8aa4d9](https://github.com/wisdom222/let-it-cook/commit/e8aa4d9) reused the old zoom and hint in all 560 changed cases. The revised planner reused neither. It retained the requested detail in the other 400 cases.

| Two local turns, p50 / p95 ms | Freefall | e8aa4d9 | View checks |
|---|---:|---:|---:|
| Four different regions | 10.33 / 12.43 | 10.33 / 12.30 | 4.14 / 4.38 |
| Same region four times | 11.17 / 13.48 | 11.29 / 13.54 | 2.88 / 3.10 |
| Animation away from region | 3.06 / 3.97 | 3.04 / 3.95 | 4.67 / 5.06 |

Second-turn image bytes fell from 220.9 MB on each previous build to 191.5 MB. Peak memory was 42.3 / 42.8 / 44.9 MiB. Median CPU time with four regions was 10.20 / 10.18 / 4.07 ms. Checking an animation costs an extra decode. All runs kept two planner calls per request, with no paid tokens, network access or real input.

A separate 288-request socket test changed the private window counter during simulated speech recognition. The service stopped 144 stale clicks, scrolls and pointer questions that e8aa4d9 let through. All 72 stable requests and 72 independent Tab presses still passed. A Swift test supplied replacement windows and checked the outgoing counter on identical pixels. Neither test measures how quickly macOS reports a window switch.

### Starting and stopping on the Mac

A debug Swift harness started a real local Python service with a demo planner on a free loopback port. Each comparison ran eight launches in each of four blocks, earlier then revised then revised then earlier. Start time ends at the launcher's ready result. Each trial also verified a listening socket and the selected planner before timing shutdown.

| Median of 16 launches per build | Earlier start / stop (ms) | Revised start / stop (ms) |
|---|---:|---:|
| Development checkout under load | 210.98 / 55.87 | 175.22 / 1.34 |
| Clean exports of [c22f48b](https://github.com/wisdom222/let-it-cook/commit/c22f48b) and [d712b35](https://github.com/wisdom222/let-it-cook/commit/d712b35) | 208.80 / 56.84 | 92.43 / 0.84 |

The revised launcher waits for the service to report both listeners ready and for the child process to exit on shutdown. The two runs used different working directories and system loads. These figures exclude app rendering and model loading.

In a separate test a simulated Live provider took 300 ms to connect. A real Unix-socket WebSocket sent Stop during that wait. Across two blocks of 12 trials, [fcfeacf](https://github.com/wisdom222/let-it-cook/commit/fcfeacf) reported Live on after Stop in all 24 trials, with median waits of 302.4 and 302.3 ms for the off acknowledgement. [c22f48b](https://github.com/wisdom222/let-it-cook/commit/c22f48b) had no late activations and medians of 0.141 and 0.127 ms. This measures local cancellation while connecting.

### First typed request

A loopback test connected the Swift client to the Python service and submitted a request for a Search button immediately after the handshake. The harness supplied a gray frame, a synthetic private-app control table and a dry-run acknowledgement. The 600 requests per build were split evenly across English, simplified Chinese and traditional Chinese. Half the trials sent two frames and an unchanged table update. At [1e629e5](https://github.com/wisdom222/let-it-cook/commit/1e629e5), all 600 reached the service before the table and failed for lack of a planner key. Waiting on the Mac for the matching table produced exactly one `press #1` for each request. No planner ran. Weak references showed zero remaining clients or capturers after each run.

For the command-line startup path, a second test varied the first frame delay from 1 to 143 ms, followed by a control read taking half as long and a one-second heartbeat. All 24 trials per build returned the correct command. From the connected callback to sending the text, the median fell from 1,574 to 75 ms and p95 from 1,576 to 230 ms. The previous client always scheduled a 1.5-second wait. The new client keeps that deadline only as a fallback when capture or controls are delayed. These are synthetic startup measurements. They exclude real screen capture, speech, inference and application response time.

### Sending Mac control tables

The Mac encodes each typed message once. In an optimized Swift build, all seven sample messages were byte-for-byte identical to the previous JSON conversion. Encoding a changed table of 150 synthetic controls took 3.30 ms before and 0.33 ms after. Eleven controls took 246 and 27 µs. An unchanged table took 15 and 4 µs. These are medians of 17 alternating batches after two warm-ups, with 6, 30 and 180 encodes per batch respectively. They exclude Accessibility reads and transport.

A separate loopback test compared [9ed968a](https://github.com/wisdom222/let-it-cook/commit/9ed968a486e4ee3a0dd12aa1c729aac76bf516bf) and the new client in debug builds. Each ran 864 first requests with 150 controls, split evenly across English, simplified Chinese and traditional Chinese. Half also sent an unchanged table. All requests found the current table and received one correct dry-run command. From the connected callback to task completion, median / p95 times were 10.10 / 15.02 ms before and 7.45 / 10.46 ms after. Each number is the median across nine alternating pairs of 96 requests. The test included simulated delays before publishing the frame and table. No real app or model ran.

### Connection reuse

The Mac WebSocket client at 3f996d6 held onto all 96 connection objects after 48 client closes and 48 server closes. A local echo service and weak Swift references measured this after releasing each client and draining the run loop. Finishing each URLSession with its socket reduced that count to zero. All 96 messages came back in both runs. A separate check repeated a connection before its handshake finished. Each of 32 replacements received one reply. Another 32 failed handshakes left no live clients.

A local HTTP server returned synthetic PCM, a cookie and redirects. The Mac cloud speech client received all 20 test streams on a single connection. The server saw no returned cookies and no follow-up requests from 20 redirected speech calls or 20 redirected key checks. These checks use synthetic data and do not measure provider response times.

A loopback HTTP/1.1 server returned the same tiny synthetic response for 32 consecutive calls per adapter. Three pairs of runs alternated the order of commit 70ee242 and the pooled version. Both had proxy bypass set for 127.0.0.1. Peers used 32 distinct connections in each earlier run and one per adapter in each revised run. These are the medians of the three warm p50 values, omitting the first two requests in each run.

| Client | Earlier ms | Revised ms |
|---|---:|---:|
| OpenAI Responses | 2.895 | 0.456 |
| OpenAI compatible | 0.749 | 0.472 |
| Jev | 2.790 | 0.446 |

This isolates Python HTTP handling and local connection setup. It excludes TLS, inference, internet latency and screen capture. [The loopback regression](../tests/test_http_client_loops.py) checks connection reuse and blocks server cookies between calls. Once a terminal event is received the stream reader allows at most four trailing lines and a 20 ms timeout to recover a reusable connection. The first text chunk is still delivered immediately. A provider can close a socket or prevent reuse.

### Starting the Codex planner

On the same Mac, a Python client sent 13 dry-run tasks over a Unix-socket WebSocket to a warmed service. Each build ran four blocks in alternating order. From submitting text to the first command, [b21e103](https://github.com/wisdom222/let-it-cook/commit/b21e103531cdeb008daacf927e44ca80d8a54ca9) took 38.93 ms at the median and 50.35 ms at p95 across 52 requests. Checking the running process took 1.17 and 6.92 ms. Both versions used the [local CLI stand-in](../tests/codex_stub.py) and simulated acknowledgements. These numbers exclude real Codex inference, network latency and macOS input.

Each block used one app-server. Command-line feature and MCP discovery ran 14 times each before and once each after. The revised service checked both pages of the running server's tool status before every request. In four separate sessions held open for 1.75 seconds without approval, the earlier version read the stub's account status four times and the revised version never started the stub.

### Realtime connections on the Mac

We ran a TLS WebSocket server on loopback with a temporary certificate for its IP. Each run opened four warm-up connections, then 400 sequential and 12 concurrent connections. Four adapters took turns (OpenAI Live and Realtime planning, Gemini Live and Qwen Live). Each session had its own test key, text, PCM and image bytes. The timer covers connection setup through close, including the local server replies. A second timer measured when an already queued event loop callback could run.

| Service | Warm median ms | Warm p95 ms | Median callback delay ms | Certificate loads per process |
|---|---:|---:|---:|---:|
| [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d3757) | 3.19–3.23 | 4.00–4.32 | 2.01–2.04 | 420 |
| [Let it Cook b4d94f1](https://github.com/wisdom222/let-it-cook/commit/b4d94f1) | 3.11–3.15 | 3.83–3.96 | 1.99–2.01 | 420 |
| [Shared trust store](../src/letitcook/providers/_ws.py) | 1.01–1.06 | 1.21–1.28 | 0.072–0.078 | 1 |

Ranges cover two runs in opposite order. All 416 valid connections per run closed with the same decoded messages across versions. Each run also rejected four hostname mismatches. The first connection took 4.8 ms with the shared trust store, compared with 4.2–4.7 ms before. Moving that work off the event loop helps responsiveness even when initial setup takes longer. The measurements exclude internet latency, model inference and speech recognition.

In a separate cold start with 24 simulated connections and an immediate stop for every second one, the revised client started 12 dials and completed 12 setups. Both earlier clients started all 24 dials and completed 12 setups. [Connection tests](../tests/test_http_client_loops.py) cover independent headers and cancellation. [Live tests](../tests/test_live.py) stop and restart during setup, queued sends and receipt of late events.

### Gemini Live handoff

A simulated WebSocket took 4 ms to open and 3 ms to acknowledge setup. Thirty rotations after one warm-up measured the interval from acknowledgement to sending audio waiting for the new connection. A 100 ms polling loop took 93.2 ms at p50 and 93.6 ms at p95. An event fired on setup completion reduced this to 0.052 ms and 0.112 ms. This isolates local scheduling. Network delay, inference and speech recognition were excluded. Separate tests stop the session during teardown or setup and verify that waiting audio is discarded. The live capture path skips frames received during rotation.

### Ordered images in a Gemini Live planner turn

A loopback WebSocket accepted setup, checked the image bytes in order and returned fixed text, without TLS, compression, a model or a real key. Each trial used a fresh connection. Two blocks per version ran in reverse order, with a warm-up excluded from each block. The numbers are the two block medians for the entire request through connection close.

| Payload | Trials per build | [3aa8c1f](https://github.com/wisdom222/let-it-cook/commit/3aa8c1f) (ms) | Revised (ms) |
|---|---:|---:|---:|
| 50 KB screen and 9 KB zoom, one reply fragment | 16 | 1004.5, 1003.3 | 0.89, 0.99 |
| 50 KB screen, 256 reply fragments | 64 | 21.2, 20.2 | 2.71, 2.69 |

The first test removes a one-second video pacing delay from a text question. Both pictures are in the same user turn. Realtime voice still has a one-frame-per-second video cap. The second test removes two local tasks per incoming fragment. [Offline tests](../tests/test_gemini_providers.py) check ordering, audio pacing, cancellation and reconnects. These measurements use synthetic bytes and cannot establish model accuracy or internet latency.

### Finding Live controls

The [label tests](../tests/test_live.py) pair 16 English and Chinese requests with a similar control higher on the screen. These deliberately difficult cases include a search field and button with the same name, and a longer title starting with the same word. In [eac5289](https://github.com/wisdom222/let-it-cook/tree/eac5289), the local matcher picked the intended control twice, chose the other control four times and missed ten. The revised matcher selected all 16 correctly. This set measures those specific ambiguities, without a model or speech recognition.

| Controls on screen | Previous µs per lookup | Revised µs per lookup |
|---:|---:|---:|
| 24 | 28.2 | 2.8 |
| 120 | 139.2 | 9.8 |
| 300 | 357.5 | 22.4 |

Each measurement is the median of eight alternating process pairs, 30 batches per process and 16 lookups per batch. The remaining rows are numbered buttons. A separate probe changed the screen 10 ms after a simulated Mac Accessibility query found nothing. The next query found the control. Across 16 trials per version, the median wait from frame arrival to resolution fell from 240.1 to 0.11 ms. This measures the polling delay alone.

On a real Mac, ten lookups in each of FixtureApp's main window, popover and menu gave 20 expected targets and ten expected misses. Archive followed the open container and the password field was absent. This check read the app's Accessibility tree without posting input.

#### Ambiguous controls and confirmation

We replayed 45 requests in 24 layouts using one hidden AppKit window. The test read native button and field cells, supplied simulated display geometry and dialog context, and routed the same Swift AX replies to each service in Background mode. The Swift parser checked the coordinates against the fixture. The test declined every prompt. No input went to the desktop.

| Service | Intended clicks / 594 | Correct stops / 341 | Required prompts / 145 | Wrong or unapproved inputs | Median / p95 ms |
|---|---:|---:|---:|---:|---:|
| Freefall 67d3757 | 290 | 50 | 0 | 502 | 1.22 / 1.67 |
| Let it Cook 2233522 | 462 | 146 | 0 | 354 | 0.94 / 1.16 |
| With control checks | 594 | 341 | 145 | 0 | 1.00 / 1.47 |

An incorrect input can also count as a missed click, stop or prompt. The cases target known failure modes, including similar names, disabled rows, duplicate buttons, ordinals, a trash icon and a deletion dialog. We added two Chinese gesture forms and the British English “Move to Bin” rule after an initial run. Times span the tool call, local AX exchange and simulated receipt or refusal, with retry waits disabled. They exclude speech recognition, model calls and real app response time.

A second set of 540 requests caught 24 misses. The fix recognizes a button titled “Copy Link” and the Mac search role with a custom placeholder. After those fixes a third set of 1,080 requests produced 546 correct clicks, 389 stops and 145 prompts. The same fixtures and simulated environment limit how far these results generalize.

A separate replay extended the [matcher tests](../tests/test_live.py) to 407 constructed cases. Across 25 shuffled passes, median / p95 lookup time was 7.46 / 23.62 µs for Freefall, 8.29 / 19.67 µs for 2233522 and 3.83 / 8.29 µs with the checks. In a grid of 300 buttons, finding “the second message” took 365.5, 347.7 and 72.1 µs respectively. “The Archive button” took 424.2, 30.9 and 31.4 µs. These are medians of six process medians with alternating order, 110 calls per request and process. The change added 128 runtime lines.

### Checking the result of Live input

Each service ran 28 [screen check](../tests/test_live.py) scenarios 20 times in Background mode on one Mac. A simulated app sent 240 × 168 JPEGs and input receipts. The verifier was scripted, including wrong question names, malformed scores and an unknown verdict. All three kept 80 supported yes and 20 supported no answers. A separate dry run produced the same decisions.

| Service | Unsupported yes / no | Verifier calls | JPEG bytes to verifier | Ready result, median / p95 ms |
|---|---:|---:|---:|---:|
| Freefall 67d3757 | 440 / 20 | 560 | 720,720 | 1,205.43 / 1,207.38 |
| Let it Cook d327969 | 420 / 20 | 560 | 720,720 | 1,203.83 / 1,205.83 |
| With input and capture times | 0 / 0 | 420 | 540,540 | 0.47 / 0.82 |

The timing column uses 24 separate serial trials per build, from fixture setup through the answer. Median Python CPU times were 3.73, 1.97 and 0.42 ms. Both older versions waited the full 1.2 seconds even with a result ready. Delaying the capture metadata by 20 ms gave 22.90 / 23.10 ms on the revised version. A missing result can still take 1.2 seconds. No paid tokens or network calls were involved.

In 450 further trials, a tone triggered Live over a local socket. A recording event sink changed a hidden AppKit tab group. The test used the Swift client's command results, JPEGs of the control and a scripted verifier comparing them with the selected tab. It counted 150 correct selections, 30 wrong tabs and 270 unconfirmed outcomes, with one key chord per trial. Median / p95 from audio submission to a ready answer was 11.52 / 21.88 ms over 30 trials. These measurements exclude human speech, app permissions, physical input and model latency. The change added 79 runtime lines.

### Deciding whether to send the next key

A simulated Mac returned 192 combinations of English and Chinese text, quotes, backslashes and parentheses. Each of four operations ran with both positive and negative acknowledgements, for 1,536 cases per build. The [pointer](../tests/test_pointer.py) deliberately said “done” even after a failed substep. Half the drawings included the words “access denied error” in the label.

| Build | Extra keys after failed direct or pointer input / 384 | Failed drawings reported successful / 192 | Missed Insert errors / 192 | Correct successful flows / 768 |
|---|---:|---:|---:|---:|
| Freefall 0.5.0 | 150 | 0 | 36 | 522 |
| Let it Cook f55954b | 138 | 108 | 36 | 606 |
| [Dispatch results](../tests/test_live_act_limit.py) | 0 | 0 | 0 | 768 |

All six process orders gave the same counts. Successful two-key calls took 437.2, 196.1 and 196.8 µs respectively, measured as the median of six process medians. The cases stress receipt handling. They exclude real app input, speech and network latency and cannot estimate everyday failure rates.

### Waiting for a pointer gesture

We replayed 15 scenarios over a [local WebSocket](../tests/test_pointer.py) at 30 and 120 Hz, twice in each of six build orders. All three builds completed the 72 ordinary runs. The 288 other runs covered late acknowledgements, interruptions, changed views and mismatched or duplicate replies. Freefall 0.5.0 and [4ef0089](https://github.com/wisdom222/let-it-cook/commit/4ef0089) each passed 432 extra commands to the recording callback. With one gesture in flight the count was zero. A real safety gate or Mac could also refuse a command.

At 30 Hz, median single / two-click times were 170 / 304 ms for Freefall, 170 / 303 ms for 4ef0089 and 137 / 270 ms after the change. Delaying the first receipt from 3 to 200 ms made the revised two-click path slower at 336 ms versus 303 ms for 4ef0089, with six frames uploaded versus nine. The revised version waits for the Mac before asking for a second gesture. Times include the local handshake and exclude model inference and physical input.

### Interrupting Live input

We simulated Gemini Live with 12 English and Mandarin phrases, four packet orders and three scheduling patterns, repeated 12 times. Each run replayed the same call ID. We counted entries into a recording action handler. The cases included a final transcript before the call, a delayed ending, missing speech events and a model reply ending between fragments. Spoken output was off.

| Build | Calls before the final words / 1,728 | Actions on stops, corrections, noise or negations / 1,152 | Ordinary actions delivered once / 576 |
|---|---:|---:|---:|
| [Freefall 0.5.0](https://github.com/walidboulanouar/freefall/commit/548a009) | 864 | 1,152 | 576 |
| [Let it Cook 9f38748](https://github.com/wisdom222/let-it-cook/commit/9f38748) | 864 | 720 | 576 |
| [With the transcript check](../tests/test_live.py) | 0 | 0 | 576 |

Another 288 trials used the Background dispatch path with simulated Mac buttons, key events and acknowledgements. In 192 cases requiring no input, the previous build sent 128 commands and the new build sent none. Both delivered all 96 intended actions exactly once. When the words arrived first, median time from the tool call to dispatch was 0.48 and 0.51 ms respectively. With 3 or 25 ms of injected delay, the revised path took a further 0.56 ms after a final marker or 0.57 ms after matching audio timestamps. These simulations exclude recognition, provider latency, physical input and visible results. A separate comparison of 3,960 Gemini chat, computer use and Live requests found identical serialized payloads after sharing the request builder.

A separate Realtime simulation delivered final transcripts before and after a tool call, with stale and unidentified packets mixed in. Both builds dispatched all 320 ordinary requests. In 560 cases with a stop, correction, noise or recognition failure, the [earlier build](https://github.com/wisdom222/let-it-cook/commit/6fc88f554f2a818503111ef8da807b7c8f2bd3b0) dispatched 432 calls. Waiting for the matching transcript reduced this to zero. If the transcript arrived first, median local dispatch took 21 µs before and 24 µs afterward over 516 runs on the bundled Python 3.13.18. When a transcript arrived late, the wait added its delivery time. There was no network or actual keyboard input.

We replayed 192 Live confirmations through the bundled Python 3.13.18 with a simulated Mac, a scripted provider and a gate that reviewed typing but allowed Tab. Half the prompts were approved and half declined. Extra Tab presses were in the same batch, already queued, received while the prompt was open or delivered as the answer arrived. Half the runs also replayed calls by ID.

[6fc88f5](https://github.com/wisdom222/let-it-cook/commit/6fc88f554f2a818503111ef8da807b7c8f2bd3b0) sent 248 of the 384 extra keys, including 56 after a refusal. With each confirmation limited to the displayed command, none reached the simulated Mac. Both builds sent the 96 approved lines and accepted all 192 fresh requests. This measures local dispatch under controlled event ordering. It does not estimate how often real models send overlapping requests.

Each configuration ran the same 26 [scenarios](../tests/test_live.py) 100 times on one Mac with a simulated Background client, scripted tool calls and a 240 × 168 JPEG per session. We counted extra commands after speech, explicit interruption or a correction. The first command in flight could still reach the client. All four configurations retained every expected command, including the new request after a correction and 700 ordinary control sequences.

| Configuration | Sequences with extra input / 1,900 | Extra commands | Ordinary pair, median / p95 ms | Process CPU s / peak MB |
|---|---:|---:|---:|---:|
| Freefall 67d3757 | 1,900 | 3,300 | 0.33 / 0.41 | 1.29 / 46.7 |
| Freefall with its duplex flag | 1,200 | 2,000 | 0.35 / 0.77 | 1.30 / 46.7 |
| Let it Cook 0bc95cb | 1,900 | 3,300 | 0.32 / 0.42 | 1.37 / 54.0 |
| With per-turn cancellation | 0 | 0 | 0.32 / 0.40 | 0.96 / 54.8 |

The ordinary pair measures tool receipt through two simulated acknowledgements. Process measurements include startup and all 2,600 trials. A separate 400-trial run over a local socket used 1,200 synthetic PCM packets and 38.1 MB of JPEGs of a hidden AppKit tab group. A recording keyboard sink saw 500 chords, one per interrupted sequence and two per ordinary sequence. In 50 speech-only interruptions with an acknowledgement pending, the service returned to Listening in 0.31 / 0.64 ms median / p95 from submission of the second tone. The local detector has no network delay. These measurements exclude physical input, human speech and hosted models. No paid tokens were used. The change added 28 runtime lines.

### Live audio during digital silence

The Mac still numbers every microphone packet. Live forwards at least a second of digital silence, or the configured end-of-speech interval plus 500 ms if longer. It then sends one zero packet every 30 seconds. A single nonzero sample resumes forwarding immediately. This does not mute the microphone or stop screen sharing.

In a local replay through the OpenAI, Gemini and Qwen adapters, two minutes of all-zero 40 ms packets at the default setting sent 28 packets per adapter, down from 3,000 in [31baf05](https://github.com/wisdom222/let-it-cook/commit/31baf05ed55680f3aa3e02582d25c0508d836bf2). Even one-bit background noise kept all 3,000. With 96 synthesized English and Chinese clips at three levels, all 2,041 nonzero packets retained their positions and converted bytes on each adapter. The local voice detector found the same 32 utterances at both 300 and 1,800 ms. The other clips were below its threshold. This measures local forwarding. No provider was contacted.

### Live frame pacing

With a synthetic backend capped at 1 fps, an idle interval of three seconds and one changed 80 × 60 JPEG already available, 20 concurrent sessions received voiced PCM 1.010–1.086 seconds after the previous frame. The frame cap had elapsed. From audio arrival to the next frame reaching the test backend, 100 ms polling took 67.5 ms at p50 and 101.9 ms at p95. Waking on speech or tool activity took 0.32 ms and 0.60 ms. In a separate quiet three-second gap the number of pacing checks fell from 31 to two. Waiting still lasts the full gap during silence. This measurement excludes screen capture, network and provider processing.

An earlier grayscale check matched Freefall 4ddb9ab on 1,008 synthetic inputs. Both could miss changes between colors of similar brightness. We tested 1,080 more pairs on six Mac buffer sizes, including portrait and narrow windows. Offscreen AppKit text, generated indicators, simulated window bounds and secure fields went through the Mac capture code. Both clients produced the same 2,160 masked JPEGs, forcing an idle heartbeat where necessary. Freefall and 8918355 shared the same sampling code.

| Second frame, crop support enabled | Freefall 67d3757 | Let it Cook 8918355 | Color sampling |
|---|---:|---:|---:|
| Visible updates detected before heartbeat / 648 | 107 | 107 | 640 |
| Detected including heartbeat / 648 | 108 | 108 | 648 |
| Updates sent for noise, identical or masked content / 432 | 0 | 0 | 0 |
| Receipt and comparison including crop, median / p95 ms | 2.21 / 3.81 | 1.12 / 2.13 | 0.57 / 1.83 |
| JPEG update bytes | 107,364 | 107,364 | 7,474,049 |

The eight delayed updates were one-pixel outlines. Detecting more changes costs more uploads. With whole frames the same 648 updates used 25,439,954 bytes. A separate replay through the OpenAI adapter with a simulated socket checked 432 crops and 144 declined sends. Every subsequent attempt used the last accepted view. No provider, real desktop or network was involved. These cases deliberately emphasize color changes.

At 1280 × 800 the first Mac color sampler retained 195,200 bytes, up from 40,960. Live keeps a 320 × 200 RGB reference alongside the accepted JPEG. In ten alternating runs per optimized build, the median time for a small edit fell from 64 to 54 µs and a full-screen change rose from 64 to 92 µs. The two checks together removed 12 runtime lines.

We repeated the 1,080 pairs against [683c012](https://github.com/wisdom222/let-it-cook/commit/683c012) with [four-pixel blocks](../app/Sources/LetItCookClient/FrameGate.swift) staggered across six rows at 1280 px. All 648 changes reached Live before the heartbeat, up from 640. Live sent none of the other 432. The 2,160 JPEGs matched byte for byte. The reference now uses 691,200 bytes. In eight alternating runs per optimized build on 1280 × 800 buffers, median comparison time went from 58 to 53 µs for small changes and 100 to 106 µs for full changes. An additional 10,976 generated edits on narrow, portrait and unaligned buffers had 36 misses before and zero after. Smaller marks can still fall between samples.

### Gradual changes on the Mac

We alternated all six orders twice with [Freefall 0.5.0](https://github.com/walidboulanouar/freefall/tree/548a00995765f6f5c8c3d8b6a3b9ddf98026ba88), [91f7b83](https://github.com/wisdom222/let-it-cook/commit/91f7b83) and the [per-channel check](../app/Sources/LetItCookClient/FrameGate.swift). Each optimized Swift process timed 200 calls after 30 warmups per case using 1280 × 800 BGRA buffers with 13 bytes of row padding and an unaligned start. Figures are medians of process medians in microseconds, excluding capture, masks and encoding.

| Frame | Freefall | 91f7b83 | Per-channel |
|---|---:|---:|---:|
| Identical | 53 | 158 | 68 |
| Red and green at equal luma | 55 (missed) | 158 | 71 |
| 73 × 47 edit | 123 | 158 | 71 |
| Full change | 179 | 165 | 89 |

The two Let it Cook builds also checked six sets of 216 [gradual changes](../app/Tests/LetItCookClientTests/FrameGateDriftTests.swift), varying the channel, row, stride and dimensions. Detection rose from 648 to 1,296. The old build missed reversals and slow fades interrupted by an animation. Neither flagged any of 216 changes within tolerance. Both caught all 10,976 earlier generated edits. These cases use sampled locations. Changes between samples can still escape detection. At 1280 × 800 the range buffer retains 1,382,400 bytes instead of 691,200, eliminating the second 691,200-byte allocation on every comparison.

### Encoding Mac heartbeats

Six orders of three optimized Swift builds timed [frame emission](../app/Sources/LetItCookClient/Capture.swift) on synthetic 1280 × 800 BGRA buffers. Each case took eight warmups and 60 timed calls per process. Entries are medians of process p50 / p95 in milliseconds. The fixtures supplied window lists and password masks. Timings exclude ScreenCaptureKit delivery, Accessibility scans, transport and model calls.

| Frame | [Freefall 0.5.0](https://github.com/walidboulanouar/freefall/tree/548a00995765f6f5c8c3d8b6a3b9ddf98026ba88) | [52b61c8](https://github.com/wisdom222/let-it-cook/commit/52b61c8) | Visible pixels |
|---|---:|---:|---:|
| Quiet display | 3.30 / 3.64 | 9.32 / 9.91 | 0.17 / 0.21 |
| One quiet private window | 3.31 / 3.68 | 8.81 / 9.55 | 0.18 / 0.26 |
| Two overlapping quiet windows | 3.37 / 3.70 | 9.04 / 9.95 | 0.21 / 0.28 |
| Quiet display with a masked field | 3.35 / 3.65 | 8.73 / 9.24 | 0.18 / 0.24 |
| Typing with a reported change | 8.64 / 9.32 | 9.10 / 9.63 | 9.10 / 9.49 |
| Different pixels on every heartbeat | 12.22 / 12.50 | 8.60 / 9.08 | 8.78 / 9.40 |

All eight cases, including changes outside a private window and a mix of layout changes and holds, matched on JPEG digests, mask checks and frame counts. The four quiet cases reused 67 of 68 JPEGs. Median peak process RSS was 64.7, 62.1 and 65.7 MiB respectively. The comparison stores at most one 1280 × 1280 BGRA image (6.25 MiB) in addition to one JPEG. On a separate 2,600-layout sweep, all 15,600 comparisons agreed with an independent per-pixel mask. See the [privacy and heartbeat tests](../app/Tests/LetItCookClientTests/QuietStreamTests.swift).

### Waiting for the latest Mac picture

Four alternating pairs of Python processes compared [f4c6bdf](https://github.com/wisdom222/let-it-cook/commit/f4c6bdf2a4c5603153852f2c2803bb6d9d73094a) with grouped notifications. Timings are medians of process medians. Each Live case used 32 synthetic 320 × 160 JPEGs and a fake backend. From replacing a pending JPEG with a fully described screen to backend receipt took 52.51 → 0.075 ms. Replacing it with 11 frames took 52.49 → 0.078 ms. The old path waited out the superseded frame's metadata allowance. This excludes capture, upload and model time.

With 64 readers on one event loop, a capture thread scheduled one callback per frame instead of 64. Its push took 39.31 → 1.96 µs across 100 trials. A single reader cost 1.38 → 1.67 µs. A separate producer yielded between frames and waited for a reader after every eighth frame. Across seven sets of 1,200 frames per process, delivery took 17.78 → 13.75 µs. The reader saw the current frame 50% → 100% of the time. Processing each frame promptly increased wall time per frame from 12.05 to 16.01 µs in this unpaced burst test.

A local WebSocket simulated a saved focus and press routine, including Mac control tables and acknowledgements. In 24 runs of each of 15 cases, correct action sequences and task states rose from 216/360 to 360/360. The old path sent 120 extra presses when a timestamp was missing or invalid or the first metadata arrived after eviction. It also stopped 24 times on a continuous JPEG-only stream. The new path allowed one 50 ms grace interval per step for that stream. Ordinary timed replies took 11.30 → 10.93 ms from acknowledgement to the next command, including simulated delays. There was no physical input or model call. See the [frame](../tests/test_frame_receive.py), [notification](../tests/test_frame_notifications.py) and [Live](../tests/test_live.py) regression cases.

### Correcting Live captions

We passed the Python service’s JSON events through the Swift client with capture and input disabled. In 1,056 synthetic trials we varied the playback setting, eight multilingual answers, six fragment lengths and eleven cases. The expected result was one complete answer or no reading card after cancellation, speech interruption or overflow. The [earlier build](https://github.com/wisdom222/let-it-cook/commit/a6abbdd710b7d1fc82781c2e038ea6d1514c9b9b) met that expectation in 384 trials and the corrected build in 1,056. The set deliberately includes dropped fragments, equal-byte edits, missing streams, late output and mismatched message IDs. Neither build repeated the full text on any of the 96 unchanged streams. This measures reply assembly, independent of speech recognition.

### Long Live sessions

A Python 3.12 probe fed 5,000 synthetic turns to the Live event handler. Each turn contained speech start and end, 12 user fragments, a final user transcript, 12 answer fragments and a completed turn. All 140,000 emitted events had the same combined SHA-256 digest before and after the change, including roles, final flags and text.

With `tracemalloc` enabled after agent construction, the [earlier implementation](https://github.com/wisdom222/let-it-cook/commit/675be87d8084a2b92aa912abce154e0175f28b89) accumulated 80,000 trace entries. It retained 36,579,250 additional Python bytes after collection. With detailed tracing reserved for the benchmark, two runs retained under 1 KiB each and peaked at 8,463 bytes. This measures allocations during synthetic event processing. It excludes preallocated objects, audio and video, provider connections, model memory and the Mac client. The [regression test](../tests/test_live.py) checks long fragments, tool counts and the five-message error limit.

### Waking a paused planner

Compared with [Freefall 4ddb9ab](https://github.com/walidboulanouar/freefall/tree/4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee), the recovery wait now listens for frame delivery even when it has a 100 ms fallback timer for Stop. In 50 paired trials a second synthetic frame was pushed after 1, 3, …, 99 ms on the same Python event loop. From just before `push` to the waiting coroutine receiving that frame, median / nearest-rank p95 were 50.7 / 102.2 ms upstream and 0.115 / 0.764 ms here. Scheduler load can affect either result. The measurement excludes capture, decoding, recognition, planning and input. Ordinary waits without a poll already used notifications. [Tests](../tests/test_frame_wait_budget.py) check both wake-up paths and the deadline.

The mid-turn watch also starts from the exact image in the planner prompt. It waits for frame notifications and gives Mac JPEGs up to 50 ms for delayed metadata. A decision still imposes a 100 ms pause before another upload. In 50 alternating pairs with an already described synthetic dialog arriving 1, 3, …, 99 ms after the watch started, the interval from pushing the frame to entering a fake decider was 50.03 / 95.63 ms with the upstream watch and 0.108 / 0.224 ms here (median / p95). This measures scheduling only. [Regression cases](../tests/test_replan_ax.py) cover changes during AX reads, capture holds, caret blinks and incomplete bounds.

### Stopping a stalled planner

In a local simulation the planner paused for 250 ms before sending more text. At [0417c5c](https://github.com/wisdom222/let-it-cook/commit/0417c5c0869f1b235b918efaca70f5dc6f13a11c) a refused action, dispatch error, user takeover and unexpected dialog each took about 253 ms to end the single turn. With interruptible reads the respective medians across 20 runs were 0.39, 0.31, 0.26 and 0.28 ms. This measures the artificial wait and local bookkeeping. The simulated keyboard recorded one Shift down and one release on refusal. A second check used 700 loopback HTTP streams including 100 normal completions. All connections closed with no pending tasks or extra input.

Regular turns can run directly in the caller. Only overlapping verification needs a separate planner task. Across 12 alternating pairs of Python processes, each with 90 measured runs per case, the median of medians went from 154 to 129 µs for a completion alone, 271 to 247 µs for four commands arriving one character at a time, and 1,020 to 1,009 µs for 60 moves and a completion. A simulated click with an immediate positive verifier went from 443 to 299 µs. These runs exclude real inference, screen capture and OS input. [Stream tests](../tests/test_stream_repeats.py) cover cancelled reads and [session tests](../tests/test_refused_retry_asks_again.py) check refusal and recovery.

### Limiting pending checks

The planner now keeps at most 12 commands outstanding, including a command waiting for approval. Longer plans advance as each action finishes. A takeover ends pending risk checks. After a completion line the service still checks the stream for gaps, restarts and errors, while skipping the remaining command parsing.

Six alternating pairs of Python processes compared [68cdd40](https://github.com/wisdom222/let-it-cook/commit/68cdd404d5cfce32e3715c5160b650e86f4c31a3) with this change. Values are medians of run medians in ms. Peak Python allocations come from separate tracemalloc runs. The planner, input sink and screen responses were simulated.

| Plan | Earlier ms | Revised ms | Earlier peak KiB | Revised peak KiB |
|---|---:|---:|---:|---:|
| 8 clicks, 3 ms per risk check | 4.01 | 4.01 | 34 | 34 |
| First of 500 clicks denied, 3 ms checks | 6.48 | 4.02 | 1,325 | 52 |
| Completion followed by 3,500 unused lines in one chunk | 4.13 | 0.10 | 1,639 | 112 |
| Same reply in 23-character chunks | 5.36 | 0.79 | 158 | 65 |
| 1,000 allowed clicks with immediate checks | 11.89 | 14.72 | 2,743 | 547 |

Refusing the first click started 12 checks instead of 500. The all-allowed burst traded 2.82 ms for lower peak memory. In 12,000 seeded simulations of cancellation, takeover, refusal, delayed replies and failures, the revised service started no further input or checks after cancellation. [Streaming tests](../tests/test_stream_repeats.py) cover queue limits and [preview tests](../tests/test_gate_preview.py) cover late Mac callbacks. These results exclude recognition, real model calls and macOS input.

### Waiting for a planner action

The planner now shares each action's response wait with the Mac latency report. The wait starts after dispatch and can overlap the remaining model output. A frame captured before input cannot count just because its JPEG arrived late. If a qualifying frame arrives before the Mac acknowledgement, the service reports zero additional wait at acknowledgement. The app may already have spent time responding on the Mac.

With an unchanged synthetic screen and the default 1.5 s timeout, a click followed by two note turns and a completion check took about 6.01 s at [dde058e](https://github.com/wisdom222/let-it-cook/commit/dde058e8a777b759b1163e34509a92fa6ab6003d) and 1.50 s with a single wait. Adding another click took the revised run to 3.01 s. Both builds used a scripted planner, a simulated input backend and the final check. These cases deliberately exhaust the timeout. A screen that reacts promptly has little delay to remove.

A second simulation delivered a changed frame after every click for 120 turns of 12 clicks, then a completion turn. Across six alternating pairs of processes, the median of four-run medians fell from 130 to 109 ms. Peak Python allocations measured separately with tracemalloc fell from 3,963 to 3,074 KiB. Both builds emitted 4,321 timing reports. The revised run discarded all 1,440 completed wait tasks as it went. The probe excludes speech, real inference, transport and macOS input. [Timing tests](../tests/test_settle_race.py) cover reordered frames and interrupted capture.

### Session task updates

A local Python 3.12 probe created finished tasks with one note each, then added an active task. It timed 40 cycles of creating a task, publishing, adding a note, completing and publishing again, after two warm-ups. The sink accepted the encoded events immediately. Two blocks per build ran in A–B–B–A order. Ranges below are the two block medians. This excludes planning, speech, network delivery and rendering.

| Completed tasks at setup | f3add37 µs per cycle | Revised µs per cycle | SQLite pages in KiB at setup, before → after |
|---:|---:|---:|---:|
| 0 | 46–48 | 28 | 24 → 32 |
| 50 | 82–83 | 28 | 24 → 32 |
| 2,000 | 1,467–1,482 | 28 | 340 → 200 |

The service tracks pending task IDs and their first visible state. Across 19,927 seeded operations, the full visible state matched after each batch. The revised service omitted all 1,148 redundant updates.

The Mac now keeps immutable task snapshots and an index of open tasks on its session loop. The CLI keeps SQLite transactions for cross-process history. On bundled Python 3.13.18, 40 local sessions each ran 75 tasks with an immediate sink. Compared with [71b2163](https://github.com/wisdom222/let-it-cook/commit/71b2163), median session creation fell from 111 to 17 µs, the two-update cycle from 31.6 to 9.3 µs and listing 75 tasks from 105 to 20 µs. These timings exclude the socket and UI. A separate comparison with SQLite matched 250,000 seeded operations across 100 sessions. [Tests](../tests/test_task_queries.py) cover update order, late writes and rollback.

### Mac planner instructions

We counted system text alone with `o200k_base` over 256 combinations of coordinates, pointer support, a control list, Guide, language, client, drawing and capture of drawings. Total input fell from 226,752 tokens in [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d3757) and 227,008 in [Let it Cook 2735437](https://github.com/wisdom222/let-it-cook/commit/2735437) to 151,864. The new median was 780.5 tokens for acting and 375 for Guide. Each combination has equal weight. Screenshots, variable context and provider formatting are excluded.

Both older prompts suggested an element ID without a table in 32 cases. The [current test](../tests/test_platform.py) includes single-app restrictions too, with zero such cases in 512 combinations. A separate check substituted sample coordinates, names and IDs in the listed commands. The streaming parser accepted all 22,400 examples at two screen sizes, with no input action offered in Guide. Neither test measures model decisions or time to completion.

We also tested [Drive's foreground check](../tests/test_issue86_background_done.py) with a scripted verifier predicting success at 0.99. Of 26 mismatched names including Mail and MailMate, 25 were accepted at 2735437 and zero with the revised check. Of 17 matches including known aliases, Unicode spellings and folders shown by Finder, 10 and 17 were accepted respectively. These are selected simulated reports, with no apps opened. The instruction and verification changes together remove 48 runtime source lines.

### Completing the work after opening an app

We used a scripted planner, a verifier that always reported success, simulated Mac input and a new frame after every command. Twelve English and Chinese tasks covered calculations, searches, typing, two apps and an incorrect app or folder. Both Background and Drive used five first-turn endings with or without a premature `done`. In half the trials the planner could supply the missing action on its next turn. In the others it claimed success without acting.

| Version | Missing step delivered and task completed | Incomplete task called done | Calls including `step_done` |
|---|---:|---:|---:|
| [Freefall 0.5.0](https://github.com/walidboulanouar/freefall/tree/548a009) | 48/120 | 120/120 | 336 |
| [Let it Cook 507602a](https://github.com/wisdom222/let-it-cook/commit/507602a) | 48/120 | 120/120 | 240 |
| [Revised checks](../tests/test_planner_repeats.py) | 120/120 | 0/120 | 120 |

The test counted successful executor calls. It cannot establish that a real calculation or search produced the right result. The local check can veto a premature claim and ask for the missing step once. It leaves ambiguous requests and the final result to the regular checks.

### Repeated edits and completion checks

A scripted planner kept repeating a step for up to six turns. Each row covers 12 runs against [75feb15](https://github.com/wisdom222/let-it-cook/commit/75feb15) and the revised [planner loop](../src/letitcook/brain/loop.py). The app and input events were simulated. The Accessibility cases used the Mac session protocol with new control numbers each turn. Their early completion check was off. For the other cases a fake verifier scored completion at 0.1. The counts measure wasted work in these loops, without network or inference timing.

| Input pattern | Text writes before / after | Completion checks before / after |
|---|---:|---:|
| Same field, new Accessibility read shows the requested text | 72 / 12 | 0 / 0 |
| Same field, no value available | 72 / 24 | 0 / 0 |
| Field changes each time | 72 / 72 | 0 / 0 |
| Repeated typing followed by a claim of success | 72 / 24 | 132 / 12 |
| Type and advance with Tab | 72 / 72 | 60 / 60 |
| Type a line ending in Return | 72 / 72 | 60 / 60 |

With incomplete evidence an edit may still run twice. The next plan must check for duplicates. A skipped edit stops the rest of its batch so a later Return cannot submit the old contents. After a failed completion check the same pixels on a heartbeat cannot reverse that decision. A different view or resumed capture allows a fresh assessment.

If the newest screenshot still predates the last action after the response timeout, the run ends unverified. A frame captured after input but delivered before its acknowledgement still counts. Without a capture timestamp the service checks the JPEG send time before falling back to arrival time.

We replayed nine orderings of screenshots, control tables and acknowledgements 25 times each through the Swift client. [041f98a](https://github.com/wisdom222/let-it-cook/commit/041f98a) sent 50 button presses without a verified frame and started planning on 50 old frames. Waiting for the newest view and rechecking it after the control read eliminated both errors. Of 225 trials, 100 reached the intended button, 25 handed a fresh view to the planner and 100 stopped. A missing reply cost the full 95 ms test budget. The default budget is 1.5 seconds. The client used synthetic pixels and intercepted commands, with a scripted planner and no system input.

### Command parsing on the Mac

We sent 15,000 generated strings through Python quoting, command parsing and the Swift parser, comparing Unicode scalars with the original text. The sample deliberately overrepresents typographic quotes, combining marks, emoji, backslashes and whitespace. [0579a8e](https://github.com/wisdom222/let-it-cook/commit/0579a8e93ea070613609a5f4e7ac7b9ee9016452) changed 11,541 strings. The revised parsers preserved all 15,000. In a separate test with mixed LF and CRLF, the parsers agreed on line order, text, rejections and unfinished tails in all 3,000 streams split into 47,463 chunks.

An optimized Swift harness alternated builds for 16 pairs after two warm-up pairs. Median time to parse 1,800 lines containing moves, clicks, typed text, key presses, scrolls and completion messages fell from 13.6 to 3.3 ms. For one batch of 2,500 moves it fell from 20.3 to 4.0 ms. The parser examines only new bytes for line breaks. Most inputs in the app arrive as individual commands. These figures exclude the model, safety review, transport and event delivery.

Freefall [v0.5.0](https://github.com/walidboulanouar/freefall/commit/548a00995765f6f5c8c3d8b6a3b9ddf98026ba88) accepts mouse options copied with the brackets from a prompt. We replayed 9,429 synthetic lines through both parsers. The previous Let it Cook rejected all 2,016 valid examples in this bracket-specific set. Both revised parsers accepted those and rejected all 7,413 malformed or conflicting lines. Each accepted line also produced the same command after conversion to the Mac wire format. [Live tests](../tests/test_live.py) recorded the commands for simulated controls, including a denied deletion. These figures cover syntax and routing only.

The [key parsers](../tests/test_act.py) disagreed on 210 of 28,296 synthetic chords at [a7a2a8e](https://github.com/wisdom222/let-it-cook/commit/a7a2a8e03665b95d15a38106c9171a1598f5f523). Swift ignored a zero-width space in 168 cases and Python accepted line breaks in 42. Both now accept the same 22,664 and reject the other 5,632. Across 2,050 key and modifier combinations the [Mac shortcut rules](../app/Tests/LetItCookCoreTests/CompanionTests.swift) preserved labels, spoken names, Carbon flags and conflict messages.

For the 17,089 inputs with identical accepted results across all three builds, median Swift parsing time per chord was 1.17 µs in Freefall v0.5.0, 0.79 µs at a7a2a8e and 0.33 µs here. We used optimized builds, all six orders, and four timed batches after a warm-up in each run. This measures name resolution and syntax only. It excludes the keyboard layout, macOS hotkey registration and input delivery.

### Mac keyboard layouts

We queried 251 Apple keyboard layout entries through Carbon without selecting any of them. Each supplied the same 48 printable key requests with Command. For the [5c7b1a0](https://github.com/wisdom222/let-it-cook/commit/5c7b1a08479a6b7c73703d3735f34844032ac47b) comparison we used US as the fallback for non-ASCII layouts. Of 6,526 letter positions, 143 previously produced a different letter or symbol. All 6,526 now agree with the Command layer. Across all 12,048 cases, Swift and a Python backend using the captured translations agreed on 11,786 direct mappings, 190 shifted keys for which Command suppresses Shift in the translation, and 72 unavailable keys. The latter stop without guessing.

Adding combinations of Shift, Control, Option, Fn and two destinations yielded 383,232 cases with a mapping. We replayed the 10,944 distinct combinations of key, code, modifiers and destination through a [Mac event recorder](../app/Tests/LetItCookClientTests/ClientTests.swift). Both final checks agreed with a separate enumeration of the reserved keys. Weighted by layout, 7,322 requests were refused, including 808 that a check of the requested names alone missed. No events went to applications. This tests key positions and policy, not each app’s own menu bindings.

### Pointing with a 0–1000 grid

For each horizontal size from 1 through 1,280, we encoded every pixel as a prompt coordinate and decoded it as a command. Of 819,840 positions, 780,780 are exactly representable. [The earlier conversion](https://github.com/wisdom222/let-it-cook/commit/f9d28e5ad713df68b8c57a6b4fce08ab33dddd06) recovered 415,058 exactly. The revised conversion recovered all 780,780. The remaining 39,060 positions were one pixel away. On wider frames, one grid interval can span several pixels.

A second check copied the coordinates from the prompt and accessibility table into click, double-click, move and scroll lines. The Swift parser and event planner processed 30,240 commands on six synthetic layouts, including a cropped window and a display left of the main screen. The number landing on the original pixel increased from 7,344 to 18,812, covering every exactly representable pair. Python and Swift agreed on all resulting screen points. These checks exclude speech, model selection of the target, and OS input. The native Gemini computer-use tool retains its separate 0–999 range.

### Finding a control on a Mac

The Swift comparison uses the frame history and element ordering from [Freefall 4ddb9ab](https://github.com/walidboulanouar/freefall/tree/4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee). Both versions ran in the same optimized executable on the M5, alternating order over 31 timed batches after two warm-ups. Values are median / nearest-rank p95 per operation. They exclude macOS Accessibility calls, capture, model time and event delivery.

| Operation | Freefall | Let it Cook |
|---|---:|---:|
| Register and check latest frame, ns | 139 / 154 | 21 / 32 |
| Register and check four frames back, ns | 149 / 161 | 40 / 52 |
| Order 12 controls, store table and resolve #2, µs | 8.2 / 9.4 | 2.5 / 2.8 |
| Same, 150 candidates, µs | 266 / 462 | 35 / 70 |
| Same, 450 candidates capped at 150, µs | 908 / 1,003 | 80 / 124 |

Frame batches contain 20,000 fixed-geometry frames, with one small update for every two heartbeats and 64 entries retained. Table batches cycle through eight synthetic trees with overlapping positions, transient layers and disabled controls. Across 972 input and limit combinations the two versions returned identical ordered rows, numbers, references and truncation flags. Let it Cook sorts keys and copies only the selected entries. Table reuse also requires the same live controls, snapshots and truncation status. The executor reads the selected control again before acting.

### Background input and focus

In an isolated Swift build, synthetic Accessibility fields counted focus and summary requests. Across 11,200 key and scroll commands, both versions delivered the same ordered 30,400 events to a recorder. Both attempted 800 confirm or cancel actions, including 400 simulated failures with no retry. The revised executor checked focus 1,600 times instead of 16,000. It attached no field values to acknowledgements, down from 10,800. The test excludes typing, explicit inspection and real app delays.

We also tested held keys and mismatched process IDs with simulated controls. The previous executor treated 2,400 modified clicks, Returns and Escapes as plain Accessibility actions. The revised one preserved the planned events and flags in all 2,400. All 700 commands with a foreign focus, hit or parent stopped before reading that control or posting input. In a separate test of numbered fields, 1,600 attempts to focus or press a text field with an unknown or different focus stopped without reporting success or clicking again. These counts cover repeated variations in a test harness, not independent app sessions.

### Window routing

Across 12,000 synthetic stacks, overlay placement, background pointing and capture masking agreed with the expected visible windows, including gaps, transparent windows and invalid geometry. For one eight-step background drag, recording the mouse events showed two window lookups instead of eleven. The button went up in the window that received the press even when a second window moved in front. A second click in a double-click stopped if the window changed.

For timing we copied a real Window Server record for an off-display test window, changing the owner of nonmatching rows. In an optimized Swift build, finding the target in row 25 of 48 took 84.9 µs before and 5.5 µs after switching to lazy lookup. In row 2 of 2 it took 4.8 and 1.5 µs. These are medians of 14 alternating batches and exclude the system query and event delivery. Building rows as Swift dictionaries instead changes the cost of conversion and can favor the earlier implementation.

Direct spoken gestures also use the window under the pointer at the start of the utterance. We sent 2,400 push-to-talk requests through the local service and Swift client, with synthetic recognition, a simulated window and recorded input. Of those, 1,680 went through a simulated confirmation. Both modes together accepted 400 current requests, rejected 2,000 invalidated ones and blocked 400 additional attempts to reuse an accepted request. These tests exercise delivery after recognition and cannot measure recognition accuracy.

### Drawing and tracking

We compared Python and Swift on 16,261 generated drawing lines, including Unicode digits, prose with apostrophes, malformed placements, relative moves, links and options. At [bc8aa69](https://github.com/wisdom222/let-it-cook/commit/bc8aa69), 34 lines disagreed across parsers. Re-parsing the Python output changed 68 commands, including cards that became empty after link removal. The revised parsers agreed on all lines. All 1,738 accepted commands kept their meaning on a second pass through either parser. Agreement checks consistency. The [Python](../tests/test_draw.py) and [Swift](../app/Tests/LetItCookCoreTests/DrawTests.swift) tests check intended behavior separately.

We timed 1,559 canonical lines under 256 characters for which all three optimized Swift builds produced identical drawings. After a warm-up per process we collected 24 batch timings per build, reversing the order between runs. Median processing time per line was 18.81 µs for [Freefall 548a009](https://github.com/walidboulanouar/freefall/tree/548a009), 11.44 µs for bc8aa69 and 5.31 µs here. For the 1,063 lines with quoted text it was 21.55, 13.94 and 5.63 µs. The comparison excludes network and display time. Sharing coordinate definitions and combining validation removed 65 net runtime lines.

Against [9b1ca10](https://github.com/wisdom222/let-it-cook/commit/9b1ca10316c17bf3857923aadf42d79a03157763), 17,442 of 89,964 synthetic caption and confirmation rectangles covered the point before, zero after. In 180 offscreen SwiftUI note and answer windows with four simulated display layouts, 52 cards covered the target and 14 extended beyond the display. The revised cards all fit the usable area and cleared the target. These fixtures had room to fit. Extremely small displays or large targets can still overlap.

We moved a simulated pointer toward the center of Stop at five speeds with and without a caption, after pointing or settling normally. The original button moved out of reach at the intended destination in 570 of 600 trials. All 600 stayed put and resumed following after the pointer left. No clicks were posted. In a separate test with window presentation disabled, 48 layout changes declined the pending confirmation and 48 duplicate notifications preserved it.

During about 1.05 seconds on the Mac run loop with no windows, the floating companion’s timer fired 63 times while following, 13 times while parked and once on hiding. It stayed asleep through the next idle hidden interval. The earlier clock fired 63 times in each interval. This measures callbacks only. Confirmations, drawings and listening resumed the clock. The overlay changes added 77 runtime lines.

Over 3,600 simulated 60 Hz ticks, the stationary companion published 594 poses while working or paused, down from 3,600 at [5f56924](https://github.com/wisdom222/let-it-cook/commit/5f569249d39399793a1061e94fdf458a91d83072). Hidden work published zero. A spoken caption replaced every ten seconds used 712 poses. A transcript with a blinking caret used 797. Movement across displays still updated on every tick. These are model notifications, not measurements of power or rendering time.

The [overlay tests](../app/Tests/LetItCookClientTests/PointingTests.swift) check the caption page, caret, fades and refusal at the deadline. In an offscreen SwiftUI window, the button bounds matched before and after the change at four corners and the center for two pages and after dismissal. A second build forced Reduce Motion for the same checks without changing system settings.

In a debug build, the [previous drawing store](https://github.com/wisdom222/let-it-cook/commit/3358968b6bb17764eee3e76db14342f17c4fecb2) sent 3,600 change notifications during 1,800 simulated 60 Hz steps with stationary ink. The new store sent zero after the ink settled. Replacing one named card 1,000 times retained one set of click bounds and one control reference, down from 1,000 each. Across 48,000 steps with twelve shapes on two simulated displays, the hovered item and visible count matched at every step. A separate offscreen SwiftUI card moved without resizing. Its click area followed all three moves.

We moved nine unclickable test windows outside all displays. All 720 tracked positions agreed with individual Window Server queries. Across 200 alternating samples per method, checking eight IDs including one hidden window took a median 536 µs individually and 109 µs together. One ID took 113 and 115 µs. These times exclude painting and accessibility reads.

### Reading real Mac controls

The release clients for Freefall 4ddb9ab, [Let it Cook be6e9e3](https://github.com/wisdom222/let-it-cook/commit/be6e9e3642721bb983326239925acd73380dc08c) and the revised client read the same local test windows through Accessibility. The first three cases used FixtureApp. The fourth used an AppKit window with 120 synthetic controls, including five password fields. Each block discarded two warm-ups and timed 32 reads. Three rounds rotated the order and repeated it in reverse, for 192 reads per build per window. The table gives median / p95 milliseconds to produce the numbered table.

| Window | Rows | Freefall | Earlier Let it Cook | Batched attributes |
|---|---:|---:|---:|---:|
| Search | 11 | 12.37 / 15.62 | 8.91 / 15.40 | 7.10 / 14.24 |
| Open menu | 13 | 13.52 / 22.68 | 12.31 / 21.50 | 5.98 / 10.36 |
| Open popover | 14 | 14.23 / 25.33 | 12.29 / 19.52 | 6.39 / 13.71 |
| Mixed controls | 116 | 70.33 / 108.18 | 45.01 / 72.87 | 22.11 / 31.72 |

All 2,304 tables matched in content and order within each window. The separate check of every listed control against a fresh snapshot found no mismatches in 88,704 comparisons. The fixtures stayed still, and no clicks, screen capture, audio or planning were timed. Apps with slower Accessibility implementations and changing content can behave differently.

We also repeated the spoken “maple” search described above in the small FixtureApp window with debug clients. We ran four blocks of 24 searches in A–B–B–A order, then four in B–A–A–B order. Both the earlier and batched clients returned the right result 96/96 times. From clip submission to task completion, median / p95 changed from 203.5 / 430 to 211 / 349 ms. From the field write to the button press it changed from 101 / 157 to 101.5 / 173 ms. The faster table reads did not translate to a faster median for that request.

### Text safety checks

The [upstream fixture](https://github.com/walidboulanouar/freefall/blob/4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee/clients/brain/gate/tests/fixtures/gate_cases.json) yielded 37,274 distinct strings across texts, probes and fuzz cases. Two checks were compared using the same Mac deny patterns in both implementations. First examine alternate spellings for a deny, then check remaining strings for an encoded letter or digit that calls for confirmation. Both versions denied 11,566 and flagged another 129. The older normalization at 9f629e4 denied 10,813. No fixture command was executed.

Across seven pairs in alternating order, scanning the whole corpus took a median 1,715 ms with the Python routines at 4ddb9ab and 557 ms with Let it Cook. Ordinary text skips the extra scanner. Each quote interpretation branches again only when a NUL may truncate a word. These results cover two local checks. They cannot establish safety for arbitrary shell input. The regression suite includes unfinished quotes, nested scopes, ordinary punctuation and a growth check at the 2,000-character input limit.

The [Freefall 0.3 fixture](https://github.com/walidboulanouar/freefall/blob/8fc22dd0255aebf05d1aa777dd2920ebdcdd472a/clients/brain/gate/tests/fixtures/gate_cases.json) supplied 48,705 text, probe and fuzz rows and 4,294 macOS actions. At 875e177 the normalized text, deny flags, action rules and risk decisions agreed with that fixture, including the exceptions when confirmations are off. The comparison reads JSON and never runs its commands. Across 14,742 additional combinations of held keys and actions, the earlier and revised Mac shortcut checks returned the same results.

Four pairs of runs alternated 70d2423 and 875e177. Each cell is the median of four run medians, with seven batches per run. These microseconds measure a local `SafetyGate.rule_check` call for a typed string.

| Text | Before, µs | After, µs |
|---|---:|---:|
| 18 English characters | 4.03 | 1.48 |
| 8 Chinese characters | 2.29 | 1.11 |
| 1,730 characters in numbered Chinese lines | 408.91 | 124.84 |
| 2,000 distinct Chinese characters, Command held | 2,391.85 | 616.95 |
| 1,981 characters ending in Q, Command held | 2,449.64 | 178.50 |

The [subsequent upstream fixture](https://github.com/walidboulanouar/freefall/blob/67d375713405aab12cea4bc5eadab121d822af71/clients/brain/gate/tests/fixtures/gate_cases.json) expanded coverage to 52,103 text rows. Treating escaped punctuation in paths and flags consistently removed 22 missed denials. The revised checks agreed on normalization and denial across all rows and on all 4,294 macOS actions.

### Resolving a named Mac control

Compared with [4f665f7](https://github.com/wisdom222/let-it-cook/commit/4f665f79f6d21219659578fe0dd73c71147fe85c), the direct path reads each distinct spelling once per check and finds a search field and button in one pass. On the same 37,274 strings, the median time across six alternating pairs fell from 2,557 to 715 ms for detecting risky words and from 7,335 to 1,946 ms for checking field names. Both checks agreed with the earlier version on every string and on 16,453 additional generated multilingual variants.

We varied English, simplified Chinese and traditional Chinese commands, control order, duplicates, disabled controls, layers, edits and missing rows in 32,256 synthetic combinations. Both versions matched 8,128 and declined 24,128. Matched command lines and control numbers agreed. This checks consistency with the previous version. It cannot establish that every decision was correct.

For a two-step English search, the median time to match and produce the first command fell from 182 to 31 µs with 11 controls and from 192 to 42 µs with 150 controls. Each figure is the median of 18 batch averages after two warm-up pairs, alternating versions and doing 600 calls per batch. These timings exclude speech recognition, the confirmation, Mac input and waiting for a fresh value before submission.

For static labels we compared [b2b1f8a](https://github.com/wisdom222/let-it-cook/commit/b2b1f8acb109deb6e53deb81bc936176d5b3f93e) with a lookup that prepares name variations once. Across 114,000 synthetic queries the two versions returned the same text in 5,233 cases and declined the remaining 108,767. A single control may use several names. Two matching controls still block the answer.

On Python 3.13.18 with 150 static labels, returning “Ready” by name took 196 µs before and 73 µs after. Returning “系統正常” took 192 and 67 µs. Looking for an absent label took 147 and 24 µs. These are medians of 16 alternating batches of 110 lookups after two warm-up pairs. Successful reads include the privacy checks. With 12 labels the English read took 60 and 49 µs. The probe excludes the Mac accessibility read and speech.

On 416 synthetic macOS control tables in English, simplified and traditional Chinese and German, [216d300](https://github.com/wisdom222/let-it-cook/commit/216d3004e2dcf084c2c11a62fa74bde999634f0f) resolved 12 of 76 eligible named presses. The paired app resolved all 76. Both declined the other 340. The optimized Swift client encoded up to 150 rows from each simulated scan of 0–451 controls. The bundled Python service parsed those messages. The button must fit within those 150 rows and its name must be unique across the complete scan. Omitted text stays on the Mac. This measures matching only and excludes speech, native Accessibility reads and input.

### Localized application names

The Mac checks filenames, then bundle IDs and Info.plist names, then [localized names](../app/Sources/LetItCookClient/ApplicationNames.swift). It falls back to running apps after a miss. A tie at the first matching level stops lookup. The Mac can skip translation entries that disagree with the query. It checks candidates with Foundation and goes directly to Foundation when there is no entry. It keeps no index between requests.

We compiled both versions with Swift optimization and alternated the order of ten pairs of separate processes. Each process looked up one absent name, then ten localized and absent names. These are process starts on a warm filesystem. None of the trials opened an app.

| Resolver | First lookup p50 | Following 100 p50 / p95 | Median peak process RSS |
|---|---:|---:|---:|
| [Previous](https://github.com/wisdom222/let-it-cook/commit/65b5f2583d9ae066ff8820545061a418957c5e92) | 340.87 ms | 185.55 / 190.30 ms | 30.37 MiB |
| Translation files checked first | 103.49 ms | 54.52 / 55.90 ms | 14.96 MiB |

On this Mac the original resolver returned 1,668 distinct translated names counted per bundle across 98 apps. Both implementations gave the same result for every name on its own bundle. The [tests](../app/Tests/LetItCookClientTests/ApplicationNamesTests.swift) also cover ambiguous names, changes on disk, splitting the two keys across formats, and Private mode. These timings exclude transcription, opening the target and ordinary filename matches.

### App and folder requests

Six alternating pairs of optimized Swift processes searched five temporary directories containing 80 app bundles with 12 translations each and no executables. Each process ran 25 lookups per category. The table shows the median of six process medians after one warmup per category. Checking all directories for duplicate filenames adds about 0.10 ms. Resolving bundle identities before translations avoids most of the cost of those lookups.

| Lookup | [a4f080f](https://github.com/wisdom222/let-it-cook/commit/a4f080f) (ms) | One directory pass (ms) |
|---|---:|---:|
| Filename | 0.122 | 0.222 |
| Bundle ID | 12.909 | 0.487 |
| Info.plist name | 12.912 | 0.484 |
| Italian name | 13.084 | 12.698 |
| Simplified Chinese name | 13.028 | 12.621 |
| Missing name | 13.052 | 12.677 |

We also ran each synthetic English and Chinese clip through SenseVoice Small twice, with automatic and specified language. We replayed both transcripts through the direct command parser and a Swift resolver with fixed apps and folders. With Samantha, Daniel, Tingting and Meijia, correct targets rose from 38 to 121 out of 128 and wrong targets fell from 24 to zero. With different phrases and Karen, Moira, Flo and Eddy, correct targets rose from 37 to 69 out of 144 and wrong targets fell from eight to zero. Only eight of 72 Chinese requests in that second set resolved. Neither version triggered direct commands on the 160 control trials. Misses can still go to a planner. These tests exclude real users, planning and opening windows.

### Background app launches

In 12 local cold launches, a temporary windowless Mac app delayed startup by 130 ms and exited shortly after it became ready. We disabled the running-app list lookup for this test. All 12 recorded Command-L chords targeted the process returned by NSWorkspace after launch completed. All 12 attempts after that process exited were refused. The median interval from the workspace reply to completion of the recorded chord was 201 ms. A recording poster intercepted every event. These trials test routing and cancellation on exit, without measuring how a foreground or background editor handles the keys.

### Opening several apps

We replayed eight English and Chinese requests for two apps in Background. Each Python service saw 512 matching pairs and 512 pairs with a folder receipt in place of the second app receipt. The harness used the upstream everyday-request Mac simulator, a fixed planner, a local checker and an in-process transport. The simulator changed its synthetic image immediately. A launch result covers the time the Mac confirmed that launch. It cannot guarantee the app stays running.

| Service | Matching pairs completed | Wrong receipt marked complete | Planner turns per matching pair | Median service time over two runs |
|---|---:|---:|---:|---:|
| [Freefall 67d3757](https://github.com/walidboulanouar/freefall/tree/67d3757) | 512 | 512 | 2 | 1.15–1.16 ms |
| [Let it Cook 704720b](https://github.com/wisdom222/let-it-cook/commit/704720b) | 0 | 0 | 2 | 1.16–1.19 ms |
| [Direct app launches](../tests/test_instant.py) | 512 | 0 | 0 | 0.62 ms |

The previous service stopped on the local checker's inconclusive answer. The direct path checks each workspace receipt and sent no images to the planner. A separate socket test with the Swift command queue, simulated processes and workspace calls covered 5,400 lists of two to four apps. It completed 360 verified lists and 72 simulations, stopped 864 on explicit refusal and left 4,104 uncertain lists unverified. Neither test measures real launch time.

We also sent 528 synthetic recordings through SenseVoice Small in 40 ms packets, the service and the same Swift fixture. The shortcut completed 95 of 120 English and 62 of 120 Mandarin requests, with median times of 35 and 37 ms from audio release. None of the 288 distractors triggered a direct launch. Unmatched speech could still reach the planner, which had no key in this test. These recordings helped tune the grammar and include missing or misheard conjunctions. They cannot estimate accuracy for a new speaker.

The original [ten everyday requests](https://github.com/walidboulanouar/freefall/tree/67d3757/tests/bench/everyday_requests) with the stub planner scored 10/10 upstream, 6/10 at 704720b and 7/10 with direct app launches. We kept the original success checks. The simulator supplies no native tab receipt or readable Calculator result. Its switch test accepts a launch while the front app stays unchanged. Let it Cook asks for Drive there. The extra stationary scroll stopped as intended but the message differed from the literal string in the test.

## Local recall

`make bench-memory` runs seven samples. The first builds an index of six preferences and six tasks. Its 41 synthetic queries cover English, simplified and traditional Chinese, topic aliases, corrections and unrelated requests. All 21 expected records were returned. No additional records appeared, including on the 20 requests with no expected match. This sample was used to tune the rules. Unfamiliar paraphrases and ambiguous follow-ups may behave differently.

A second development check used 80 questions with eight preferences and nine earlier tasks. At 21f3dc7 it returned 36 of 41 intended records and 13 unwanted records. Eleven of 39 unrelated requests received context. Errors included mistaking “我叫外卖” for a name question and matching “调整音量” to an earlier brightness change. After adjusting topic and name rules, the same questions returned all 41 intended records and no others. These cases informed the changes. They do not estimate recall on unseen queries. The [regression tests](../tests/test_recall.py) include the privacy and ambiguity cases.

A further 48 questions were written after those changes. The first run returned 23 of 25 expected records with two extra records. Before the changes it returned 21 with nine extra records. It missed “What name do I go by?” and “把这个偏好设置成暗色”. A disk usage report matched an expense report, and a tank's volume matched microphone volume. A later revision accepted the two paraphrases and required matching the subject of English phrases such as “a report of disk usage”. Rechecking this set returned all 25 expected records with no extras. All three sets have now informed the rules. These comparisons use synthetic requests and one expected record or none per question. They do not cover ranking multiple correct results.

Run `.venv/bin/python scripts/bench_recall.py --sample development` for the 80 tuning cases and repeat with `--sample followup` for the additional 48. The script prints all differences and exits nonzero for any mismatch. [The fixture](../tests/fixtures/recall.json) contains only synthetic records.

Across the 41 base queries, raw memory text averaged 16.2 bytes compared with 289 bytes when sending the whole sample. The local JSON snapshot with expiry times was 442 bytes. The planner receives the matching text in a separate prompt section. The byte comparison excludes prompt framing, prior conversation and the rest of the request. Actual token savings depend on the task.

| Operation | Repetitions | p50 | p95 |
|---|---:|---:|---:|
| Refresh index, including privacy filters | 500 | 103.9 µs | 155.8 µs |
| Select relevant records in memory | 10,000 | 6.4 µs | 8.9 µs |

A warm index refresh peaked at 7,164 bytes of traced Python allocations on a run with an isolated environment. Each refresh reads the configured secret values once for filtering and discards them after the batch. System proxy settings and environment size can affect refresh cost. These figures exclude startup, disk, wire transfer, model calls, speech and the process's overall memory footprint.

### Matching a conversation

The `dialogue` and `conversation` samples use six synthetic preferences and six previous user turns. Each request also appears in the memory snapshot. A query can have several correct rows. Each missing, unrelated or repeated row counts as an error. The table compares the same fixture and benchmark script at [944eb1a](https://github.com/wisdom222/let-it-cook/commit/944eb1ad171aaffea3f6fbab4360c00ee1ef0b1c) and after the changes. Run the latest script with that commit's `src` first in `PYTHONPATH` to reproduce the baseline.

| Sample | Queries with exactly the expected rows | Missing rows | Extra rows | Selection p50 / p95, µs |
|---|---:|---:|---:|---:|
| Dialogue, earlier | 41/86 | 18 | 30 | 23.0 / 26.6 |
| Dialogue, revised | 86/86 | 0 | 0 | 7.8 / 15.3 |
| Conversation, earlier | 34/72 | 20 | 25 | 23.5 / 28.4 |
| Conversation, revised | 72/72 | 0 | 0 | 7.6 / 11.5 |

The first revision after tuning Dialogue scored 49/72 on the newly written Conversation set, with five extra rows and 18 missing. Both sets were then used to refine the rules. These are regression results on familiar examples. They measure inclusion of expected titles or preferences. They do not evaluate answer quality, speech or task completion.

Common words like “new” and “使用” could retrieve unrelated requests. A negation such as “不要重复刚才的内容” could bring an earlier turn into the prompt. The revised rules screen private and negative queries, recognize more explicit follow-ups and separate Chinese filler before forming word pairs. A session reuses terms for matching titles in its current snapshot. An earlier draft without this reuse took about 25 µs per selection on both samples. The revised index peaked around 9 KiB of traced allocations. Other conversations can contain fewer shared titles and take longer.

### Choosing between similar requests

The `similar` sample has three project budgets, three cities and three preferences. The `overlap` sample has twelve requests and two preferences, including projects and cities absent from the original examples. Both test English and Chinese. Each run uses 10,000 selections and 500 index builds. These are the medians of five paired runs with alternating order, using the same script and final fixtures at [4696f90](https://github.com/wisdom222/let-it-cook/commit/4696f90434967fbd79a359fe20fc77fbe45c2051) and after the revision.

| Sample | Exact queries | Missing / extra rows | Mean context bytes | Selection p50 / p95, µs | Peak traced index bytes |
|---|---:|---:|---:|---:|---:|
| Similar, earlier | 13/40 | 13 / 44 | 75.0 | 7.6 / 11.0 | 6,226 |
| Similar, revised | 40/40 | 0 / 0 | 47.7 | 8.5 / 13.2 | 5,185 |
| Overlap, earlier | 12/36 | 0 / 36 | 89.0 | 7.6 / 11.1 | 8,092 |
| Overlap, revised | 36/36 | 0 / 0 | 51.2 | 8.0 / 12.4 | 6,703 |

The first attempt after tuning Similar scored 24/36 on Overlap. For example, 南京天气 and 北京天气 shared the incidental pair 京天. Splitting common topics before forming character pairs removes this match. The final Similar fixture also corrects one expected result. A question about Nanjing’s calendar should leave out the Nanjing weather. Both sets informed the rules. They test context selection only, with small additional CPU cost. Unusual place names, implicit references or an ambiguous modifier can still cause missing or unwanted matches.

### When only one earlier task is available

On the same Mac, we built the planner’s private hints with a language preference and one earlier task, either saved or in the conversation. Each path used 1,372 synthetic pairs covering places, weather and Mac controls. Freefall accepted plain memory text. Let it Cook used its structured snapshot. The table shows medians across all six run orders. Token totals use `o200k_base` on the hints alone.

| Build and source | Relevant included / 212 | Unrelated included / 1,160 | Bytes | Tokens | p50 / p95 µs |
|---|---:|---:|---:|---:|---:|
| Freefall 67d3757, saved | 212 | 1,160 | 411,280 | 88,092 | 13.4 / 45.0 |
| 2ee42d1, saved | 171 | 815 | 390,336 | 82,002 | 29.9 / 64.3 |
| Revised, saved | 212 | 0 | 360,280 | 74,892 | 30.9 / 64.3 |
| Freefall 67d3757, conversation | 212 | 1,160 | 785,836 | 182,412 | 14.5 / 47.4 |
| 2ee42d1, conversation | 179 | 859 | 672,458 | 153,908 | 37.8 / 73.7 |
| Revised, conversation | 212 | 0 | 417,520 | 89,506 | 38.3 / 73.6 |

The first revision missed 21 pairs and included two unrelated ones per path. We used those errors to refine the [topic rules](../tests/test_task_topics.py), including the boundary between 昆明 and 天气. Another 1,245 pairs still missed four matches for “打开声音大点”. These are development results. No images, model calls or user data were involved. Median CPU time for conversation hints was 14 / 37 / 37.5 µs, with peak process memory around 41–43 MiB. The change adds 43 runtime lines.

### Preparing the scoped snapshot on macOS

A separate Swift 6.4.4 release-mode test compared the memory store at commit 57a205f with validation on write and reload. Each store held the same 12 preferences and 12 tasks in one scope. Half the entries were in Chinese. The test alternated the order of the two implementations inside one process, discarded ten warm-up pairs per case and compared sorted JSON before and after the writes. The initial 1,293 bytes and the two subsequent snapshots matched exactly. Synthetic data and temporary private directories were used throughout.

| Operation | Pairs | Earlier p50 / p95 µs | Revised p50 / p95 µs |
|---|---:|---:|---:|
| Select by scope, expiry and budget | 1,000 | 2,278 / 3,505 | 2.7 / 4.9 |
| Select and encode sorted JSON | 500 | 3,093 / 6,080 | 20 / 58 |
| Reopen and read from disk | 200 | 218 / 531 | 579 / 1,201 |
| Update a task on disk and encode | 200 | 4,416 / 6,802 | 685 / 1,430 |
| Update a preference on disk and encode | 200 | 2,913 / 4,172 | 375 / 727 |

Opening the file now costs about 0.36 ms more at the median because the Mac checks stored text at load time. Later writes validate the new text. Preparing each snapshot no longer repeats those checks across 24 records. The local service separately checks the received text. These figures cover only the Swift store, excluding transport, service work and model calls. Filesystem and CPU load affect the timings.

### Checking one preference

A release build of the Swift client connected over a fresh, authenticated loopback WebSocket to a Python 3.12 service on the same Mac. Each temporary store held 12 preferences and 12 tasks in a synthetic app scope. Screens, input taps and planner calls were disabled. Each trial alternated six Chinese and English name, language and appearance questions. The client checked the returned category and the exact text read from the store on every request.

| Operation | p50 | p95 |
|---|---:|---:|
| Local read from 12 preferences | 16.5 µs | 20.7 µs |
| From `sendText` through the service and back to the completed local read | 136.5 µs | 166.2 µs |

Each value is the median of three trials of 1,000 sequential requests after 30 warm-ups per trial. The first request immediately after sending the snapshot took 2.9–4.3 ms. These figures exclude connection setup, microphone input, recognition and view rendering. They measure the narrow local question path and say nothing about planner latency. The lookup scans the existing preference array, retaining no second index of personal values.

### Answering a question about repeated steps

A release-mode Swift probe constructed 200 synthetic tasks in one app and mode, then called `TaskBook.frequentSteps` 500 times for each pattern. It verified the 200-run count, omission of query values, abstention for unique requests and invalidation by a later failure on an older task. Measurements cover grouping, checking evidence and producing the text in memory. They exclude UI drawing and transport.

| History | p50 µs | p95 µs |
|---|---:|---:|
| Alternating two English search terms | 212 | 467 |
| Distinct unrelated requests | 91 | 105 |
| 200 different Chinese search terms | 323 | 931 |

The initial prototype compiled a new pattern at each match and took about 32 ms at the median on the alternating set. Sharing a compiled expression also avoids keeping a second cache keyed by personal titles. The prototype comparison is internal to this feature. Freefall has no equivalent measurement in this test.

### Saving workflow evidence

A Swift release-mode harness updated a single step time in synthetic History records and wrote to an owner-only temporary folder. It compared the full-array encoder from 7a95af3 with reuse of unchanged encoded rows. Each trial also submitted a separate update to the background writer and waited for it to finish before checking the decoded records for equality. Results show the median of three warm medians with alternating order, excluding the first three pairs of each run. The queue column measures only the return to the UI thread.

| Tasks × steps | Pairs per run | Earlier write ms | Cached write ms | Submit µs |
|---|---:|---:|---:|---:|
| 20 × 5 | 60 | 0.525 | 0.277 | 3.0 |
| 200 × 5 | 40 | 3.288 | 0.528 | 7.2 |
| 200 × 20 | 30 | 10.602 | 0.917 | 8.8 |
| 200 × 100 | 10 | 46.682 | 2.063 | 9.2 |

The cache trades memory for less encoding. Its retained JSON payload is bounded by the 8 MiB file limit, with additional space for indexes, task snapshots and temporary buffers. Cold writes still encode every row. Each write replaces the complete file atomically. Only the latest waiting snapshot is needed when clock reports arrive faster than disk writes. Exit and explicit removal wait for the writer. [History tests](../app/Tests/LetItCookAppTests/TaskBookTests.swift) check revocation, the file budget and queued updates.

## Size

The Apple silicon image uses CPython 3.13.18. Sizes exclude speech weights. Signing and compression affect the final size.

| Build | DMG bytes | Installed app, approximate |
|---|---:|---:|
| Freefall, reviewed revision | 128,216,375 | 323 MiB |
| Let it Cook, initial build | 92,811,578 | 249 MiB |
| [Selective cache build](https://github.com/wisdom222/let-it-cook/commit/42b23e8f9b3a8027481043f8daaf0667163b5614) | 76,200,649 | 195 MiB |
| Inference-only packaging and local symbol removal | 63,029,159 | 171 MiB |
| [Apple silicon libraries](https://github.com/wisdom222/let-it-cook/commit/ad8b9a0fe0ee43c87ded017e1667e3e998dcca56) | 61,724,129 | 144 MiB |

The last image is about 52% smaller than the baseline. On this pinned wheel the Python extension embeds ONNX Runtime. Packaging removes the unused standalone C library and offline conversion tools, keeps license notices and caches only app and startup modules. A read-only mount test runs CPU inference on a tiny matrix, encodes two image formats and checks the five-step Demo without an external Python.

The staged executable retains its debug identifier so the matching dSYM stays with the developer build. The app strips local symbols before signing. For the pinned ONNX Runtime 1.23.2 and ONNX ASR 0.13.0 wheels, the DMG omits the symbolic math packages used by offline conversion. Their metadata and licenses remain. The manifest records omitted modules separately from the build inputs. Source installations retain the full dependencies.

Two isolated copies of the bundled interpreter used the same application source and the same 20 synthetic recordings, ten English and ten Chinese. All 40 transcripts from SenseVoice Small and Whisper Small matched exactly with and without the symbolic math packages. The release check imports Whisper and NeMo support. Other weight variants were not run in this comparison.

A later packaging check used two copies of the same Apple silicon app runtime. The smaller copy removes the Intel slices of 29 universal extensions and local library symbols. It retains exported symbols. For Pillow 13.0.0 it also omits the optional AVIF, WebP, FreeType, color management and Tk extensions and their private native dependencies. The bundled service uses JPEG and PNG for frames. All licenses stay with the wheel metadata. The source installation keeps the complete wheels.

The 40 speech transcripts from the two-model comparison matched in both copies. A separate exercise covered three pixel modes, seven image sizes, two scaling limits and three JPEG quality levels. The combined hash of encoded data, decoded pixels, change scores and mask checks matched. Both copies also passed import, signature round-trip and Protobuf checks. Staging and the read-only mount now exercise crop masking, thumbnails, signatures, Protobuf and CPU inference.

An isolated comparison used identical application sources in two copies of the first runtime with the original and reduced cache policies. Across 20 alternating launches per case, median subprocess startup and server imports took 89.3 and 89.7 ms. Adding voice imports gave 127.6 ms for both. A separate server test with JPEG encoding and an offline HTTP client took 104.1 and 109.1 ms. These runs measure warm filesystem caches and exclude the Mac GUI, model weights and network latency.

For the [initial source build](https://github.com/wisdom222/let-it-cook/commit/4b4812854b040ca816132d6d9084a636334b0eee), counting physical lines of Swift, Python, Rust and shell code across the tree, including tests and scripts, gave 122,378 upstream and 93,774 here. Runtime source alone went from 68,362 to 48,506 lines. Most savings came from removing other platforms. Counting just `app/Sources` and `src`, the baseline was 48,505 lines. Keep the Mac code itself small as features evolve.
