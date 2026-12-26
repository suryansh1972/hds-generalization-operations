# Architecture

## Principles

- **One stage, one directory.** A stage reads the run directories of the stages it declares in `requires` without changing them. It writes only into its own directory. Outputs are Parquet tables, plus a `validation_report.json` and a `_stage.json` marker.
- **Configs are versioned.** Every clinical or methodological choice lives in a JSON file in `src/semgen2/resources/`, such as `evidence_config_v3.json` or `motif_config_v2.json`. A stage records the SHA-256 of each config it read.
- **Data stays outside the repository.** Data paths come from `.env` (`semgen2.settings.data_path`), and run outputs go under `runs/` (git-ignored).
- **Stage modules do not import the pipeline layer.** `semgen2.pipeline.builtin` is a thin adapter that calls each stage's `run_stage*` function. You can therefore still call stage code directly from Python or from its own CLI command.

## Pipeline layer (`semgen2.pipeline`)

| Module | Role |
|---|---|
| `stage.py` | `Stage` (name, title, run function, `requires`, `optional`, `defaults`, version) and `StageContext` (`out`, `inputs`, `params`, `resource()`) |
| `registry.py` | `register()`; `load()` adds the built-in stages, entry points in group `semgen2.stages`, and the modules listed in a config's `plugins` |
| `builtin.py` | The ten SemGen stages, each wrapping an existing entry point |
| `runner.py` | `plan()` checks stage order and dependencies; `run()` executes the stages, then writes `_stage.json` markers and `pipeline_manifest.json` |

A run function receives a `StageContext` and returns a report dict. The runner treats a stage as passed when the report says so, through `all_checks_pass`, `software_pass`, or an empty `run.failures`.

`ctx.resource("motif_config")` resolves a parameter that names a file. A bare file name is looked up in `resources/`; anything else is treated as a path.

## Pipeline config

```json
{
  "plugins": ["my_pkg.stages"],
  "stages": [
    {"stage": "observations", "dir": "stage1", "params": {"patients": ["P-1", "P-2"]}},
    {"stage": "vertical", "link": "runs/stage2"},
    "temporal"
  ]
}
```

- **`dir`** is the stage's sub-directory under `--root`. It defaults to the stage name.
- **`link`** reuses an existing directory and never runs the stage. The CLI equivalent is `--link`.
- **`params`** is merged over the stage's `defaults`. `--set stage.param=value` overrides both.
- **Order.** A stage must come after every stage it requires. `plan()` rejects any other order.

## Writing a plug-in stage

1. Write `fn(ctx) -> dict`. Read upstream outputs from `ctx.input("<stage>")` and write files into `ctx.out`.
2. Register it with `register(Stage(...))`, or expose it through the `semgen2.stages` entry point.
3. Add it to a pipeline config.

To replace a built-in stage, register a `Stage` with the same name; `replace=True` is implied for entry points and config plug-ins. To run an experiment beside the default, give the stage a new name and a new config.
