#import <AVFAudio/AVFAudio.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import <Foundation/Foundation.h>

#include "popshot_coreaudio_aec.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstring>
#include <memory>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace {

void copy_error(const std::string &message, char *error, size_t error_size) {
    if (error == nullptr || error_size == 0) {
        return;
    }
    std::snprintf(error, error_size, "%s", message.c_str());
}

void copy_text(const std::string &value, char *target, size_t target_size) {
    if (target_size == 0) {
        return;
    }
    std::snprintf(target, target_size, "%s", value.c_str());
}

std::string describe_error(NSError *error) {
    if (error == nil) {
        return "unknown CoreAudio error";
    }
    return std::string(error.localizedDescription.UTF8String ?: "unknown CoreAudio error");
}

class FloatRing {
  public:
    explicit FloatRing(size_t capacity) : data_(std::max<size_t>(capacity, 1), 0.0f) {}

    size_t capacity() const { return data_.size(); }

    size_t size() const {
        const uint64_t write = write_.load(std::memory_order_acquire);
        const uint64_t read = read_.load(std::memory_order_acquire);
        return static_cast<size_t>(write - read);
    }

    bool push(const float *source, size_t count) {
        const uint64_t write = write_.load(std::memory_order_relaxed);
        const uint64_t read = read_.load(std::memory_order_acquire);
        if (count > data_.size() - static_cast<size_t>(write - read)) {
            return false;
        }
        for (size_t index = 0; index < count; ++index) {
            data_[(write + index) % data_.size()] = source[index];
        }
        write_.store(write + count, std::memory_order_release);
        return true;
    }

    size_t pop(float *target, size_t count, bool generation_aware = false) {
        const uint64_t generation_before = generation_.load(std::memory_order_acquire);
        if (generation_aware && (generation_before & 1U) != 0) {
            return 0;
        }
        const uint64_t read = read_.load(std::memory_order_relaxed);
        const uint64_t write = write_.load(std::memory_order_acquire);
        const size_t available = std::min(count, static_cast<size_t>(write - read));
        for (size_t index = 0; index < available; ++index) {
            target[index] = data_[(read + index) % data_.size()];
        }
        if (generation_aware && generation_before != generation_.load(std::memory_order_acquire)) {
            std::fill(target, target + available, 0.0f);
            read_.store(write_.load(std::memory_order_acquire), std::memory_order_release);
            return 0;
        }
        read_.store(read + available, std::memory_order_release);
        return available;
    }

    void clear() {
        generation_.fetch_add(1, std::memory_order_acq_rel);
        read_.store(write_.load(std::memory_order_acquire), std::memory_order_release);
        generation_.fetch_add(1, std::memory_order_release);
    }

  private:
    std::vector<float> data_;
    alignas(64) std::atomic<uint64_t> read_{0};
    alignas(64) std::atomic<uint64_t> write_{0};
    alignas(64) std::atomic<uint64_t> generation_{0};
};

enum class FatalError : int {
    none = 0,
    capture_overflow = 1,
    playback_overflow = 2,
    route_changed = 3,
    graph_configuration = 4,
};

struct DeviceInfo {
    AudioDeviceID identifier = kAudioObjectUnknown;
    std::string name;
    std::string uid;
    double sample_rate = 0;
    uint32_t buffer_frames = 0;
};

