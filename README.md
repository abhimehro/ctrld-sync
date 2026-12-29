# Control D Sync

[![CodeScene general](https://codescene.io/images/analyzed-by-codescene-badge.svg)](https://codescene.io/projects/80823)
[![Tests](https://github.com/abhimehro/ctrld-sync/actions/workflows/test.yml/badge.svg)](https://github.com/abhimehro/ctrld-sync/actions/workflows/test.yml)
[![Sync](https://github.com/abhimehro/ctrld-sync/actions/workflows/sync.yml/badge.svg)](https://github.com/abhimehro/ctrld-sync/actions/workflows/sync.yml)
[![Bandit](https://github.com/abhimehro/ctrld-sync/actions/workflows/bandit.yml/badge.svg)](https://github.com/abhimehro/ctrld-sync/actions/workflows/bandit.yml)
[![Changelog Status](https://github.com/abhimehro/ctrld-sync/actions/workflows/changelog.yml/badge.svg)](https://github.com/abhimehro/ctrld-sync/actions/workflows/changelog.yml)
[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

[![CodeScene Average Code Health](https://codescene.io/projects/80823/status-badges/average-code-health)](https://codescene.io/projects/80823)
[![CodeScene Hotspot Code Health](https://codescene.io/projects/80823/status-badges/hotspot-code-health)](https://codescene.io/projects/80823)
[![CodeScene System Mastery](https://codescene.io/projects/80823/status-badges/system-mastery)](https://codescene.io/projects/80823)
[![CodeScene Missed Goals](https://codescene.io/projects/80823/status-badges/missed-goals)](https://codescene.io/projects/80823)
![CodeRabbit Pull Request Reviews](https://img.shields.io/coderabbit/prs/github/abhimehro/ctrld-sync?utm_source=oss&utm_medium=github&utm_campaign=abhimehro%2Fctrld-sync&labelColor=171717&color=FF570A&link=https%3A%2F%2Fcoderabbit.ai&label=CodeRabbit+Reviews)

[![SonarQube Cloud](https://sonarcloud.io/images/project_badges/sonarcloud-highlight.svg)](https://sonarcloud.io/summary/new_code?id=abhimehro_ctrld-sync)

A tiny Python CLI that keeps your Control D Folders in sync with a set of remote
block-lists. The code is split into focused modules; `main.py` is only the
CLI/bootstrap entry point.

See [CHANGELOG.md](CHANGELOG.md) for a full list of changes between versions.

## What it does

1. Downloads the current JSON block-lists.
2. Writes a local recovery snapshot of the planned folders (before any deletes).
3. Deletes any existing folders with the same names.
4. Re-creates the folders and pushes all rules in batches.
5. If the recreate/apply phase fails (or a prior run was interrupted), restores
   missing folders from the recovery snapshot so the remote profile is not left
   in an unrecoverable incomplete state.

### Recovery storage

Snapshots live under the process cache directory (`get_cache_dir()`), typically
`~/.cache/ctrld-sync` on Linux or `$XDG_CACHE_HOME/ctrld-sync` when set.

Cross-run recovery only works if that directory survives interruption:

- **Docker Compose:** mounts `./cache` at `/app/.cache` and sets
  `XDG_CACHE_HOME=/app/.cache` so `appuser` writes recovery files on the volume.
- **GitHub Actions `sync.yml`:** sets `XDG_CACHE_HOME` to the workspace `.cache`
  path and restores/saves `.cache/ctrld-sync` between scheduled runs.
- **Local/systemd:** keep the same `XDG_CACHE_HOME` (or home cache) across
  invocations; clearing the cache discards pending recovery journals.

## Quick start

### Obtain Control D API token

1. Log in to your Control D account.
2. Navigate to the "Preferences > API" section.
3. Click the "+" button to create a new API token.
4. Copy the token value.

### Obtain Control D profile ID

1. Log in to your Control D account.
2. Open the Profile you want to sync.
3. Copy the profile ID from the URL.

```
https://controld.com/dashboard/profiles/741861frakbm/filters
                                        ^^^^^^^^^^^^
```

### Configure the script

1. **Clone & install**

   ```bash
   git clone https://github.com/abhimehro/ctrld-sync.git
   cd ctrld-sync
   ```

2. **Install dependencies**

   ```bash
   uv sync
   ```

   Dev tools (pytest, ruff, mypy, pre-commit, etc.) install via the `dev`
   dependency group (`[tool.uv] default-groups = ["dev"]`). CI workflows still
   run `uv sync --all-extras`, which is equivalent while there are no optional
   extras.

3. **Configure secrets** Create a `.env` file (or set GitHub secrets) with:

   ```env
   TOKEN=your_control_d_api_token
   PROFILE=your_profile_id  # or comma-separated list of profile ids (e.g. your_id_1,your_id_2)
   ```

   For GitHub Actions, set `TOKEN` and `PROFILE` secrets to the raw values (not
   the full `TOKEN=...` / `PROFILE=...` lines).

4. **Configure Folders**

   You can configure which folders to sync using a YAML configuration file
   instead of editing `main.py`:

   ```bash
   cp config.yaml.example config.yaml
   # Edit config.yaml to add, remove, or change folder URLs
   ```

   **Configuration file locations** (checked in order):
   1. `--config FILE` CLI flag
   2. `config.yaml` or `config.yml` in the current directory
   3. `~/.ctrld-sync/config.yaml` or `~/.ctrld-sync/config.yml`
   4. Built-in defaults (the `DEFAULT_FOLDER_URLS` list in `config.py`)

   By default, only `raw.githubusercontent.com`, `github.com`, and
   `yokoffing.github.io` are accepted as blocklist hosts. Control D hosts
   (`api.controld.com`) are pinned for API calls only and are not valid
   blocklist sources. You can override the blocklist allowlist with
   `allowed_blocklist_domains` in `config.yaml` if you need to trust additional
   sources.

   **Example `config.yaml`:**

   ```yaml
   folders:
     - name: "Native Tracker – Amazon"
       url: "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/controld/native-tracker-amazon-folder.json"
       action: "block"

     - name: "Apple Private Relay – Allow"
       url: "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/controld/apple-private-relay-allow-folder.json"
       action: "allow"
   ```

   Alternatively, you can still pass folder URLs directly on the command line
   (these override any config file):

   ```bash
   uv run python main.py --folder-url https://example.com/my-blocklist.json
   ```

   Or point to a specific config file:

   ```bash
   uv run python main.py --config /path/to/my-config.yaml
   ```

   The script includes 23 default folder URLs from
   [hagezi's dns-blocklists](https://github.com/hagezi/dns-blocklists) covering:
   - Native tracker blocking (Amazon, Apple, Samsung, etc.)
   - Badware and spam protection
   - Allow lists for common services

> [!NOTE]
> Currently only Folders with one action are supported. Either "Block" or
> "Allow" actions are supported.

5. **Run locally**

   ```bash
   uv run python main.py --dry-run                          # plan only, no API calls
   uv run python main.py --dry-run --plan-json plan.json    # machine-readable dry-run output
   uv run python main.py --profiles your_id                 # live run (requires TOKEN)
   ```

6. **Run in CI** The included GitHub Actions workflow
   (`.github/workflows/sync.yml`) runs the sync script daily at 02:00 UTC and
   can also be triggered manually via workflow dispatch.

### Configure GitHub Actions

1. Fork this repo.
2. Go to the "Actions" Tab and enable actions.
3. Go to the Repo Settings.
4. Under "Secrets and variables > Actions" create the following secrets like
   above, under "Repository secrets":
   - `TOKEN`: your Control D API token
   - `PROFILE`: your Control D profile ID(s)

## CLI Flags

| Flag                        | Description                                                                              |
| --------------------------- | ---------------------------------------------------------------------------------------- |
| `--dry-run`                 | Plan only — preview changes without making API calls                                     |
| `--profiles ID[,ID]`        | Comma-separated profile IDs (overrides `PROFILE` env var)                                |
| `--folder-url URL`          | Folder JSON URL (repeatable; overrides config file)                                      |
| `--config FILE` / `-c FILE` | Path to YAML config file                                                                 |
| `--no-delete`               | Do not delete/recreate existing folders that match the source list; update them in place |
| `--plan-json FILE`          | Write the plan as JSON to FILE (recommended with `--dry-run` for CI diffing)             |
| `--clear-cache`             | Purge the persistent blocklist cache and exit                                            |

## Environment Variables

| Variable   | Description                                                                                                                                                                                                                |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TOKEN`    | Control D API token (required for live runs)                                                                                                                                                                               |
| `PROFILE`  | Control D profile ID(s), comma-separated (required for live runs)                                                                                                                                                          |
| `NO_COLOR` | Set to any non-empty value to disable ANSI colour output (https://no-color.org/)                                                                                                                                           |
| `JSON_LOG` | Set to `1` (or any non-empty value) to emit structured JSON log lines instead of human-readable coloured text. Useful for observability pipelines (Datadog, CloudWatch, Loki, etc.). Automatically disables colour output. |

**JSON log example:**

```json
{
  "time": "2026-03-03T13:00:00Z",
  "level": "INFO",
  "logger": "control-d-sync",
  "message": "Syncing folder dns-block-list"
}
```

## Requirements

- Python 3.13+
- Runtime dependencies (install with `uv sync`; dev tools included by default):
  - `httpx` – HTTP client
  - `python-dotenv` – `.env` file support
  - `pyyaml` – YAML configuration file support

## Testing

This project includes a comprehensive test suite to ensure code quality and
correctness.

### Running Tests

**Basic test execution:**

```bash
# Install dependencies (dev group is on by default)
uv sync

# Run all tests (includes root test_main.py)
uv run pytest tests/ test_main.py -v
```

**Parallel test execution:**

```bash
# Run tests in parallel using all available CPU cores
uv run pytest tests/ test_main.py -n auto

# Run with specific number of workers
uv run pytest tests/ test_main.py -n 4
```

### Linting & Type Checking

```bash
# Run linter
uv run ruff check .

# Run type checker on all source modules
uv run mypy main.py models.py validation.py config.py display/ gh_client.py sync/ api_client.py cache.py fix_env.py
```

### Development Workflow

```bash
# Run tests sequentially
uv run pytest tests/ test_main.py -v

# Run specific test file
uv run pytest tests/test_security.py -v

# Run tests matching pattern
uv run pytest tests/ -k "test_validation" -v
```

## Release Process

This project uses manual releases via GitHub Releases. To create a new release:

1. **Ensure all changes are tested and merged to `main`**

   ```bash
   # Verify tests pass
   uv run pytest tests/ test_main.py -v

   # Verify security scans pass (bandit is in the `dev` dependency group; same as CI's `uv run`)
   uv run bandit -r main.py models.py validation.py config.py display/ gh_client.py sync/ api_client.py cache.py fix_env.py -ll
   ```

2. **Update version in `pyproject.toml`**

   ```toml
   [project]
   version = "0.2.0"  # Increment appropriately
   ```

3. **Create and push a version tag**

   ```bash
   git tag -a v0.2.0 -m "Release v0.2.0: Description of changes"
   git push origin v0.2.0
   ```

4. **Create GitHub Release**
   - Go to [Releases](https://github.com/abhimehro/ctrld-sync/releases)
   - Click "Draft a new release"
   - Select the tag you just created
   - Add release notes highlighting:
     - New features
     - Bug fixes
     - Breaking changes (if any)
     - Security updates
   - Publish the release

**Release Checklist:**

- [ ] All tests passing
- [ ] Security scans clean (Bandit)
- [ ] Version updated in `pyproject.toml`
- [ ] Git tag created and pushed
- [ ] GitHub Release created with notes
- [ ] Release announcement (optional)

## CI/CD & Dependency Caching

### CI/CD Workflows

| Workflow        | File              | Trigger                                                | Purpose                                                                          |
| --------------- | ----------------- | ------------------------------------------------------ | -------------------------------------------------------------------------------- |
| **Sync**        | `sync.yml`        | Daily at 02:00 UTC, manual dispatch                    | Main synchronization workflow — runs `main.py` to keep Control D folders in sync |
| **Test**        | `test.yml`        | Push/PR to `main`                                      | Full pytest; CI uses `uv sync --all-extras` (same deps as `uv sync`)             |
| **Lint**        | `lint.yml`        | Push/PR to `main`                                      | Ruff / style gate                                                                |
| **Typecheck**   | `typecheck.yml`   | Push/PR to `main`                                      | mypy on Python 3.13                                                              |
| **Performance** | `performance.yml` | Push to `main`; PRs changing performance-related paths | Performance regression checks                                                    |
| **Bandit**      | `bandit.yml`      | Push/PR to `main`, manual dispatch                     | Security vulnerability scanning for Python code                                  |

If CodeScene blocks a PR during review/salvage sessions, post:

```bash
/cs-agent skill:fix-code-health-degradations
```

Then resume verification after the remediation run completes.

### How Caching Works

The GitHub Actions workflows use automatic dependency caching to speed up CI
runs:

- **Cache Key**: Based on `uv.lock` (managed by `astral-sh/setup-uv@v7`)
- **Cache Location**: uv's shared cache directory (managed by
  `astral-sh/setup-uv@v7`)
- **Invalidation**: Automatic when `uv.lock` changes

### Expected Performance

- **First run** (cold cache): ~30-40 seconds for dependency installation
- **Subsequent runs** (warm cache): ~5-10 seconds for cache restoration
- **Cache hit rate**: Expected >80% for typical PR/commit workflows

### Maintaining Dependencies

**Important**: `pyproject.toml` is the single source of truth for dependencies.
After updating dependencies, regenerate the lockfile with `uv lock`.

When updating dependencies:

1. **Update `pyproject.toml`**

   ```toml
   [project]
   dependencies = [
       "httpx==0.29.0",
       "python-dotenv==1.2.4",
       "pyyaml==6.0.3",
   ]
   ```

2. **Regenerate the lockfile**

   ```bash
   uv lock
   ```

3. **Verify locally**
   ```bash
   uv sync
   uv run python main.py --help  # Smoke test
   ```

### Cache Debugging

If you suspect cache issues:

1. **Check cache hit/miss** in workflow logs:

   ```
   Run astral-sh/setup-uv@v7
   Cache restored successfully: true
   ```

2. **Manually clear cache** (if needed):
   - Go to Actions → Caches
   - Delete relevant uv cache entries
   - Re-run workflow to rebuild cache

3. **Verify dependencies are up to date**:
   ```bash
   uv sync
   uv run python main.py --help  # Smoke test
   ```
