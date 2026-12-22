/**
 * PLC tool set for DeepSeek Harness.
 *
 * Four model-facing tools over a real IEC 61131-3 engine: check, simulate,
 * explain, and a workspace-scoped save/read pair. The tools are semantic rather
 * than shell-shaped on purpose — an agent gets no arbitrary command execution,
 * no ability to touch a physical PLC, and no way to address a device. Those
 * exclusions are the design statement, not an omission.
 *
 * @module dsh-plc-lab
 */
import { existsSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { defineTool } from '@deepseek-ai/dsh-tools'
import { PACKAGE_ROOT, resolvePython, runEngine } from './engine.js'

export const name = 'plc-lab'
export const inject = ['tools', 'systemPrompt']

/**
 * Tunables. Declared as plain defaults rather than a schemastery schema so the
 * bundle stays dependency-free: a directory install resolves imports from the
 * checkout, not from the profile, so a third-party schema package is not
 * guaranteed to be reachable.
 */
export const DEFAULT_CONFIG = {
  pythonPath: '',
  engineDir: '',
  timeoutMs: 120000,
}

const PROMPT_SECTION = `PLC work uses this profile's IEC 61131-3 tools rather than bash: \`plc_check\` before \`plc_simulate\`, and \`plc_explain\` when a diagnostic code is unclear. A program is only finished once \`plc_simulate\` reports no violations. Timer and counter function blocks are not shipped by the engine; write them in Structured Text and call \`plc_docs\` for a working template.`

/** Strip a BOM and normalise newlines so the compiler sees clean source. */
function cleanSource(source) {
  return String(source ?? '').replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n')
}

/**
 * Canonical output declaration shared by every tool here: an opaque JSON object
 * plus a renderer that hands the model a compact, human-readable summary.
 *
 * The value keeps the full structure for programmatic callers; the rendered
 * text is what lands in the transcript, so it stays short by design.
 */
function jsonOutput(render) {
  return { schema: { type: 'json' }, render: (_args, value) => [{ type: 'text', text: render(value) }] }
}

/** Render a check result. */
function renderCheck(value) {
  if (value === null || typeof value !== 'object') return String(value)
  if (value.passed === true) return 'check passed: syntax and types are valid.'
  const errors = Array.isArray(value.errors) ? value.errors : []
  const lines = errors.slice(0, 12).map(
    (e) => `- line ${e.line ?? '?'}:${e.column ?? '?'} [${e.code}] ${e.message}`,
  )
  const more = errors.length > 12 ? `\n- ... and ${errors.length - 12} more` : ''
  return `check failed with ${errors.length} error(s):\n${lines.join('\n')}${more}`
}

/** Render a simulation result: outcome, violations, then the transition trace. */
function renderSimulate(value) {
  if (value === null || typeof value !== 'object') return String(value)
  if (value.stage === 'check') return renderCheck(value)

  const out = []
  out.push(value.passed === true ? 'simulation passed.' : 'simulation failed.')
  if (value.pou) out.push(`program: ${value.pou}`)

  const violations = Array.isArray(value.violations) ? value.violations : []
  for (const v of violations.slice(0, 12)) {
    out.push(
      'variable' in v
        ? `- cycle ${v.cycle}: ${v.variable} expected ${JSON.stringify(v.expected)} got ${JSON.stringify(v.actual)}`
        : `- cycle ${v.cycle}: ${v.error}`,
    )
  }

  const trace = Array.isArray(value.trace) ? value.trace : []
  if (trace.length > 0) {
    out.push(`trace (${trace.length} transition point(s)):`)
    for (const point of trace.slice(0, 20)) out.push(`  c${point.cycle}: ${flattenState(point.state)}`)
  }
  return out.join('\n')
}

/** Flatten one cycle's state into `a=1 b=0 T1{ET=10}` form. */
function flattenState(state) {
  if (state === null || typeof state !== 'object') return String(state)
  const parts = []
  for (const [key, value] of Object.entries(state)) {
    if (value !== null && typeof value === 'object') {
      const inner = Object.entries(value)
        .filter(([k]) => k === 'Q' || k === 'ET' || k === 'CV' || k === 'IN')
        .map(([k, v]) => `${k}=${v}`)
        .join(',')
      if (inner.length > 0) parts.push(`${key}{${inner}}`)
    } else {
      parts.push(`${key}=${value}`)
    }
  }
  return parts.join(' ')
}

/** Reject a relative path that would escape the workspace. */
function assertInside(root, relative) {
  const target = resolve(root, relative)
  const normalisedRoot = resolve(root)
  if (target !== normalisedRoot && !target.startsWith(`${normalisedRoot}${process.platform === 'win32' ? '\\' : '/'}`)) {
    throw new Error(`path escapes the workspace: ${relative}`)
  }
  return target
}

export function apply(ctx, config = {}) {
  const settings = { ...DEFAULT_CONFIG, ...(config ?? {}) }
  const timeoutMs = typeof settings.timeoutMs === 'number' && settings.timeoutMs > 0
    ? settings.timeoutMs
    : DEFAULT_CONFIG.timeoutMs
  const engineDir = typeof settings.engineDir === 'string' && settings.engineDir.trim().length > 0
    ? resolve(settings.engineDir.trim())
    : join(PACKAGE_ROOT, 'engine')
  const python = resolvePython(
    typeof settings.pythonPath === 'string' ? settings.pythonPath : '',
    engineDir,
  )

  if (!existsSync(join(engineDir, 'bridge.py'))) {
    ctx.logger.warn(`plc-lab: engine not found at ${engineDir}; tools are inactive`)
    return
  }
  if (python === undefined) {
    ctx.logger.warn('plc-lab: no python interpreter found; tools are inactive')
    return
  }

  /** Run an engine command, mapping a bridge failure onto a thrown tool error. */
  const call = async (command, payload, signal, workspaceRoot) => {
    const outcome = await runEngine({ engineDir, python, command, payload, timeoutMs, signal, workspaceRoot })
    if (!outcome.ok) throw new Error(outcome.error ?? 'engine failure')
    return outcome.result
  }

  ctx.systemPrompt.section({
    name: 'tool:plc-lab',
    order: ctx.systemPrompt.getSectionOrder('TOOL_BASH'),
    text: PROMPT_SECTION,
  })

  const unregister = [
    ctx.tools.register(defineTool({
      name: 'plc_check',
      description:
        'Compile-check IEC 61131-3 Structured Text and return diagnostics with line, column, and code. '
        + 'Needs no linker or C toolchain. Always run this after editing source and before simulating.',
      parameters: {
        source: { type: 'string', required: true, description: 'Complete Structured Text source.' },
      },
      output: jsonOutput(renderCheck),
      async execute(args, exec) {
        return await call('check', { source: cleanSource(args.source) }, exec.signal)
      },
    })),

    ctx.tools.register(defineTool({
      name: 'plc_simulate',
      description:
        'Run Structured Text on the IEC runtime for a number of scan cycles and return a variable trace. '
        + 'Each cycle reads inputs, executes the program, and writes outputs, so timer and counter state advances per cycle. '
        + 'Pass `expect` to assert values at specific cycles; every reported violation names the cycle and variable.',
      parameters: {
        source: { type: 'string', required: true, description: 'Complete Structured Text source.' },
        cycles: { type: 'number', description: 'Scan cycles to run. Defaults to 20.' },
        inputs: {
          type: 'object',
          additionalProperties: true,
          description: 'Inputs to write before a cycle, keyed by cycle number, e.g. {"2": {"Start": 1}}. Nested members use dotted keys such as {"2": {"T1.IN": 1}}.',
        },
        expect: {
          type: 'object',
          additionalProperties: true,
          description: 'Assertions checked after a cycle, keyed by cycle number, e.g. {"5": {"Motor": 1}}.',
        },
      },
      output: jsonOutput(renderSimulate),
      async execute(args, exec) {
        const payload = {
          source: cleanSource(args.source),
          cycles: typeof args.cycles === 'number' ? args.cycles : 20,
          inputs: args.inputs ?? {},
          expect: args.expect ?? {},
        }
        return await call('simulate', payload, exec.signal)
      },
    })),

    ctx.tools.register(defineTool({
      name: 'plc_explain',
      description: 'Explain one compiler diagnostic code, for example E007 or E052.',
      parameters: {
        code: { type: 'string', required: true, description: 'Diagnostic code such as E007.' },
      },
      output: jsonOutput((value) => String(value?.explanation ?? value)),
      async execute(args, exec) {
        return await call('explain', { code: String(args.code ?? '') }, exec.signal)
      },
    })),

    ctx.tools.register(defineTool({
      name: 'plc_docs',
      description:
        'Look up Structured Text syntax, a timer or counter template, or the supported grammar subset. '
        + 'Use this before writing a function block the engine does not ship.',
      parameters: {
        topic: { type: 'string', required: true, description: 'One of: syntax, timer, counter, grammar.' },
      },
      output: jsonOutput((value) => String(value?.text ?? value)),
      async execute(args, exec) {
        return await call('docs', { topic: String(args.topic ?? '') }, exec.signal)
      },
    })),

    ctx.tools.register(defineTool({
      name: 'plc_save',
      description:
        'Save Structured Text to a file inside the session workspace and return its absolute path. '
        + 'Paths that escape the workspace are rejected.',
      parameters: {
        name: { type: 'string', required: true, description: 'File name or workspace-relative path, e.g. motor.st.' },
        source: { type: 'string', required: true, description: 'Complete Structured Text source.' },
      },
      output: jsonOutput((value) => `saved ${value?.path ?? 'file'} (${value?.lines ?? '?'} lines)`),
      async execute(args, exec) {
        const root = exec.agent === undefined
          ? process.cwd()
          : await ctx.workingDirectory.ensure(exec.agent, exec.signal)
        const relative = String(args.name ?? '').trim()
        if (relative.length === 0) throw new Error('name is required')
        const relSt = relative.endsWith('.st') ? relative : `${relative}.st`
        assertInside(root, relSt)
        return await call('save', { path: relSt, source: cleanSource(args.source) }, exec.signal, root)
      },
    })),
  ]

  ctx.effect(() => () => {
    for (const dispose of unregister) dispose()
  })
}