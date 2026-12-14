# Setup instructions for an LLM

You have been given a checkout of this repository. Use the repository root as your working directory and complete the setup in order.

## 1. Check prerequisites

Confirm that Python 3.10 or later is available:

```sh
python3 --version
```

If `python3` is older than 3.10, stop and report that a newer Python interpreter is required.

## 2. Install the package and emit client configuration

Run the one-shot setup script from the repository root:

```sh
bash scripts/setup.sh
```

The script creates `.venv`, installs this package and its test dependency, creates a mailbox directory, and prints the MCP client configuration JSON. Preserve that JSON exactly when reporting completion. The setup mailbox is an empty destination until a NeoCSCP application is started with it.

## 3. Run the test suite

```sh
.venv/bin/python -m pytest
```

Report the pass/fail result. If tests fail, include the failing test names and concise error details.

## 4. Optionally start a live application session

When the user has supplied or identified a NeoCSCP executable and an existing machine home folder, start a fresh session with:

```sh
.venv/bin/python scripts/start_session.py \
  --app-binary /path/to/neocscp-machine \
  --home-folder /path/to/existing-machine-home
```

Wait for the helper to confirm that the application created its mailbox spools. The helper launches the application, creates a fresh mailbox directory and `[home]` ini, and prints the matching MCP client configuration. Use this session-specific JSON in place of the setup mailbox JSON when connecting to the running application. Do not invent an executable or home-folder path.

Add `--windowed` when the user needs the visible application shell; add `--headless` only when headless execution is intended. Do not pass both options.

## 5. Optional X1 fixture smoke test

The supplied `scripts/e2e_x1turbo.py` is an X1-specific test fixture. Run it only when an X1 executable and its ROM/font home are available:

```sh
.venv/bin/python scripts/e2e_x1turbo.py \
  --app-binary /path/to/x1turbo \
  --home-folder "$HOME/Documents/NeoCSCP/x1turboROM"
```

The fixture uses explicit `--headless` mode and creates its own temporary test session. Do not treat X1 names or keys as defaults for other machines.

## Completion report

Report the Python version, setup-script result, test-suite result, optional live-session or smoke-test result, and the exact MCP client configuration JSON emitted by setup (or by the session helper when a live session was started). State plainly if an executable or home folder was unavailable for the optional steps.