std::string cf_string_property(AudioObjectID object, AudioObjectPropertySelector selector) {
    AudioObjectPropertyAddress address{selector, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    CFStringRef value = nullptr;
    UInt32 size = sizeof(value);
    if (AudioObjectGetPropertyData(object, &address, 0, nullptr, &size, &value) != noErr || value == nullptr) {
        return {};
    }
    char buffer[PS_AEC_NAME_SIZE] = {};
    CFStringGetCString(value, buffer, sizeof(buffer), kCFStringEncodingUTF8);
    CFRelease(value);
    return buffer;
}

DeviceInfo device_info(AudioDeviceID identifier) {
    DeviceInfo info;
    info.identifier = identifier;
    info.name = cf_string_property(identifier, kAudioObjectPropertyName);
    info.uid = cf_string_property(identifier, kAudioDevicePropertyDeviceUID);

    AudioObjectPropertyAddress rate_address{
        kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 rate_size = sizeof(info.sample_rate);
    AudioObjectGetPropertyData(identifier, &rate_address, 0, nullptr, &rate_size, &info.sample_rate);

    AudioObjectPropertyAddress buffer_address{
        kAudioDevicePropertyBufferFrameSize, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 buffer_size = sizeof(info.buffer_frames);
    AudioObjectGetPropertyData(identifier, &buffer_address, 0, nullptr, &buffer_size, &info.buffer_frames);
    return info;
}

AudioDeviceID default_device(bool input) {
    AudioDeviceID identifier = kAudioObjectUnknown;
    AudioObjectPropertyAddress address{
        input ? kAudioHardwarePropertyDefaultInputDevice : kAudioHardwarePropertyDefaultOutputDevice,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain,
    };
    UInt32 size = sizeof(identifier);
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, nullptr, &size, &identifier) != noErr) {
        return kAudioObjectUnknown;
    }
    return identifier;
}

uint32_t channel_count(AudioDeviceID identifier, bool input) {
    AudioObjectPropertyAddress address{
        kAudioDevicePropertyStreamConfiguration,
        input ? kAudioDevicePropertyScopeInput : kAudioDevicePropertyScopeOutput,
        kAudioObjectPropertyElementMain,
    };
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(identifier, &address, 0, nullptr, &size) != noErr || size == 0) {
        return 0;
    }
    std::vector<uint8_t> storage(size);
    auto *buffers = reinterpret_cast<AudioBufferList *>(storage.data());
    if (AudioObjectGetPropertyData(identifier, &address, 0, nullptr, &size, buffers) != noErr) {
        return 0;
    }
    uint32_t channels = 0;
    for (UInt32 index = 0; index < buffers->mNumberBuffers; ++index) {
        channels += buffers->mBuffers[index].mNumberChannels;
    }
    return channels;
}

struct State {
    explicit State(const ps_aec_config &config)
        : config(config),
          capture(config.capture_capacity_frames),
          playback(config.playback_capacity_frames) {}

    ps_aec_config config;
    FloatRing capture;
    FloatRing playback;
    std::atomic<FatalError> fatal{FatalError::none};
    std::atomic<bool> running{false};
    std::atomic<bool> playback_expected{false};
    std::atomic<uint64_t> capture_overflows{0};
    std::atomic<uint64_t> playback_overflows{0};
    std::atomic<uint64_t> playback_underruns{0};
    std::atomic<uint64_t> graph_restarts{0};
    std::atomic<uint64_t> route_changes{0};
};

float int16_to_float(int16_t value) {
    return static_cast<float>(value) / 32768.0f;
}

int16_t float_to_int16(float value) {
    const float clipped = std::max(-1.0f, std::min(value, 0.9999695f));
    return static_cast<int16_t>(std::lrint(clipped * 32768.0f));
}

std::string fatal_message(FatalError error) {
    switch (error) {
    case FatalError::capture_overflow:
        return "CoreAudio capture queue overflowed; audio continuity was lost";
    case FatalError::playback_overflow:
        return "CoreAudio playback queue overflowed; audio continuity was lost";
    case FatalError::route_changed:
        return "CoreAudio route changed; restart the client after selecting the desired default devices";
    case FatalError::graph_configuration:
        return "CoreAudio graph could not recover from the initial VoiceProcessingIO configuration change";
    case FatalError::none:
        return {};
    }
    return "unknown CoreAudio failure";
}

size_t render_playback_frames(State *state, float *target, size_t frame_count) {
    const size_t copied = state->playback.pop(target, frame_count, true);
    if (copied < frame_count) {
        std::fill(target + copied, target + frame_count, 0.0f);
        if (state->playback_expected.exchange(false, std::memory_order_acq_rel)) {
            state->playback_underruns.fetch_add(1, std::memory_order_relaxed);
        }
    }
    return copied;
}

} // namespace

