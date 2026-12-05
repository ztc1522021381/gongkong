# PLC lab

Five tools that give an agent a real IEC 61131-3 workflow: check the source, run
it for N scan cycles, read the variable trace, and fix what the trace shows.

## What it does

| Tool | Purpose |
|---|---|
| `plc_check` | Compile-check Structured Text; returns diagnostic code, line, and column |
| `plc_simulate` | Run N scan cycles on the IEC runtime; returns a compressed trace, assertion violations, rule four-states and a three-state verdict |
| `plc_explain` | Explain one diagnostic code |
| `plc_docs` | Syntax reference, plus working TON / CTU templates |
| `plc_save` | Write source into the session workspace; refuses paths that escape it |

The loop the agent is expected to follow is write → check → simulate → read the
trace → fix.

**`plc_simulate` returns a three-state verdict, not a boolean:**

| verdict | meaning |
|---|---|
| `pass` | no violations, and every interlock / safety rule was executed and passed |
| `fail` | a violation was caught (assertion or rule expectation) |
| `undetermined` | no violation, but some rule was unparseable or never triggered |

`undetermined` is **not** a pass. The plugin channel does not run scenario cases or
mutation self-checks, so it reports `undetermined` unless `PLC_LAB_PROJECT` binds a
project spec **and** the rules are fully stimulated. A program is finished only when
`verdict == "pass"`; the legacy `passed` field is true only in that case.

Without a bound spec there are no rule states at all, so the verdict is always
`undetermined` — previously this path reported `"passed": not violations`, which
made the same program "pass" in the plugin and "undetermined" in the console.

## How the runtime works

```
Structured Text
      │  plc.exe --check              (no toolchain needed)
      │  plc.exe --ir --single-module (no linker needed)
      ▼
LLVM IR  ──── llvmlite JIT ────►  native code
      │
      ▼
  Python scan loop:  write inputs → call PROGRAM(instance) → read variables
```

Three deliberate choices:

- **No C toolchain, no linker.** RuSTy can emit a shared library, but that needs
  `cc`/`clang`/`ld`. Emitting IR and JIT-ing it in-process needs neither, so the
  plugin runs on a bare Windows machine with Python and `llvmlite`.
- **One simulation per subprocess.** MCJIT allocates executable pages per engine;
  a second engine in the same process can reuse pages the first still owns,
  which surfaces as nested function blocks reading garbage values. Isolating each
  run costs a few hundred milliseconds and removes the whole failure mode.
- **Layout comes from LLVM, names come from the source.** RuSTy's IR carries no
  member names, so offsets are queried from `TargetData` (always matching codegen)
  while names are bound from declaration order in the ST source. A leading vtable
  pointer in every function block is skipped during binding.

## Requirements

- Python 3.12 or newer with `llvmlite`
- `plc.exe` (RuSTy v1.0.8, the Windows build) in the engine directory

`engine/` ships the bridge and layout code. Put `plc.exe` beside them, or point
`engineDir` at a directory that has it.

## Configuration

```yaml
- id: dsh-plc-lab
  name: dsh-plc-lab
  config:
    pythonPath: ''     # interpreter; empty = engine/.venv, then PATH python
    engineDir: ''      # empty = the package's own engine/
    timeoutMs: 120000
```

Disabling this row in Plugin Manager removes all five tools from every agent
without uninstalling the package.

## Deliberate exclusions

The tool surface has no path to a physical controller, no arbitrary command
execution, and no device addressing. There is no `write_plc`, no `force_device`,
no shell, and no file delete. An agent working here can only produce and verify
source, which is what makes the result reviewable before anyone touches hardware.

The engine also ships no standard function-block library: `TON`, `TOF`, and `CTU`
must be written in Structured Text. That is a constraint of the bare `plc.exe`
build, and `plc_docs` carries working templates so it costs the agent one lookup
rather than a dead end.

## Limitations

- Real-time behaviour is modelled, not measured. Elapsed time in a timer advances
  by the increment written in the block, once per scan; there is no wall clock.
- Only the first `PROGRAM` in a unit is executed per scan.
- Arrays, structs, pointers, `STRING`, and function-block inheritance are outside
  the supported subset and are rejected at check time.