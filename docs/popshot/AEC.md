# Full-duplex client acoustic echo cancellation

The Popshot Realtime client has two genuine client-side AEC implementations:

- macOS 14+ Apple Silicon uses CoreAudio VoiceProcessingIO through
  `AVAudioEngine`, unchanged from the original implementation.
- Linux x86_64 uses WebRTC Audio Processing Module (APM) AEC3 through a small
  versioned Popshot C bridge and sounddevice/PortAudio.

Both paths keep microphone capture active during assistant playback, so real
near-end speech can reach server VAD and interrupt a response. Neither path
mutes or gates the microphone as AEC, changes VAD thresholds, disables
`interrupt_response`, uses transcript heuristics, or subtracts queued PCM.

## Backend selection

`--aec-backend auto` is the default and resolves as follows:

| Platform | Backend |
| --- | --- |
| macOS 14+ Apple Silicon | `coreaudio` |
| Linux x86_64 | `webrtc` |
| Other platforms | fatal unsupported-platform error |

`auto` never silently falls back to unprocessed sounddevice capture. A missing
or stale Linux helper reports `make aec-linux-build`; a missing or stale macOS
helper reports `make aec-build`. `--aec-backend none` remains the explicit
sounddevice fallback on every supported client platform.

The CoreAudio backend continues to use the current macOS default input/output
pair and rejects numeric device indices. The Linux WebRTC and `none` backends
honor `--input-device` and `--output-device`. Discover current indices instead
of scripting a number that can change:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --aec-backend webrtc --list-audio-devices
```

## Linux implementation choice

The Linux helper pins freedesktop `webrtc-audio-processing` 2.1, which packages
WebRTC M131 APM/AEC3, and its pinned Abseil 20240722.0 dependency. It does not
use Ubuntu's installed `libwebrtc-audio-processing1` 0.3.1, an older pre-AEC3
ABI, or an abandoned Python binding.

The explicit preparation target downloads three archives into ignored
`.build/aec-downloads/` and verifies their SHA-256 digests before extraction:

- `webrtc-audio-processing-2.1.tar.xz`:
  `ae9302824b2038d394f10213cab05312c564a038434269f11dbf68f511f9f9fe`
- `abseil-cpp-20240722.0.tar.gz`:
  `f50e5ac311a81382da7fa75b97310e4b9006474f9560ac46f54a9967f07d4ae3`
- Meson WrapDB patch `abseil-cpp_20240722.0-3_patch.zip`:
  `12dd8df1488a314c53e3751abd2750cf233b830651d168b6a9f15e7d0cf71f7b`

Meson itself is locked at 1.8.3 in the build-only `aec-linux` dependency group.
The helper statically contains APM and Abseil, and dynamically depends only on
the normal C/C++ runtime libraries. No AEC dependency is added to the upstream
distribution or to `make serve`.

Primary sources:

- [WebRTC APM documentation](https://webrtc.googlesource.com/src/+/refs/heads/main/modules/audio_processing/g3doc/audio_processing_module.md)
- [WebRTC AudioProcessing API and timing contract](https://webrtc.googlesource.com/src/+/refs/heads/main/api/audio/audio_processing.h)
- [freedesktop webrtc-audio-processing project](https://gitlab.freedesktop.org/pulseaudio/webrtc-audio-processing)
- [freedesktop 2.1 source mirror](https://gstreamer.freedesktop.org/data/src/mirror/webrtc-audio-processing/)

## Linux audio path and timing

```mermaid
flowchart LR
    server["Realtime output PCM16"] --> queue["Bounded playback queue"]
    queue --> callback["PortAudio output callback"]
    callback --> speakers["Selected output device"]
    callback -. "exact consumed PCM + DAC time" .-> worker["Bounded APM worker"]
    speakers -. "acoustic echo" .-> microphone["Selected input device"]
    human["Near-end speech"] --> microphone
    microphone --> capture["PortAudio capture callback"]
    capture -. "captured PCM + ADC time" .-> worker
    worker --> processed["Bounded processed-capture queue"]
    processed --> server_in["Realtime input PCM16"]
