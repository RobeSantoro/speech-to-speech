#ifndef POPSHOT_WEBRTC_AEC_H_
#define POPSHOT_WEBRTC_AEC_H_

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PS_WEBRTC_AEC_ABI_VERSION 1u

typedef struct ps_webrtc_aec_config {
  uint32_t abi_version;
  uint32_t capture_rate;
  uint32_t render_rate;
} ps_webrtc_aec_config;

typedef struct ps_webrtc_aec_stats {
  uint32_t abi_version;
  uint32_t enabled;
  uint32_t bypassed;
  uint32_t capture_rate;
  uint32_t render_rate;
  uint32_t capture_frame_samples;
  uint32_t render_frame_samples;
  uint64_t capture_frames;
  uint64_t render_frames;
  uint64_t delay_updates;
  int32_t stream_delay_ms;
  int32_t delay_estimate_ms;
  double echo_return_loss_db;
  double echo_return_loss_enhancement_db;
  double divergent_filter_fraction;
  double residual_echo_likelihood;
  double residual_echo_likelihood_recent_max;
} ps_webrtc_aec_stats;

uint32_t ps_webrtc_aec_abi_version(void);

void* ps_webrtc_aec_create(const ps_webrtc_aec_config* config,
                           char* error,
                           size_t error_size);

int ps_webrtc_aec_process_render(void* opaque,
                                 const int16_t* input,
                                 size_t samples,
                                 char* error,
                                 size_t error_size);

int ps_webrtc_aec_process_capture(void* opaque,
                                  const int16_t* input,
                                  int16_t* output,
                                  size_t samples,
                                  int32_t stream_delay_ms,
                                  char* error,
                                  size_t error_size);

int ps_webrtc_aec_get_stats(void* opaque, ps_webrtc_aec_stats* stats);

void ps_webrtc_aec_destroy(void* opaque);

int ps_webrtc_aec_self_test(char* error, size_t error_size);

#ifdef __cplusplus
}
#endif

#endif  // POPSHOT_WEBRTC_AEC_H_