@interface PSAECBridge : NSObject {
  @public
    std::unique_ptr<State> _state;
    AVAudioEngine *_engine;
    AVAudioInputNode *_input;
    AVAudioOutputNode *_output;
    AVAudioSourceNode *_source;
    AVAudioSinkNode *_sink;
    AVAudioFormat *_voiceFormat;
    AVAudioFormat *_playbackFormat;
    id _routeObserver;
    DeviceInfo _inputDevice;
    DeviceInfo _outputDevice;
}
- (instancetype)initWithConfig:(const ps_aec_config &)config error:(NSError **)error;
- (BOOL)start:(NSError **)error;
- (void)stop;
- (void)fillDiagnostics:(ps_aec_diagnostics *)diagnostics;
@end

@implementation PSAECBridge

- (instancetype)initWithConfig:(const ps_aec_config &)config error:(NSError **)error {
    self = [super init];
    if (self == nil) {
        return nil;
    }

    const AudioDeviceID inputIdentifier = default_device(true);
    const AudioDeviceID outputIdentifier = default_device(false);
    if (inputIdentifier == kAudioObjectUnknown || outputIdentifier == kAudioObjectUnknown) {
        if (error != nullptr) {
            *error = [NSError errorWithDomain:@"PopshotAEC"
                                         code:1
                                     userInfo:@{NSLocalizedDescriptionKey : @"default input/output device topology is unavailable"}];
        }
        return nil;
    }
    _inputDevice = device_info(inputIdentifier);
    _outputDevice = device_info(outputIdentifier);
    _state = std::make_unique<State>(config);
    _engine = [[AVAudioEngine alloc] init];
    _input = _engine.inputNode;
    _output = _engine.outputNode;

    if ([_input inputFormatForBus:0].sampleRate <= 0 || [_output outputFormatForBus:0].sampleRate <= 0) {
        if (error != nullptr) {
            *error = [NSError errorWithDomain:@"PopshotAEC"
                                         code:2
                                     userInfo:@{NSLocalizedDescriptionKey : @"default audio device format is unavailable"}];
        }
        return nil;
    }

    NSError *voiceError = nil;
    if (![_input setVoiceProcessingEnabled:YES error:&voiceError]) {
        if (error != nullptr) {
            *error = voiceError;
        }
        return nil;
    }
    _input.voiceProcessingBypassed = NO;
    _input.voiceProcessingAGCEnabled = YES;

    _voiceFormat = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:config.capture_rate channels:1];
    _playbackFormat = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:config.playback_rate channels:1];
    if (_voiceFormat == nil || _playbackFormat == nil) {
        if (error != nullptr) {
            *error = [NSError errorWithDomain:@"PopshotAEC"
                                         code:3
                                     userInfo:@{NSLocalizedDescriptionKey : @"unsupported CoreAudio client PCM format"}];
        }
        return nil;
    }

    State *state = _state.get();
    _source = [[AVAudioSourceNode alloc]
        initWithFormat:_playbackFormat
           renderBlock:^OSStatus(BOOL *isSilence,
                                 const AudioTimeStamp *,
                                 AVAudioFrameCount frameCount,
                                 AudioBufferList *outputData) {
             AudioBuffer &buffer = outputData->mBuffers[0];
             auto *target = static_cast<float *>(buffer.mData);
             if (target == nullptr) {
                 return kAudio_ParamError;
             }
             const size_t copied = render_playback_frames(state, target, frameCount);
             if (isSilence != nullptr) {
                 *isSilence = copied == 0;
             }
             buffer.mDataByteSize = frameCount * sizeof(float);
             return noErr;
           }];

    _sink = [[AVAudioSinkNode alloc]
        initWithReceiverBlock:^OSStatus(const AudioTimeStamp *, AVAudioFrameCount frameCount,
                                        const AudioBufferList *inputData) {
          const AudioBuffer &buffer = inputData->mBuffers[0];
          const auto *source = static_cast<const float *>(buffer.mData);
          if (source == nullptr) {
              return kAudio_ParamError;
          }
          if (!state->capture.push(source, frameCount)) {
              state->capture_overflows.fetch_add(1, std::memory_order_relaxed);
              FatalError expected = FatalError::none;
              state->fatal.compare_exchange_strong(expected, FatalError::capture_overflow, std::memory_order_acq_rel);
              return kAudioUnitErr_TooManyFramesToProcess;
          }
          return noErr;
        }];

    [_engine attachNode:_source];
    [_engine attachNode:_sink];
    [_engine connect:_source to:_output format:_voiceFormat];
    [_engine connect:_input to:_sink format:_voiceFormat];
    [_engine prepare];
    return self;
}

