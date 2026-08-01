# macOS full-duplex acoustic echo cancellation

The Popshot interactive Realtime client uses Apple's VoiceProcessingIO through
`AVAudioEngine` voice-processing mode on macOS 14+ Apple Silicon. Capture and
playback share one native graph, so Apple's device-tuned acoustic echo canceller
receives the audio actually rendered to the speakers. Microphone capture stays
live during assistant playback, allowing server VAD to interrupt a response on
real near-end speech.

This is client-side signal processing. It does not change Silero thresholds,
disable `turn_detection.interrupt_response`, infer echo from transcripts, or
mute the microphone as a substitute for AEC.

## Backend decision

`--aec-backend auto` is the default. It resolves to `coreaudio` only on macOS
Apple Silicon and otherwise to `none`. On the supported platform it never
silently downgrades: a missing native helper, denied microphone permission,
unsupported default route, stale ABI, queue overflow, or route change is a
fatal, actionable error.

The v1 CoreAudio backend supports only the current macOS default input and
output devices. Voice-processing I/O nodes use the system default route, so
`--input-device` and `--output-device` are rejected with this backend. Select
the desired defaults in **System Settings → Sound** before starting the client.
Arbitrary sounddevice indices remain available with `--aec-backend none`.

WebRTC Audio Processing Module was not added for v1. Its render/capture frame
and stream-delay contract belongs close to the hardware abstraction layer, and
the project does not have a maintained, pinned macOS arm64/Python 3.11 binding
that meets the offline dependency policy. Apple voice processing already
provides device-tuned AEC, nonlinear echo handling, noise suppression, AGC, and
double-talk behavior in the correct I/O graph.

Primary references:

- [Apple: What's new in voice processing](https://developer.apple.com/videos/play/wwdc2023/10235/)
- [Apple: Advances in AVAudioEngine](https://developer.apple.com/videos/play/wwdc2019/510/)
- [Apple: AVAudioIONode](https://developer.apple.com/documentation/avfaudio/avaudioionode)
- [WebRTC AudioProcessing API contract](https://webrtc.googlesource.com/src/+/refs/heads/main/api/audio/audio_processing.h)

## Audio path

```mermaid
flowchart LR
    server["Realtime output PCM16"] --> submit["Bounded playback ring"]
    submit --> source["AVAudioSourceNode"]
    source --> vpio_out["VoiceProcessingIO output"]
    vpio_out --> speakers["Default Mac speakers"]
    speakers -. "acoustic echo" .-> microphone["Default Mac microphone"]
    microphone --> vpio_in["VoiceProcessingIO AEC / NS / AGC"]
    vpio_in --> sink["AVAudioSinkNode"]
    sink --> capture["Bounded processed-capture ring"]
    capture --> server_in["Realtime input PCM16"]
    vpio_out -. "render reference" .-> vpio_in
    human["Near-end human speech"] --> microphone
```

The C ABI is versioned and loaded with `ctypes`. Real-time render and capture
callbacks only copy preallocated float buffers; PCM conversion happens outside
those callbacks, while AVAudioEngine supplies the rate-converted graph
connections to the native device format. The external contract remains mono
PCM16 at 16 kHz by default, with 24 kHz also accepted. Playback underruns render
silence. Capture and playback queues are bounded; overflow is fatal rather than
silently dropping user audio or truncating TTS. `clear_playback()` invalidates
the active playback generation so cancelled response audio cannot be rendered.

Native artifacts are built into ignored `.build/popshot-aec/`. Normal startup
does not compile code, download a model, install a dependency, or contact the
network. No WebRTC library or AEC model is installed or redistributed.

## Install, build, and diagnose

The dependency sync is an explicit developer action:

```bash
make client-sync
make aec-build
```

The native build uses installed Apple clang and the system AVFAudio,
AVFoundation, CoreAudio, AudioToolbox, and Foundation frameworks. To validate
the helper ABI, offline native tests, devices, microphone permission, and graph
without connecting to the Realtime server:

```bash
uv run --package popshot-realtime --no-sync \
  popshot-listen-realtime --aec-doctor
```

The doctor briefly opens the default duplex graph, renders a silent playback
probe, exercises processed capture, and prints JSON including
device names and UIDs, graph formats, I/O buffer frames, presentation latency,
voice-processing/AGC state, queue depths, underruns, overflows, and route-change
counters. On macOS the voice-processing aggregate device can stop the graph once
while it settles; the bridge performs one same-route startup restart and reports
it as `graph_restarts`. Any later configuration or route change is fatal. The
doctor does not record or save audio. List the native route separately:

```bash
uv run --package popshot-realtime --no-sync \
  popshot-listen-realtime --list-audio-devices
```

For the sounddevice fallback and its numeric device indices:

```bash
uv run --package popshot-realtime --no-sync \
  popshot-listen-realtime --aec-backend none --list-audio-devices
```

Start the full-duplex client against the local endpoint:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --host 127.0.0.1 --port 8000 --aec-backend auto
```

The compatibility entry point has the same arguments:

```bash
uv run --package popshot-realtime --no-sync python \
  scripts/listen_and_play_realtime.py --host 127.0.0.1 --port 8000
```

Use `--aec-stats-interval 5` for compact periodic queue and error counters; omit
it during normal interactive use. Queue limits default to 2 seconds of capture
and 30 seconds of playback and can be changed with `--max-capture-buffer-ms`
and `--max-playback-buffer-ms`. The AEC doctor retains the full device and graph
diagnostic report.

### Barge-in sensitivity

The client sends a Silero speech-confidence threshold of `0.6` by default. To
require greater confidence before ordinary speech or barge-in is accepted, try:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --host 127.0.0.1 --port 8000 --vad-threshold 0.70
```

`--vad-threshold` must be greater than 0 and less than 1. Higher values are less
sensitive, but this is a model probability rather than a microphone volume or
dB gate, and it affects every user turn—not only speech during TTS. Keep
`interrupt_response=true`; use the threshold only for sensitivity tuning after
AEC is working. Start at `0.70` and repeat both the quiet-playback and human
double-talk acceptance trials before increasing it further.

## Explicit fallback

If the route is unsupported, select the old microphone gate explicitly:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --host 127.0.0.1 --port 8000 \
  --aec-backend none --block-mic-during-playback
```

This prevents speaker feedback by withholding processed capture while audio is
queued or within the playback guard interval. It intentionally cannot support
human barge-in during TTS. When combined with CoreAudio AEC, the same gate is
applied after native processing so VoiceProcessingIO stays active and adapted.

## Failure and troubleshooting

- **Helper missing or ABI stale:** run `make aec-build`; startup never builds it
  automatically.
- **Microphone denied:** enable microphone access for the terminal or Codex host
  in **System Settings → Privacy & Security → Microphone**, then restart it.
- **Explicit device index rejected:** choose the input/output defaults in macOS
  Sound settings, or use `--aec-backend none`.
- **No default input/output or graph format failure:** choose a duplex-capable
  default pair. Aggregate devices, multi-output routes, and arbitrary split
  routes are not supported in v1.
- **Bluetooth or route change:** stop the client, choose the final default route,
  and restart. A route change during a session is fatal by design.
- **Capture/playback overflow:** inspect periodic queue statistics and correct a
  stalled network/event loop before increasing the corresponding bounded limit.
- **Echo remains at extreme volume:** confirm the doctor reports voice processing
  enabled and not bypassed, repeat with the built-in default microphone/speakers,
  and record the device UIDs and intended volume in the acceptance report. Do
  not compensate by changing server VAD or disabling interruption.

## Automated verification

```bash
make verify
make aec-verify
make step3-verify
```

The deterministic Python fixtures include speech-like far-end playback,
40/80/120 ms multipath echo, time-varying gain, soft clipping, and independent
near-end double-talk. They validate framing and queue behavior, continuous
capture during playback, the optional post-AEC gate, cancellation epochs, and
an acceptance scorer that requires at least 20 dB echo reduction while retaining
near-end speech. The native self-test opens no device and covers its ABI, ring,
generation clear, arbitrary buffer sizes, PCM conversion, and underrun silence.

Apple's DSP is hardware-coupled and is therefore evaluated with the live
procedure, not with a fake offline claim about its acoustic effectiveness.

## Live acceptance procedure

Use the default Mac microphone and speakers. Do not start, replace, or rebuild
Ollama or Kokoro; this procedure talks only to the already-running local stack.

1. Run `make aec-build` and `--aec-doctor`. Record macOS version, device names
   and UIDs, native rates, latencies, I/O buffer frames, and all voice-processing
   state.
2. At normal speaker volume, complete three spoken turns. Stay silent through
   every assistant response. Require zero playback-caused `speech_started`
   events, cancellations, or user transcriptions, then remain silent for 60
   seconds and require no self-triggered feedback turn.
3. Run five double-talk trials. In each trial, wait for at least one second of
   active TTS, then say a unique passphrase. Require server speech detection and
   active-response cancellation every time, a recognizable human passphrase in
   each transcription, and no assistant-only transcription.
4. Repeat steps 2 and 3 at the highest intended operating volume.
5. Run the explicit fallback command above. Confirm that playback echo is
   blocked and that the documented inability to barge in remains unchanged.

Acceptance fails on silent audio loss, a playback-only transcription or
cancellation, any failed human barge-in trial, unbounded queue growth, an
unsupported topology accepted silently, automatic backend downgrade, any
startup download, service mutation, or change to global server interruption
semantics.

The client stores no microphone, playback, or residual audio. Console output
contains transcripts and optional counters/device metadata; treat transcripts
and device UIDs as sensitive diagnostic data.
