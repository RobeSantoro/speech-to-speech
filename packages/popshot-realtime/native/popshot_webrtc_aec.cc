#include "popshot_webrtc_aec.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <limits>
#include <memory>
#include <mutex>
#include <new>
#include <vector>

#include <api/scoped_refptr.h>
#include <modules/audio_processing/include/audio_processing.h>

namespace {

constexpr int kMinDelayMs = 0;
constexpr int kMaxDelayMs = 500;

void SetError(char* error, size_t error_size, const char* message) {
  if (error == nullptr || error_size == 0) {
    return;
  }
  std::snprintf(error, error_size, "%s", message == nullptr ? "unknown WebRTC APM error" : message);
}

bool SupportedRate(uint32_t rate) { return rate == 16000u || rate == 24000u; }

double OptionalDouble(const std::optional<double>& value) {
  return value.value_or(std::numeric_limits<double>::quiet_NaN());
}

int32_t OptionalInt(const std::optional<int32_t>& value) { return value.value_or(-1); }

struct Handle {
  Handle(uint32_t capture_rate_value, uint32_t render_rate_value)
      : capture_rate(capture_rate_value),
        render_rate(render_rate_value),
        capture_config(static_cast<int>(capture_rate_value), 1),
        render_config(static_cast<int>(render_rate_value), 1),
        capture_float(capture_rate_value / 100u),
        render_float(render_rate_value / 100u) {}

  uint32_t capture_rate;
  uint32_t render_rate;
  webrtc::StreamConfig capture_config;
  webrtc::StreamConfig render_config;
  rtc::scoped_refptr<webrtc::AudioProcessing> apm;
  std::vector<float> capture_float;
  std::vector<float> render_float;
  uint64_t capture_frames = 0;
  uint64_t render_frames = 0;
  uint64_t delay_updates = 0;
  int32_t stream_delay_ms = 0;
  std::mutex mutex;
};

void PcmToFloat(const int16_t* input, std::vector<float>* output) {
  for (size_t index = 0; index < output->size(); ++index) {
    (*output)[index] = static_cast<float>(input[index]) / 32768.0f;
  }
}

void FloatToPcm(const std::vector<float>& input, int16_t* output) {
  for (size_t index = 0; index < input.size(); ++index) {
    const float scaled = std::clamp(input[index], -1.0f, 1.0f) * 32768.0f;
    const long rounded = std::lround(scaled);
    output[index] = static_cast<int16_t>(std::clamp(rounded, -32768l, 32767l));
  }
}

int PopulateStats(Handle* handle, ps_webrtc_aec_stats* stats) {
  if (handle == nullptr || stats == nullptr || stats->abi_version != PS_WEBRTC_AEC_ABI_VERSION) {
    return -1;
  }
  const webrtc::AudioProcessingStats apm_stats = handle->apm->GetStatistics(true);
  stats->enabled = 1;
  stats->bypassed = 0;
  stats->capture_rate = handle->capture_rate;
  stats->render_rate = handle->render_rate;
  stats->capture_frame_samples = static_cast<uint32_t>(handle->capture_float.size());
  stats->render_frame_samples = static_cast<uint32_t>(handle->render_float.size());
  stats->capture_frames = handle->capture_frames;
  stats->render_frames = handle->render_frames;
  stats->delay_updates = handle->delay_updates;
  stats->stream_delay_ms = handle->stream_delay_ms;
  stats->delay_estimate_ms = OptionalInt(apm_stats.delay_ms);
  stats->echo_return_loss_db = OptionalDouble(apm_stats.echo_return_loss);
  stats->echo_return_loss_enhancement_db = OptionalDouble(apm_stats.echo_return_loss_enhancement);
  stats->divergent_filter_fraction = OptionalDouble(apm_stats.divergent_filter_fraction);
  stats->residual_echo_likelihood = OptionalDouble(apm_stats.residual_echo_likelihood);
  stats->residual_echo_likelihood_recent_max =
      OptionalDouble(apm_stats.residual_echo_likelihood_recent_max);
  return 0;
}

}  // namespace

extern "C" uint32_t ps_webrtc_aec_abi_version(void) { return PS_WEBRTC_AEC_ABI_VERSION; }

extern "C" void* ps_webrtc_aec_create(const ps_webrtc_aec_config* config,
                                        char* error,
                                        size_t error_size) {
  if (config == nullptr || config->abi_version != PS_WEBRTC_AEC_ABI_VERSION) {
    SetError(error, error_size, "WebRTC AEC configuration ABI mismatch");
    return nullptr;
  }
  if (!SupportedRate(config->capture_rate) || !SupportedRate(config->render_rate)) {
    SetError(error, error_size, "WebRTC AEC rates must be 16000 or 24000 Hz");
    return nullptr;
  }

  std::unique_ptr<Handle> handle(
      new (std::nothrow) Handle(config->capture_rate, config->render_rate));
  if (!handle) {
    SetError(error, error_size, "could not allocate WebRTC AEC handle");
    return nullptr;
  }

  webrtc::AudioProcessing::Config apm_config;
  apm_config.echo_canceller.enabled = true;
  apm_config.echo_canceller.mobile_mode = false;
  // Keep near-end PCM phase/level intact for barge-in. AEC3 does not require
  // the optional capture high-pass stage, and no NS/AGC is enabled here.
  apm_config.echo_canceller.enforce_high_pass_filtering = false;
  apm_config.high_pass_filter.enabled = false;
  apm_config.noise_suppression.enabled = false;
  apm_config.gain_controller1.enabled = false;
  apm_config.gain_controller2.enabled = false;

  webrtc::AudioProcessingBuilder builder;
  handle->apm = builder.SetConfig(apm_config).Create();
  if (!handle->apm) {
    SetError(error, error_size, "WebRTC AudioProcessingBuilder failed");
    return nullptr;
  }

  webrtc::ProcessingConfig processing_config;
  processing_config.input_stream() = handle->capture_config;
  processing_config.output_stream() = handle->capture_config;
  processing_config.reverse_input_stream() = handle->render_config;
  processing_config.reverse_output_stream() = handle->render_config;
  if (handle->apm->Initialize(processing_config) != webrtc::AudioProcessing::kNoError) {
    SetError(error, error_size, "WebRTC APM rejected the capture/render formats");
    return nullptr;
  }
  return handle.release();
}