- (BOOL)start:(NSError **)error {
    if (_state->running.load(std::memory_order_acquire)) {
        return YES;
    }
    if (![_engine startAndReturnError:error]) {
        return NO;
    }
    if (!_input.isVoiceProcessingEnabled || _input.isVoiceProcessingBypassed) {
        [_engine stop];
        if (error != nullptr) {
            *error = [NSError errorWithDomain:@"PopshotAEC"
                                         code:4
                                     userInfo:@{NSLocalizedDescriptionKey : @"VoiceProcessingIO did not become active"}];
        }
        return NO;
    }
    _state->running.store(true, std::memory_order_release);
    State *state = _state.get();
    AVAudioEngine *engine = _engine;
    const AudioDeviceID expectedInput = _inputDevice.identifier;
    const AudioDeviceID expectedOutput = _outputDevice.identifier;
    const double expectedInputRate = _inputDevice.sample_rate;
    const double expectedOutputRate = _outputDevice.sample_rate;
    _routeObserver = [[NSNotificationCenter defaultCenter]
        addObserverForName:AVAudioEngineConfigurationChangeNotification
                    object:_engine
                     queue:nil
                usingBlock:^(NSNotification *) {
                  const AudioDeviceID currentInput = default_device(true);
                  const AudioDeviceID currentOutput = default_device(false);
                  const DeviceInfo currentInputInfo = device_info(currentInput);
                  const DeviceInfo currentOutputInfo = device_info(currentOutput);
                  const bool unchanged = currentInput == expectedInput && currentOutput == expectedOutput &&
                                         std::abs(currentInputInfo.sample_rate - expectedInputRate) < 0.5 &&
                                         std::abs(currentOutputInfo.sample_rate - expectedOutputRate) < 0.5;
                  if (unchanged) {
                      if (engine.isRunning) {
                          return;
                      }
                      // On macOS, VoiceProcessingIO creates its aggregate device
                      // asynchronously and stops the engine once while settling.
                      // The documented engine notification contract preserves
                      // attached nodes and connections, so one same-route restart
                      // completes startup. Any later configuration event is fatal.
                      uint64_t expectedRestarts = 0;
                      if (state->graph_restarts.compare_exchange_strong(
                              expectedRestarts, 1, std::memory_order_acq_rel)) {
                          NSError *restartError = nil;
                          if ([engine startAndReturnError:&restartError]) {
                              state->running.store(true, std::memory_order_release);
                              return;
                          }
                          FatalError expectedFatal = FatalError::none;
                          state->fatal.compare_exchange_strong(
                              expectedFatal, FatalError::graph_configuration, std::memory_order_acq_rel);
                          return;
                      }
                  }
                  state->route_changes.fetch_add(1, std::memory_order_relaxed);
                  FatalError expected = FatalError::none;
                  state->fatal.compare_exchange_strong(expected, FatalError::route_changed, std::memory_order_acq_rel);
                }];
    return YES;
}

- (void)stop {
    if (_routeObserver != nil) {
        [[NSNotificationCenter defaultCenter] removeObserver:_routeObserver];
        _routeObserver = nil;
    }
    if (_engine.isRunning) {
        [_engine stop];
    }
    _state->running.store(false, std::memory_order_release);
    _state->playback.clear();
    _state->capture.clear();
}

