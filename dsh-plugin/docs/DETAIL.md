# PLC lab — detail

Five tools, one loop: **write → check → simulate → read the trace → fix**.

## The problem this solves

An agent asked to "write a three-stage conveyor interlock" can produce plausible
Structured Text that is subtly wrong — a timer that never resets, an output that
latches one scan late, an `ELSIF` that should have been `ELSE`. Without a way to
run the code, the agent cannot tell its own output from a working program, and
neither can the person reviewing it.

`plc_simulate` closes that gap. It returns a variable trace in which every value
is attributable to a specific scan cycle, so a wrong program produces a specific,
arguable failure rather than a confident paragraph.

## What the agent actually sees

```
plc_simulate → passed: false
  simulation failed: 1 violation(s) in 5 cycles of Main
  - cycle 3: Alarm expected 1 got 0
```

That single line is enough for the agent to reason about *when* the logic diverges
rather than guessing at *what* is wrong. The accompanying trace shows the
transitions, not all 500 cycles, because a compressed trace is what a model can
actually use.

## Why the runtime is built this way

Structured Text has an obvious shortcut — translate it to C and compile it — and
that shortcut needs `gcc`, `clang`, or a linker, none of which exist on a clean
Windows machine. So the pipeline stops at LLVM IR and JIT-executes it via
`llvmlite`:

```
plc.exe --check              validates, no toolchain
plc.exe --ir --single-module emits IR, no linker
llvmlite                     turns IR into callable machine code
Python loop                  owns the scan cycle
```

The consequence worth knowing: the Python loop is the PLC's clock. Reading inputs,
calling the program, and reading outputs are three explicit steps you can step
through, log, and assert on — which is precisely what makes the trace trustworthy.

## Timers are not shipped, and that is fine

The bare `plc.exe` build has no standard library, so `TON` and `CTU` arrive as
`E052: Unknown type`. Rather than fighting a 13 MB library download, `plc_docs`
carries working implementations written in plain Structured Text. An agent that
learns this once never hits the wall again — and the resulting timer is visible,
reviewable source rather than a black box.

## What it will not do

No tool here can reach hardware. There is no write to a controller, no device
forcing, no shell, and no file deletion. The agent produces and verifies source;
putting it on a PLC stays a human decision. That line is the reason the output is
safe to review and safe to reject.

## Limits worth stating up front

- Time is modelled per scan, not measured against a wall clock.
- One `PROGRAM` executes per scan.
- Arrays, structs, pointers, `STRING`, and FB inheritance are out of scope and
  reported as check errors rather than silently mis-handled.