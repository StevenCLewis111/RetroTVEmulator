YAMNet sound model in Retro TV Emulator

main/models/yamnet/yamnet.onnx is Google's YAMNet sound model (from the
TensorFlow copy, version 1), converted to ONNX with tf2onnx. It names sounds
for the caption sound tags ([dog barking], [whistling] and the like).

- The YAMNet model: Copyright Google LLC, Apache License 2.0 (LICENSE.txt).
  Source: https://github.com/tensorflow/models/tree/master/research/audioset/yamnet
- yamnet_class_map.csv, the 521 sound class names, comes from the AudioSet
  ontology by Google, licensed under Creative Commons Attribution 4.0
  (https://creativecommons.org/licenses/by/4.0/). Source:
  https://research.google.com/audioset/