- (void)fillDiagnostics:(ps_aec_diagnostics *)diagnostics {
    std::memset(diagnostics, 0, sizeof(*diagnostics));
    diagnostics->abi_version = PS_AEC_ABI_VERSION;
    diagnostics->running = _state->running.load(std::memory_order_acquire) && _engine.isRunning;
    diagnostics->voice_processing_enabled = _input.isVoiceProcessingEnabled;
    diagnostics->voice_processing_bypassed = _input.isVoiceProcessingBypassed;
    diagnostics->agc_enabled = _input.isVoiceProcessingAGCEnabled;
    diagnostics->capture_rate = _state->config.capture_rate;
    diagnostics->playback_rate = _state->config.playback_rate;
    diagnostics->native_input_rate = _inputDevice.sample_rate;
    diagnostics->native_output_rate = _outputDevice.sample_rate;
    diagnostics->input_latency_ms = _input.presentationLatency * 1000.0;
    diagnostics->output_latency_ms = _output.presentationLatency * 1000.0;
    diagnostics->io_buffer_frames = std::max(_inputDevice.buffer_frames, _outputDevice.buffer_frames);
    diagnostics->capture_queued_frames = static_cast<uint32_t>(_state->capture.size());
    diagnostics->playback_queued_frames = static_cast<uint32_t>(_state->playback.size());
    diagnostics->capture_overflows = _state->capture_overflows.load(std::memory_order_relaxed);
    diagnostics->playback_overflows = _state->playback_overflows.load(std::memory_order_relaxed);
    diagnostics->playback_underruns = _state->playback_underruns.load(std::memory_order_relaxed);
    diagnostics->graph_restarts = _state->graph_restarts.load(std::memory_order_relaxed);
    diagnostics->route_changes = _state->route_changes.load(std::memory_order_relaxed);
    copy_text(_inputDevice.name, diagnostics->input_device_name, sizeof(diagnostics->input_device_name));
    copy_text(_inputDevice.uid, diagnostics->input_device_uid, sizeof(diagnostics->input_device_uid));
    copy_text(_outputDevice.name, diagnostics->output_device_name, sizeof(diagnostics->output_device_name));
    copy_text(_outputDevice.uid, diagnostics->output_device_uid, sizeof(diagnostics->output_device_uid));
}

- (void)dealloc {
    [self stop];
}

@end

namespace {

PSAECBridge *bridge_from_handle(void *handle) {
    return (__bridge PSAECBridge *)handle;
}

bool check_handle(void *handle, char *error, size_t error_size) {
    if (handle != nullptr) {
        return true;
    }
    copy_error("invalid CoreAudio AEC handle", error, error_size);
    return false;
}

bool check_fatal(PSAECBridge *bridge, char *error, size_t error_size) {
    const FatalError fatal = bridge->_state->fatal.load(std::memory_order_acquire);
    if (fatal == FatalError::none) {
        return true;
    }
    copy_error(fatal_message(fatal), error, error_size);
    return false;
}

} // namespace

extern "C" uint32_t ps_aec_abi_version(void) {
    return PS_AEC_ABI_VERSION;
}

extern "C" void *ps_aec_create(const ps_aec_config *config,
                                ps_aec_diagnostics *diagnostics,
                                char *error,
                                size_t error_size) {
    @autoreleasepool {
        @try {
            if (config == nullptr || config->abi_version != PS_AEC_ABI_VERSION) {
                copy_error("invalid CoreAudio AEC configuration or ABI", error, error_size);
                return nullptr;
            }
            if ((config->capture_rate != 16000 && config->capture_rate != 24000) ||
                (config->playback_rate != 16000 && config->playback_rate != 24000) ||
                config->capture_capacity_frames == 0 || config->playback_capacity_frames == 0) {
                copy_error("unsupported CoreAudio AEC PCM format or queue capacity", error, error_size);
                return nullptr;
            }
            const AVAuthorizationStatus permission =
                [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio];
            if (permission == AVAuthorizationStatusDenied || permission == AVAuthorizationStatusRestricted) {
                copy_error("microphone access permission is denied", error, error_size);
                return nullptr;
            }
            NSError *nativeError = nil;
            PSAECBridge *bridge = [[PSAECBridge alloc] initWithConfig:*config error:&nativeError];
            if (bridge == nil) {
                copy_error(describe_error(nativeError), error, error_size);
                return nullptr;
            }
            if (diagnostics != nullptr) {
                [bridge fillDiagnostics:diagnostics];
            }
            return (__bridge_retained void *)bridge;
        } @catch (NSException *exception) {
            copy_error(std::string("CoreAudio graph exception: ") + exception.reason.UTF8String, error, error_size);
            return nullptr;
        }
    }
}

