Live captions in Retro TV Emulator

faster-whisper (SYSTRAN), MIT License (license.txt), runs the Whisper speech
models with these libraries, each in its own folder here:

- CTranslate2 (SYSTRAN and the OpenNMT Authors), MIT License.
- onnxruntime (Microsoft), MIT License; the parts it bundles are in
  ThirdPartyNotices.txt. It also runs the YAMNet sound model (see YAMNET).
- tokenizers (Hugging Face), Apache License 2.0.
- huggingface_hub (Hugging Face), Apache License 2.0.
- PyAV (the PyAV authors), BSD 3-Clause License, reads a show's sound.
- What huggingface_hub and onnxruntime need, each in its own folder:
  tqdm (MPL 2.0 and MIT), PyYAML (Kirill Simonov, MIT), filelock (MIT),
  packaging (Donald Stufft, Apache 2.0 or BSD 2-Clause) and hf_xet (Hugging
  Face, Apache 2.0).
- Whisper models: the tiny, base.en and small.en models in main/models/whisper,
  OpenAI's Whisper models (MIT License, Copyright (c) 2022 OpenAI) converted for
  CTranslate2 by SYSTRAN (the Systran/faster-whisper-* models, MIT License).

The caption speed test clip (main/models/whisper/caption_speed_test.flac) is
11 seconds of President John F. Kennedy's inaugural address (1961), a work of
the United States government and in the public domain.
