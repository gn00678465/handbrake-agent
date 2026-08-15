---
name: hba
description: Set up and operate the hba (handbrake-agent) AI video transcoding CLI. Use when installing hba, creating or diagnosing its LLM provider config (hba config init/show/validate/check), transcoding a video with hba or hba run, or when hba fails with a provider/model/API-key error.
---

# hba

`hba` transcodes video to H.265 using LLM-proposed encoding parameters (via LiteLLM: OpenRouter cloud, or LM Studio / Ollama local) and verifies quality with VMAF. All CLI output is Traditional Chinese; flags, YAML keys, and exit codes are ASCII — branch on exit codes, never on message text.

Flag-level detail lives in the environment, not here: `hba --help`, `hba run --help`, `hba config --help` (mirrored verbatim in `docs/hba_cli.md`, `docs/hba_run_cli.md`, `docs/hba_config_cli.md`).

## Prerequisite check

```bash
hba --version || uv run main.py --version   # installed vs from-source
ffmpeg -version && ffprobe -version          # required (VMAF needs FFmpeg)
HandBrakeCLI --version                       # optional — absent → add --ffmpeg to every transcode
```

From source: `uv run main.py …` everywhere `hba …` appears below. Global install: `uv tool install .`

## Provider setup — the gate is `hba config check` exiting 0

`check` makes one real, minimal LLM call. It is the only step that proves the config works (a running LM Studio with no model loaded passes every static check and fails here). Setup is complete when the gate passes; until then, keep iterating on the config.

Settings merge across layers, highest wins: CLI flags > TARGET argument > `./hba.yaml` (project) > `~/.config/hba/config.yaml` (home). There is no built-in default model — a missing config fails fast with a guidance message.

`hba config init` is an interactive wizard for humans. As an agent, write the YAML directly, then validate:

```bash
mkdir -p ~/.config/hba && cat > ~/.config/hba/config.yaml <<'EOF'
provider: openrouter
model: anthropic/claude-sonnet-4.5
env:
  OPENROUTER_API_KEY: sk-or-...   # or omit env: and export the variable in the shell
EOF
hba config validate && hba config check
```

Local providers instead:

```yaml
provider: lm_studio            # api_base is mandatory for lm_studio
model: qwen2.5-coder-32b-instruct
api_base: http://localhost:1234/v1
```

```yaml
provider: ollama               # auto-normalized to ollama_chat internally
model: qwen3:8b
```

`hba config show` prints every layer's file status and the merged result with per-key source labels — read it before editing anything.

### TARGET argument (all four config subcommands)

- Omitted → home layer (`~/.config/hba/config.yaml`).
- Directory (`.`, `/path`) → `<dir>/hba.yaml`, project semantics: its `env:` section is ignored (never put API keys there).
- `.yaml`/`.yml` path → explicit-file semantics: its `env:` is injected; usable later via `--config`.

Example: `hba config init .` scaffolds a project-layer `./hba.yaml`; `hba config validate ./team.yaml` checks a portable config.

## Transcoding

Fast parameter validation (seconds, not minutes — transcodes three sampled segments only):

```bash
hba video.mp4 --preview --vmaf 5 --yes [--ffmpeg]
```

Fully automatic end-to-end (iterate preview → best params → full transcode → cleanup):

```bash
hba run video.mp4 [--auto-loop 3] [--vmaf 5] [--vmaf-target 85] [--size-target 30]
```

`run` succeeds toward a dual objective: VMAF ≥ `--vmaf-target` AND size reduction ≥ `--size-target`. A qualifying preview saves `params_*.json`; reuse it to skip the LLM entirely: `hba run video.mp4 --params-file params_x.json`.

Batch: put shared flags plus an `inputs:` list in a YAML and pass `--config file.yaml` (annotated template: `docs/example/config.example.yaml`). YAML 1.1 gotcha: the key for `--yes` must be quoted — `"yes": true`.

## Failure triage

1. Guidance message about provider/model → the config layer you expected is not being read: `hba config show`, check per-key sources.
2. `hba config check` fails → its hint names the usual cause per provider (bad key / endpoint unreachable / model not loaded). Fix config, re-run the gate.
3. `run` stops early citing repeated identical parameters or consecutive AI failures → those are the loop's guardrails, not crashes. The LLM is not producing useful variation — try a stronger model (`--model`), add guidance (`--prompt`), or reuse a known-good `--params-file`.

## Safety

- Transcodes write new output files; sources are never modified. `run` Phase 3 deletes its own temporary preview/VMAF/params files only.
- `hba config check` and every analysis step spend real API tokens on cloud providers — run the gate once per config change, and reuse `--params-file` when repeating a transcode.
- API keys belong in the home layer `env:` or shell environment. Project-layer `env:` is ignored by design (a repo-committed `hba.yaml` must not be able to redirect keys); a warning about api_base + home-layer key means exactly that risk — verify the endpoint before proceeding.