extern "C" int ps_aec_start(void *handle, char *error, size_t error_size) {
    @autoreleasepool {
        if (!check_handle(handle, error, error_size)) {
            return -1;
        }
        @try {
            NSError *nativeError = nil;
            if (![bridge_from_handle(handle) start:&nativeError]) {
                copy_error(describe_error(nativeError), error, error_size);
                return -1;
            }
            return 0;
        } @catch (NSException *exception) {
            copy_error(std::string("CoreAudio start exception: ") + exception.reason.UTF8String, error, error_size);
            return -1;
        }
    }
}

extern "C" int ps_aec_write_playback(void *handle,
                                      const int16_t *samples,
                                      size_t frames,
                                      char *error,
                                      size_t error_size) {
    if (!check_handle(handle, error, error_size) || samples == nullptr) {
        return -1;
    }
    PSAECBridge *bridge = bridge_from_handle(handle);
    if (!check_fatal(bridge, error, error_size)) {
        return -1;
    }
    std::vector<float> converted(frames);
    std::transform(samples, samples + frames, converted.begin(), int16_to_float);
    if (!bridge->_state->playback.push(converted.data(), converted.size())) {
        bridge->_state->playback_overflows.fetch_add(1, std::memory_order_relaxed);
        FatalError expected = FatalError::none;
        bridge->_state->fatal.compare_exchange_strong(expected, FatalError::playback_overflow, std::memory_order_acq_rel);
        copy_error(fatal_message(FatalError::playback_overflow), error, error_size);
        return -1;
    }
    bridge->_state->playback_expected.store(true, std::memory_order_release);
    return 0;
}

extern "C" int ps_aec_read_capture(void *handle,
                                    int16_t *samples,
                                    size_t capacity_frames,
                                    uint32_t timeout_ms,
                                    char *error,
                                    size_t error_size) {
    if (!check_handle(handle, error, error_size) || samples == nullptr || capacity_frames == 0) {
        return -1;
    }
    PSAECBridge *bridge = bridge_from_handle(handle);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    while (bridge->_state->capture.size() == 0) {
        if (!check_fatal(bridge, error, error_size)) {
            return -1;
        }
        if (std::chrono::steady_clock::now() >= deadline) {
            return 0;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    if (!check_fatal(bridge, error, error_size)) {
        return -1;
    }
    std::vector<float> converted(capacity_frames);
    const size_t frames = bridge->_state->capture.pop(converted.data(), capacity_frames);
    std::transform(converted.begin(), converted.begin() + frames, samples, float_to_int16);
    return static_cast<int>(frames);
}

extern "C" void ps_aec_clear_playback(void *handle) {
    if (handle == nullptr) {
        return;
    }
    PSAECBridge *bridge = bridge_from_handle(handle);
    bridge->_state->playback_expected.store(false, std::memory_order_release);
    bridge->_state->playback.clear();
}

extern "C" int ps_aec_get_diagnostics(void *handle, ps_aec_diagnostics *diagnostics) {
    if (handle == nullptr || diagnostics == nullptr) {
        return -1;
    }
    @autoreleasepool {
        [bridge_from_handle(handle) fillDiagnostics:diagnostics];
    }
    return 0;
}

extern "C" void ps_aec_stop(void *handle) {
    if (handle == nullptr) {
        return;
    }
    @autoreleasepool {
        [bridge_from_handle(handle) stop];
    }
}

extern "C" void ps_aec_destroy(void *handle) {
    if (handle == nullptr) {
        return;
    }
    @autoreleasepool {
        PSAECBridge *bridge = (__bridge_transfer PSAECBridge *)handle;
        [bridge stop];
        bridge = nil;
    }
}

extern "C" size_t ps_aec_device_report(char *buffer, size_t buffer_size) {
    @autoreleasepool {
        AudioObjectPropertyAddress address{
            kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
        UInt32 size = 0;
        std::ostringstream report;
        if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &address, 0, nullptr, &size) == noErr) {
            std::vector<AudioDeviceID> devices(size / sizeof(AudioDeviceID));
            if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, nullptr, &size, devices.data()) == noErr) {
                const AudioDeviceID defaultInput = default_device(true);
                const AudioDeviceID defaultOutput = default_device(false);
                for (AudioDeviceID identifier : devices) {
                    const DeviceInfo info = device_info(identifier);
                    report << "id=" << identifier << " name=\"" << info.name << "\" uid=\"" << info.uid
                           << "\" input_channels=" << channel_count(identifier, true)
                           << " output_channels=" << channel_count(identifier, false)
                           << " sample_rate=" << info.sample_rate
                           << " buffer_frames=" << info.buffer_frames;
                    if (identifier == defaultInput) {
                        report << " default_input";
                    }
                    if (identifier == defaultOutput) {
                        report << " default_output";
                    }
                    report << "\n";
                }
            }
        }
        const std::string value = report.str();
        const size_t required = value.size() + 1;
        if (buffer != nullptr && buffer_size > 0) {
            std::snprintf(buffer, buffer_size, "%s", value.c_str());
        }
        return required;
    }
}

