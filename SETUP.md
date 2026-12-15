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

The script creates `.venv`, installs this package and its test dependency, and prints an unbound MCP client configuration JSON for the launch wizard. Preserve that JSON exactly when reporting completion. If `NEOCSCP_APP_ROOT` is set when running the script, the configured app search root is included.

## 3. Run the test suite

```sh
.venv/bin/python -m pytest
```

Report the pass/fail result. If tests fail, include the failing test names and concise error details.

## 4. Use the launch wizard (recommended)

Connect the MCP client using the unbound configuration printed by setup. Call the `launch_machine` prompt or tool with the requested machine name. The wizard searches `NEOCSCP_APP_ROOT` and the server's `--app-root`; if neither finds a matching app, answer its app-root question through `wizard_answer`. Choose explicitly if multiple real app variants are returned. Answer the home-folder question through the wizard and confirm before it creates a missing directory. Wait for `status: ready`, which means the live `device.catalog` reply was verified, then inspect `neocscp://machine-catalog` before operating the app.

## 5. Manual session fallback

To connect to an already-running app, use `attach_session` with its mailbox directory. To start a fresh manual session when an executable and existing home folder are already identified, use:

```sh
.venv/bin/python scripts/start_session.py \
  --app-binary /path/to/neocscp-machine \
  --home-folder /path/to/existing-machine-home
```

Wait for the helper to confirm that the application created its mailbox spools. The helper launches the application, creates a fresh mailbox directory and `[home]` ini, and prints a bound-mode MCP configuration. Do not invent an executable or home-folder path.

Add `--windowed` when the user needs the visible application shell; add `--headless` only when headless execution is intended. Do not pass both options.

## 6. Optional X1 fixture smoke test

The supplied `scripts/e2e_x1turbo.py` is an X1-specific test fixture. Run it only when an X1 executable and its ROM/font home are available:

```sh
.venv/bin/python scripts/e2e_x1turbo.py \
  --app-binary /path/to/x1turbo \
  --home-folder "$HOME/Documents/NeoCSCP/x1turboROM"
```

The fixture uses explicit `--headless` mode and creates its own temporary test session. Do not treat X1 names or keys as defaults for other machines.

## Completion report

Report the Python version, setup-script result, test-suite result, optional live-session or smoke-test result, and the exact MCP client configuration JSON emitted by setup (or by the session helper when a live session was started). State plainly if an executable or home folder was unavailable for the optional steps.
