# AMC Peripheral

This repository (`amc_peripheral`) hosts the backend services, community Discord bots, and auxiliary tools for the ASEAN Motor Club's MotorTown community. Ideally, this should be the place for community members to contribute their own custom bots, cogs, or mini-sites.

## ASEAN City

The community bot includes an optional [ASEAN City cog](amc_peripheral/bot/aseancity_cog.py). Set `ASEANCITY_API_URL` and `ASEANCITY_STATUS_CHANNEL_ID` in the amc-bot service environment for an updating status board. The board can share Motor Town's status channel. Use a separate `ASEANCITY_GAME_CHAT_CHANNEL_ID` for ASEAN City.

For two-way chat, pair `ASEANCITY_BRIDGE_TOKEN` with the dedicated host's `DISCORD_BRIDGE_TOKEN` and `ASEANCITY_WEBHOOK_SECRET` with the signing secret for its `amc-discord` subscription. The receiver defaults to `http://127.0.0.1:7012/webhooks/aseancity`. See **AMC Discord** in `aseancity/docs/DEDICATED_SERVER.md` for the full configuration, optional feeds and permissions. Keep `ASEANCITY_API_TOKEN` unset unless the bot should have management access.

In the Nix development shell, run `ASEANCITY_TEST_ROOT="$HOME/aseancity" python -m pytest -q tests/test_aseancity_cog.py` to test with a real local game server and mocked Discord channels.

## Dependency Management with `uv`

This project uses [uv](https://github.com/astral-sh/uv) for fast, reliable Python package management and project isolation.

### Installation

If you don't have `uv` installed, you can install it using:

```bash
curl -LsSf https://astral-sh.uv/install.sh | sh
```

### Project Setup

To install all dependencies (including development dependencies) and create a local virtual environment:

```bash
uv sync
```

### Running the Bot

To run the bot using the entry points defined in `pyproject.toml`:

```bash
uv run amc_bot
```

### Running the Radio

To run the radio service:

```bash
uv run amc_radio
```

## Testing

We use `pytest` along with `pytest-asyncio` and `dpytest` to verify the bot's functionality and Cog logic.

### Running All Tests

To execute the entire test suite:

```bash
uv run pytest
```

### Running Specific Tests

To run a specific test file (e.g., the task lifecycle tests):

```bash
uv run pytest tests/test_knowledge_cog_tasks.py
```

### Test Suite Overview

- **`tests/test_knowledge_cog.py`**: Contains tests for the core logic, AI helper functions, and message processing of the `KnowledgeCog`.
- **`tests/test_knowledge_cog_tasks.py`**: Verifies that background tasks (like `regular_announcement` and `rent_reminders`) are correctly initialized, started, and cancelled during the Cog's lifecycle.

## Configuration

Configuration is managed via `motortown_backend/settings.py` and supports environment variable overrides using a `.env` file. Refer to `settings.py` for a full list of available settings.

### Discord Bot Intents

This bot requires the following **Privileged Gateway Intents** to be enabled in the [Discord Developer Portal](https://discord.com/developers/applications):

1.  **Server Members Intent**: Required for looking up player names and plot ownership in `rent_reminders`.
2.  **Message Content Intent**: Required for reading message contents for AI help, translation, and moderation.

Ensure these are toggled **ON** under the "Bot" tab of your application settings.

## Development

### Pre-Push Hooks (Nix)

If you're using Nix with `direnv`, the pre-push hooks are **automatically installed** when you enter the dev shell:

```bash
# Enter the dev shell (hooks are installed automatically)
nix develop

# Or if using direnv, just cd into the project
direnv allow
```

The hooks will run the following checks before each `git push`:
- **ruff**: Linting and formatting
- **pyrefly**: Type checking
- **pytest**: Tests

### Pre-Push Hooks (Manual)

If you're not using Nix, you can install the pre-push hook manually:

```bash
ln -sf ../../scripts/pre-push .git/hooks/pre-push
```

### Running Checks Manually

```bash
# Lint
uv run ruff check .

# Format check
uv run ruff format --check .

# Type check
uv run pyrefly check .

# Tests
uv run pytest
```

### Code Quality Tools

| Tool | Purpose | Command |
|------|---------|---------|
| ruff | Linting & formatting | `uv run ruff check .` |
| pyrefly | Type checking | `uv run pyrefly check .` |
| pytest | Testing | `uv run pytest` |