```

When capture and render rates match, sounddevice opens one `RawStream` with the
selected device pair, giving render-before-capture ordering and one PortAudio
clock. If host APIs or rates differ, it uses bounded input/output streams and
the same timestamped processing queue.

The output callback first copies queued TTS into PortAudio's output buffer and
fills any underrun with silence. Only then does it enqueue a copy as the APM
reverse stream. Audio merely queued by the WebSocket consumer is never used as
the echo reference. The capture callback continuously enqueues microphone PCM,
including during playback. Both callbacks do bounded copies and non-blocking
queue operations; APM DSP, float conversion, diagnostics, and larger allocation
work run on a dedicated worker.

The worker frames arbitrary callback sizes into the exact 10 ms blocks WebRTC
requires: 160 samples at 16 kHz or 240 at 24 kHz. The external stream remains
mono PCM16 and accepts the existing independent 16/24 kHz send/receive modes;
APM's float interface performs its required internal rate conversion.

For each capture frame the worker calls `set_stream_delay_ms()`. It implements
WebRTC's documented formula using `inputBufferAdcTime`,
`outputBufferDacTime`, `currentTime`, and the monotonic time spent waiting for
the worker. Values are bounded to APM's supported 0–500 ms range. Diagnostics
separate device and worker delay.

`clear_playback()` clears only audio not yet consumed by PortAudio and advances
a playback epoch. Already-consumed audio remains a valid reverse reference
because it can still emerge from the speaker after output-device latency. The
next callback contributes silence or new-epoch audio, so cancelled queued TTS
cannot play or enter the reference timeline.

## Prepare, build, and verify on Linux

The current Linux Mint host already has the required C++ compiler, Ninja, and
pkg-config; no apt package or global audio configuration is required. The
targets do not use sudo, create virtual devices, or change PipeWire/PulseAudio.

```bash
make client-sync
make aec-linux-sync
make aec-linux-prepare
make aec-linux-build
```

Normal startup never runs these targets, compiles code, downloads a source or
model, or accesses the network. Sources and outputs stay below ignored
`.build/`; the runtime helper is:

```text
.build/popshot-webrtc-aec/libpopshot_webrtc_aec.so
```

Run deterministic unit and native verification:

```bash
make verify
make aec-linux-unit-test
make aec-linux-native-test
make aec-linux-verify
uv lock --check
git diff --check
```

The unit tests cover platform resolution, dependency errors, 10 ms framing,
render/capture ordering, delay updates, cancellation epochs, bounded overflow,
continuous capture, explicit device selection, and idempotent failure cleanup.
The native tests invoke the compiled AEC3 rather than mocked DSP. They cover
16 and 24 kHz, 40/80/120 ms multipath echo, time-varying gain, moderate soft
clipping, and near-end double-talk. The existing quality scorer compensates
only for APM's measured fixed algorithmic latency; it requires at least 20 dB
echo reduction on echo-only fixtures and checks near-end correlation/level in
double-talk fixtures.

These deterministic fixtures validate integration and regression behavior,
not real-room acoustic performance. Physical acceptance is required for each
intended microphone, speaker, placement, and playback volume.

## AEC doctor

The doctor loads and self-tests the helper, opens the selected duplex graph,
renders a short silent probe, exercises capture, and prints JSON without
connecting to the Realtime server:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --aec-backend webrtc \
  --chunk-size 160 \
  --input-device 7 --output-device 20 \
  --aec-doctor
```

Device indices above are examples only. Omit them to use the current defaults,
or replace them with values from `--list-audio-devices`. The report includes:

- selected device names, indices, and sounddevice identifiers;
- native input/output and 16/24 kHz processing rates;
- input/output device latency, current APM stream delay, and worker delay;
- enabled/bypassed state and processed render/capture/delay-update counts;
- playback, capture, and processing queue depths;
- underrun and fatal overflow counters;
- APM delay estimate, ERL, ERLE, divergent-filter fraction, and residual echo
  likelihood when APM exposes them.

Use `--aec-stats-interval 5` in a live session for the compact subset. Queries
and logging happen outside audio callbacks.

The macOS doctor and build remain unchanged:

```bash
make aec-build
uv run --package popshot-realtime --no-sync \
  popshot-listen-realtime --aec-backend coreaudio --aec-doctor
```

## Run the Linux client

After listing devices and running the doctor, use defaults:

```bash
uv run --package popshot-realtime --no-sync python \
  scripts/listen_and_play_realtime.py \
  --host 127.0.0.1 \
  --port 8000 \
  --aec-backend webrtc \
  --chunk-size 160 \
  --max-playback-buffer-ms 60000
```

Or select the current indices explicitly:

```bash
uv run --package popshot-realtime --no-sync python \
  scripts/listen_and_play_realtime.py \
  --host 127.0.0.1 \
  --port 8000 \
  --aec-backend webrtc \
  --chunk-size 160 \
  --input-device INPUT_INDEX \
  --output-device OUTPUT_INDEX \
  --max-playback-buffer-ms 60000
```

## Explicit non-AEC fallback

The existing microphone-gated fallback is still available:

```bash
uv run --package popshot-realtime --no-sync python \
  scripts/listen_and_play_realtime.py \
  --host 127.0.0.1 --port 8000 \
  --aec-backend none --block-mic-during-playback \
  --max-playback-buffer-ms 60000
```

This intentionally prevents barge-in while playback and its guard interval are
active. The client still drains capture; it withholds it only after the backend
boundary. Do not use this command to evaluate AEC.

## Known limitations and live acceptance

- The repository-local WebRTC helper currently supports Linux x86_64 only.
- AEC quality depends on physical devices, volume, room response, PortAudio
  latency reporting, and stable clocks. The synthetic result is not an
  acoustic-performance claim.
- A device or host-API route change requires restarting the client.
- Capture/reference queue overflow is fatal; it is never hidden by dropping
  samples. Playback underrun is rendered and referenced as silence.
- WebRTC statistics are optional and can remain null until APM has enough
  signal or aggregation time.

For physical acceptance, keep the backend services already running and use the
real client command above:

1. Stay silent through multiple complete assistant responses. Require zero
   playback-caused `speech_started` events, cancellations, and user
   transcriptions.
2. Perform five trials in which you speak a unique phrase after at least one
   second of active TTS. Require speech detection and response cancellation in
   all five, with recognizable near-end transcription.
3. Remain silent for 60 seconds at the highest intended playback volume.
   Require no feedback loop or self-triggered turn.
4. Run the explicit `none --block-mic-during-playback` command and confirm the
   documented fallback still blocks playback-period microphone forwarding.

Repeat the first three checks for every intended input/output pair and volume.
