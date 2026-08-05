# Models, caches, and attribution

The machine-readable inventory is `models/models.lock.toml`. It is the source of truth for identity; this file explains handling and attribution.

## Cache policy

- Hugging Face snapshots use `POPSHOT_HF_HOME` (default `~/.cache/huggingface`). Parakeet is fetched by full revision with `snapshot_download`; Linux fetches only the NVIDIA `.nemo` checkpoint required by nano-parakeet.
- Torch Hub uses `POPSHOT_TORCH_HOME` (default `~/.cache/torch`). Silero is fetched only from its pinned Git commit.
- NLTK tokenizer/tagger data uses `POPSHOT_NLTK_DATA` and is acquired only through `models-fetch nltk`; both archives have exact SHA-256 pins in the model lock and are verified before extraction. Pipeline import and startup never download them.
- Ollama owns its model store. This repository verifies the full manifest digest but does not duplicate or pull the model.
- Docker owns the Kokoro layers and `kokoro-data` volume. This repository verifies container name, image ID, HTTP model advertisement, and usage-count opt-out.
- The optional ONNX service reads the separate `/Users/robesantoro/POP/Kokoro-82M-v1.0-ONNX` checkout in place. The lock records its Hugging Face revision, every graph digest, tokenizer/config digests, and every exposed English voice digest. No graph or voice is copied into either code repository.
- No model, voice asset, generated audio, or cache is committed. Use `POPSHOT_OFFLINE=true` after explicit prefetch; Step 2 must fail fast if required artifacts are absent.
- macOS acoustic echo cancellation uses Apple system frameworks. It downloads no AEC model, bundles no DSP weights, and produces no audio recording.

## License inventory

| Component | Identity | License / obligation |
|---|---|---|
| Hugging Face speech-to-speech | `v0.2.11` / locked commit | Apache-2.0; retain upstream notice and license. |
| Silero VAD v5 | `v5.1.2` / locked Git commit | MIT; retain copyright and license on redistribution. |
| NVIDIA Parakeet TDT 0.6B v3, MLX conversion | locked Hugging Face revision | CC BY 4.0; attribution is required. Preserve NVIDIA/original-model attribution and the conversion model card. |
| NVIDIA Parakeet TDT 0.6B v3, original checkpoint | locked Hugging Face revision | CC BY 4.0; attribution is required. Used by nano-parakeet on Linux CUDA. |
| NLTK `punkt_tab` and English perceptron-tagger data | locked archive SHA-256 values | Preserve each package's bundled README/license metadata; the English tagger declares MIT in the NLTK data index. |
| Ministral 3 8B in Ollama | locked Ollama manifest digest | Apache-2.0 according to the current Mistral model card and bundled Ollama license. |
| `docker-kokoro` server | locked source commit and local image ID | MIT according to `/opt/src/LICENSE.md` in the inspected image. |
| Local `docker-kokoro` Linux CUDA image with German Martin support | locked image ID and source commit | MIT according to the upstream repository metadata; retain the image's bundled notices before redistribution. |
| Kokoro-82M model | managed inside the container | Apache-2.0 according to the model card and image notice. |
| Kokoro-82M v1.0 ONNX conversion | locked separate Hugging Face checkout and graph SHA-256 | Apache-2.0 according to the conversion model card; keep model artifacts outside the code repositories. |
| Kikiri German Martin model and voicepack | managed inside the Linux CUDA container at a pinned Hugging Face revision | Apache-2.0 according to the model repository. |
| Container transitive software | current inspected image | Bundled notice lists BSD-3-Clause components and FFmpeg LGPL/GPL variants; review the built feature set before redistributing the image. |
| Apple VoiceProcessingIO / AVFAudio | macOS 14+ system frameworks from the installed Apple SDK | System-provided client dependency; no Apple framework binary, AEC model, or DSP asset is redistributed by this repository. Review the applicable Apple SDK and macOS terms for distribution. |

Primary references: [speech-to-speech](https://github.com/huggingface/speech-to-speech), [Silero license](https://github.com/snakers4/silero-vad/blob/master/LICENSE), [Parakeet MLX model card](https://huggingface.co/mlx-community/parakeet-tdt-0.6b-v3), [NVIDIA original model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3), [Ministral model card](https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512-BF16), [Kokoro model card](https://huggingface.co/hexgrad/Kokoro-82M), [docker-kokoro](https://github.com/hwdsl2/docker-kokoro), and [Apple voice processing](https://developer.apple.com/videos/play/wwdc2023/10235/).

Licenses and model cards can change independently of code. Revalidate every URL, license identifier, revision, attribution text, and container-bundled notice before upgrading or distributing artifacts. This inventory is engineering metadata, not legal advice.
