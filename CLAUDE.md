# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Run tests (all)
uv run pytest tests/ -v

# Run a single test file
uv run pytest tests/test_cli_flags.py -v

# Run a single test class or case
uv run pytest tests/test_cli_flags.py::TestVmaf -v
uv run pytest tests/test_cli_flags.py::TestVmaf::test_vmaf_with_value -v

# Lint
uv run ruff check main.py cli/ tools/ tests/

# Format
uv run black main.py cli/ tools/ tests/

# Run the app (no need to activate venv)
uv run main.py video.mp4 --preview --vmaf --yes
uv run main.py run video.mp4
```

**All new CLI flag changes must pass the test suite in `tests/test_cli_flags.py`.**

## Architecture

### Entry Points

`main()` in `main.py` dispatches based on `sys.argv[1]`:

- **Legacy mode** (`_legacy_main`): default, supports all flags including `--batch`, `--auto-loop`, `--params-file`
- **Run subcommand** (`_run_main`): `hba run video.mp4` — runs Phase 1→2→3 workflow automatically
- **Config subcommand** (`cli.config_cmd.config_main`): `hba config {init,show,validate,check}` — builds and diagnoses provider settings; dispatched the same way as `run` (argv[1] stripped, then delegated)

Both processing modes use `VideoTranscoder.process_video()` as the core processing unit.

### Modular Flag System (`cli/flags/`)

Each flag is an independent module with a single `add_to(parser, **kwargs)` function. Flags are context-aware via keyword arguments:

| Flag module | Notable kwargs |
|-------------|---------------|
| `vmaf.py` | `run_mode=True` changes nargs/default behaviour |
| `auto_loop.py` | `run_mode=True` requires a value; legacy uses optional `nargs='?'` |
| `preview.py` | `include_toggle=False` omits `--preview` (run subcommand only needs `--preview-duration`) |
| `model.py` | accepts `default=` to override the default model name |

`cli/flags/__init__.py` re-exports all flag modules so `main.py` imports them with `from cli.flags import vmaf, model, ...`.

### Processing Pipeline (`VideoTranscoder.process_video`)

Five sequential steps printed as `[1/5]`…`[5/5]`:

1. **Video info** — `ffprobe` via `tools/video_info.py`
2. **Parameters** — AI analysis via `tools/ai_analyzer.py` (LiteLLM), or load from `--params-file`
3. **Transcode** — FFmpeg or HandBrake via `tools/transcoder.py` (tqdm progress bar driven by stderr/stdout)
4. **Quality verification** — VMAF (`tools/quality.py`, tqdm progress) or PSNR/SSIM
5. **Result** — size/compression report; in preview mode saves `params_*.json` if VMAF ≥ 85

LLM provider/model/api_base settings are read from `~/.config/hba/config.yaml` via `cli/provider_config.py`; API keys are supplied through shell environment variables (e.g. `OPENROUTER_API_KEY`), not the config file. `cli/config_cmd.py` (with `cli/config_init.py` for the interactive wizard and `cli/config_target.py` for the shared `TARGET` positional-argument resolution) builds on top of `provider_config.py` to provide `hba config init/show/validate/check` for creating and diagnosing that same provider settings. `TARGET` is a directory (project-layer semantics, `env:` not injected) or a `.yaml`/`.yml` path (explicit-file semantics, `env:` injected); see `docs/hba_config_cli.md`.

### Run Workflow (`_run_workflow`)

Three phases with automatic cleanup:
- **Phase 1**: Iterates preview+VMAF up to `--auto-loop N` times (default 2); stops early if VMAF ≥ `VMAF_GOOD_THRESHOLD` (85)
- **Phase 2**: Full transcode with best params from Phase 1
- **Phase 3**: Deletes all preview files, vmaf JSONs, and params JSONs

### tqdm Usage

Progress bars are used only in two places:
- **Transcoding** (`tools/transcoder.py`): parses `time=` from ffmpeg stderr or `XX.XX %` from HandBrake stdout; jumps to 100% on completion
- **VMAF calculation** (`tools/quality.py`): same ffmpeg `time=` parsing pattern; jumps to 100% on completion

After the `while` read loop ends, always call `pbar.update(total - pbar.n)` before `process.wait()` to ensure 100% display on early exit.

### Versioning

`pyproject.toml` is the single source of truth. `cli/flags/version.py` reads it at runtime via `importlib.metadata.version("handbrake-agent")`.

To bump the version, edit **only** `pyproject.toml`:

```toml
[project]
version = "1.1.0"
```

Then reinstall the package so the metadata is updated:

```bash
uv sync
```

Verify with:

```bash
uv run main.py --version
# handbrake-agent 1.1.0
```

### Key Constants

```python
# main.py
VMAF_GOOD_THRESHOLD = 85  # saves params and stops auto-loop early
```

## Agent skills

### Issue tracker

Issues live in this repo's GitHub Issues (`gn00678465/handbrake-agent`), operated via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The five canonical triage roles, each label string equal to its name. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context — one `CONTEXT.md` plus `docs/adr/` at the repo root. See `docs/agents/domain.md`.
