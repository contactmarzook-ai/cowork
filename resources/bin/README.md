# resources/bin/

Holds the `llama.cpp` Windows sidecar: `llama-server.exe` and its `*.dll` files. These files are git-ignored.

`scripts/build_windows.ps1` downloads a pinned, checksum-verified release into this folder (SPEC §11.2). You can also extract
`llama-<tag>-bin-win-cpu-x64.zip` from https://github.com/ggml-org/llama.cpp/releases here yourself.

If no binary is present, the backend runs in **mock LLM mode** (SPEC §7.4) so the UI and tests still work.
