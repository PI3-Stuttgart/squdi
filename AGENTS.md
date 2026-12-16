# Repository Guidelines

## Project Structure

Squdi extends Qudi with measurement modules under `src/qudi/`. Device contracts live in `interface/`, device drivers and simulators in `hardware/`, and measurement workflows in `logic/`. Qt widgets and Designer `.ui` files live in `gui/`, shared helpers in `util/`, and example and lab configurations in `configs/`. Find installation and migration notes in `docs/`, lab notebooks in `src/qudi/jupyternotebooks/`, and the legacy test runner in `tests/test.sh`.

## Build and Development Commands

Use Python 3.9 to match the release workflows. The package declares Python 3.8 through 3.10 support and depends on PySide2.

- `python -m pip install -e .` installs the modules and their dependencies in an activated virtual environment. In the provisioned cloud workspace, activate the existing environment with `source /workspace/squdi-env/bin/activate`.
- `python setup.py sdist bdist_wheel` builds the source archive and wheel in `dist/`, as in the release workflows. Install `wheel` first.
- `qudi -c /absolute/path/to/config.cfg` starts Qudi with an explicit configuration. Add `-g` for headless operation and set `QT_QPA_PLATFORM=offscreen` when running without a display.

## Coding Style and Naming

Use four-space indentation, `snake_case` for Python files and methods, and `PascalCase` for classes. Follow existing Qudi module patterns, including `on_activate` and `on_deactivate` for lifecycle hooks. Keep configuration `module.Class` entries aligned with their Python names, such as `dummy.camera_dummy.CameraDummy`.

## Testing

Exercise the changed workflow with matching modules in `src/qudi/hardware/dummy/` where available. In the provisioned cloud workspace, use `/workspace/squdi-env/camera.cfg` for a camera smoke test. Activate `camera_dummy`, capture one frame, and verify that it has 720 rows and 1280 columns with nonzero pixel variance. The legacy shell runner references `start.py` and `notebooks/` paths missing from this checkout. Report the checks you ran and identify any behavior that still requires lab hardware.

## Commits and Pull Requests

Use short, specific commit subjects, following examples in the history such as `change visa imports`. In pull requests, describe the affected modules and configuration changes, list validation results, link relevant issues, and include screenshots when the UI changes.

## Functional Documentation

Document new or changed workflows in `docs/` with the code change. Briefly describe how users start the workflow, how its main components interact, and any relevant compatibility or validation limits. See [Qinu measurement scheduling](docs/qinu_measurement_queue.md).