extern "C" int ps_aec_self_test(char *error, size_t error_size) {
    FloatRing ring(8);
    const float input[] = {0.0f, 0.25f, -0.5f, 0.75f, -1.0f};
    float output[8] = {};
    if (!ring.push(input, 5) || ring.size() != 5 || ring.pop(output, 3) != 3 || output[1] != 0.25f) {
        copy_error("native ring buffer push/pop self-test failed", error, error_size);
        return -1;
    }
    ring.clear();
    if (ring.size() != 0 || ring.pop(output, 8, true) != 0) {
        copy_error("native ring buffer clear self-test failed", error, error_size);
        return -1;
    }
    FloatRing arbitrary(17);
    float expected = 1.0f;
    const size_t callback_sizes[] = {1, 3, 7, 2, 4};
    for (const size_t callback_size : callback_sizes) {
        float callback_input[7] = {};
        float callback_output[7] = {};
        for (size_t index = 0; index < callback_size; ++index) {
            callback_input[index] = expected + static_cast<float>(index);
        }
        if (!arbitrary.push(callback_input, callback_size) ||
            arbitrary.pop(callback_output, callback_size) != callback_size) {
            copy_error("native arbitrary callback-size self-test failed", error, error_size);
            return -1;
        }
        for (size_t index = 0; index < callback_size; ++index) {
            if (callback_output[index] != callback_input[index]) {
                copy_error("native callback ordering self-test failed", error, error_size);
                return -1;
            }
        }
        expected += static_cast<float>(callback_size);
    }
    const int16_t positive = float_to_int16(int16_to_float(16384));
    const int16_t clipped = float_to_int16(2.0f);
    if (std::abs(static_cast<int>(positive) - 16384) > 1 || clipped != 32767) {
        copy_error("native PCM conversion self-test failed", error, error_size);
        return -1;
    }
    const ps_aec_config offline_config{PS_AEC_ABI_VERSION, 16000, 16000, 16, 16};
    State offline(offline_config);
    for (int iteration = 0; iteration < 3; ++iteration) {
        const float short_playback[] = {0.5f, -0.25f};
        float rendered[5] = {1.0f, 1.0f, 1.0f, 1.0f, 1.0f};
        offline.running.store(true, std::memory_order_release);
        offline.playback_expected.store(true, std::memory_order_release);
        if (!offline.playback.push(short_playback, 2) || render_playback_frames(&offline, rendered, 5) != 2 ||
            rendered[0] != 0.5f || rendered[1] != -0.25f || rendered[2] != 0.0f || rendered[4] != 0.0f) {
            copy_error("native underrun-silence self-test failed", error, error_size);
            return -1;
        }
        offline.running.store(false, std::memory_order_release);
        offline.playback.clear();
        offline.capture.clear();
    }
    if (offline.playback_underruns.load(std::memory_order_relaxed) != 3 || offline.playback.size() != 0 ||
        offline.capture.size() != 0) {
        copy_error("native repeated lifecycle self-test failed", error, error_size);
        return -1;
    }
    return 0;
}
