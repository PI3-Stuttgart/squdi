# Local Qinu Development

## Open the project in Codex

```bash
git clone --branch qinu-nuclearops-cleanup https://github.com/PI3-Stuttgart/squdi.git
cd squdi
```

Open the `squdi` checkout in Codex and paste the prompt below into a new chat.

> Read AGENTS.md and docs/qinu_work_status.md. Confirm the current branch and working tree, then continue with my Qinu task.

## Recreate the environment on another PC

Use the working Qinu lab environment as the reference. If it is managed by Conda, export its versions from the lab PC.

```bash
conda env export --name "working-lab-environment" --no-builds --file environment.qinu.yml
```

Replace the example environment name with your actual name. Before sharing the export, remove the machine-specific `prefix:` entry and resolve editable installs or packages that point to local paths. On the destination PC, create a separate environment and install this checkout in editable mode.

```bash
conda env create --name qinu-dev --file environment.qinu.yml
conda activate qinu-dev
python -m pip install -e .
```

A lab export is currently unavailable in the repository. For a fresh install, Python 3.10 is the starting point implied by the Qinu code and `setup.py`. The OPX path uses `match`, and the package requires Python below 3.11. The base install does not cover every Qinu dependency. Use the lab versions of `pandas`, `tables`, `qutip`, `qm-qua`, and `qualang-tools` where applicable. Install the Time Tagger vendor package and drivers separately on acquisition PCs. Check any other device drivers, the Qudi configuration, and the data path for the destination machine. Keep measured data, credentials, and the installed environment outside the Git checkout.

## Check the checkout offline

Run these checks from the repository root in the active environment.

```bash
python -m unittest discover -s src/qudi/tests -p "test_qinu_queue_dispatch.py"
python -m unittest discover -s src/qudi/tests -p "test_recording_storage.py"
python -m unittest discover -s src/qudi/tests -p "test_deferred_recordings.py"
```

These checks use synthetic acquisitions. Start Qudi with the appropriate machine configuration only when ready to validate the lab workflow. Use `git pull --ff-only` on each PC to retrieve committed changes.

## Review a Qinu change in Codex

The repository defines a [Qinu reviewer](../.codex/agents/qinu-reviewer.toml) using GPT-6.2 Sol with high reasoning effort. Once the patch is ready, give the reviewer a fixed commit or diff.

> Delegate an independent review of this Qinu diff to `qinu-reviewer`. Wait for its findings and verify them before proposing changes.

The reviewer checks scheduler behavior, recording formats, and compatibility with existing run folders. It works read-only and can use offline tests or synthetic acquisitions. Its report lists findings with file and line references and identifies checks that require the lab setup.
