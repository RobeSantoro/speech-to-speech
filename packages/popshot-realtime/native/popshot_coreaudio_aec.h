#ifndef POPSHOT_COREAUDIO_AEC_H
#define POPSHOT_COREAUDIO_AEC_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PS_AEC_ABI_VERSION 1
#define PS_AEC_NAME_SIZE 256

typedef struct ps_aec_config {
    uint32_t abi_version;
    uint32_t capture_rate;
    uint32_t playback_rate;
    uint32_t capture_capacity_frames;
    uint32_t playback_capacity_frames;
} ps_aec_config;

typedef struct ps_aec_diagnostics {
    uint32_t abi_version;
    uint32_t running;
    uint32_t voice_processing_enabled;
    uint32_t voice_processing_bypassed;
    uint32_t agc_enabled;
    double capture_rate;
    double playback_rate;
    double native_input_rate;
    double native_output_rate;
    double input_latency_ms;
    double output_latency_ms;
    uint32_t io_buffer_frames;
    uint32_t capture_queued_frames;
    uint32_t playback_queued_frames;
    uint64_t capture_overflows;
    uint64_t playback_overflows;
    uint64_t playback_underruns;
    uint64_t graph_restarts;
    uint64_t route_changes;
    char input_device_name[PS_AEC_NAME_SIZE];
    char input_device_uid[PS_AEC_NAME_SIZE];
    char output_device_name[PS_AEC_NAME_SIZE];
    char output_device_uid[PS_AEC_NAME_SIZE];
} ps_aec_diagnostics;

uint32_t ps_aec_abi_version(void);
void *ps_aec_create(
    const ps_aec_config *config,
    ps_aec_diagnostics *diagnostics,
    char *error,
    size_t error_size
);
int ps_aec_start(void *handle, char *error, size_t error_size);
int ps_aec_write_playback(
    void *handle,
    const int16_t *samples,
    size_t frames,
    char *error,
    size_t error_size
);
int ps_aec_read_capture(
    void *handle,
    int16_t *samples,
    size_t capacity_frames,
    uint32_t timeout_ms,
    char *error,
    size_t error_size
);
void ps_aec_clear_playback(void *handle);
int ps_aec_get_diagnostics(void *handle, ps_aec_diagnostics *diagnostics);
void ps_aec_stop(void *handle);
void ps_aec_destroy(void *handle);
size_t ps_aec_device_report(char *buffer, size_t buffer_size);
int ps_aec_self_test(char *error, size_t error_size);

#ifdef __cplusplus
}
#endif

#endif