extern "C" int ps_webrtc_aec_process_render(void* opaque,
                                              const int16_t* input,
                                              size_t samples,
                                              char* error,
                                              size_t error_size) {
  auto* handle = static_cast<Handle*>(opaque);
  if (handle == nullptr || input == nullptr || samples != handle->render_float.size()) {
    SetError(error, error_size, "WebRTC render input must contain exactly one 10 ms frame");
    return -1;
  }
  std::lock_guard<std::mutex> lock(handle->mutex);
  PcmToFloat(input, &handle->render_float);
  float* channel = handle->render_float.data();
  const float* source = channel;
  const int result = handle->apm->ProcessReverseStream(
      &source, handle->render_config, handle->render_config, &channel);
  if (result != webrtc::AudioProcessing::kNoError) {
    SetError(error, error_size, "WebRTC ProcessReverseStream failed");
    return result;
  }
  ++handle->render_frames;
  return 0;
}

extern "C" int ps_webrtc_aec_process_capture(void* opaque,
                                               const int16_t* input,
                                               int16_t* output,
                                               size_t samples,
                                               int32_t stream_delay_ms,
                                               char* error,
                                               size_t error_size) {
  auto* handle = static_cast<Handle*>(opaque);
  if (handle == nullptr || input == nullptr || output == nullptr || samples != handle->capture_float.size()) {
    SetError(error, error_size, "WebRTC capture input must contain exactly one 10 ms frame");
    return -1;
  }
  std::lock_guard<std::mutex> lock(handle->mutex);
  stream_delay_ms = std::clamp(stream_delay_ms, kMinDelayMs, kMaxDelayMs);
  const int delay_result = handle->apm->set_stream_delay_ms(stream_delay_ms);
  if (delay_result != webrtc::AudioProcessing::kNoError) {
    SetError(error, error_size, "WebRTC set_stream_delay_ms failed");
    return delay_result;
  }
  handle->stream_delay_ms = stream_delay_ms;
  ++handle->delay_updates;

  PcmToFloat(input, &handle->capture_float);
  float* channel = handle->capture_float.data();
  const float* source = channel;
  const int result = handle->apm->ProcessStream(
      &source, handle->capture_config, handle->capture_config, &channel);
  if (result != webrtc::AudioProcessing::kNoError) {
    SetError(error, error_size, "WebRTC ProcessStream failed");
    return result;
  }
  FloatToPcm(handle->capture_float, output);
  ++handle->capture_frames;
  return 0;
}

extern "C" int ps_webrtc_aec_get_stats(void* opaque, ps_webrtc_aec_stats* stats) {
  auto* handle = static_cast<Handle*>(opaque);
  if (handle == nullptr || stats == nullptr) {
    return -1;
  }
  std::lock_guard<std::mutex> lock(handle->mutex);
  return PopulateStats(handle, stats);
}

extern "C" void ps_webrtc_aec_destroy(void* opaque) { delete static_cast<Handle*>(opaque); }

extern "C" int ps_webrtc_aec_self_test(char* error, size_t error_size) {
  ps_webrtc_aec_config config{PS_WEBRTC_AEC_ABI_VERSION, 16000u, 16000u};
  auto* handle = static_cast<Handle*>(ps_webrtc_aec_create(&config, error, error_size));
  if (handle == nullptr) {
    return -1;
  }
  std::vector<int16_t> silence(160u, 0);
  std::vector<int16_t> output(160u, 1);
  const int render_result =
      ps_webrtc_aec_process_render(handle, silence.data(), silence.size(), error, error_size);
  const int capture_result = ps_webrtc_aec_process_capture(
      handle, silence.data(), output.data(), silence.size(), 40, error, error_size);
  ps_webrtc_aec_stats stats{};
  stats.abi_version = PS_WEBRTC_AEC_ABI_VERSION;
  const int stats_result = ps_webrtc_aec_get_stats(handle, &stats);
  ps_webrtc_aec_destroy(handle);
  if (render_result != 0 || capture_result != 0 || stats_result != 0 ||
      stats.render_frames != 1u || stats.capture_frames != 1u || stats.delay_updates != 1u) {
    SetError(error, error_size, "WebRTC AEC native self-test failed");
    return -1;
  }
  return 0;
}
