#!/bin/bash
set -eu
root=${LLAMA_ROOT:-"$HOME/llama.cpp"}
b="$root/build/bin"
g++ -std=c++17 -O2 -DNDEBUG -DGGML_BACKEND_SHARED -DGGML_SHARED -DGGML_USE_CPU -DGGML_USE_CUDA -DLLAMA_SHARED -DLLAMA_SUBPROCESS \
  -I"$root"/{tools/server,tools/mtmd,common,vendor,include,ggml/include,src} routes.cpp \
  -L"$b" -Wl,-rpath,"$b" -lllama-server-impl -lllama-common -lllama -lggml -lggml-base -pthread -o routes
