/**
 * Engine bridge: everything that knows how to reach the Python PLC engine.
 *
 * The Python side is a plain CLI (`engine/bridge.py`) that speaks one JSON
 * object in on stdin and one JSON object out on stdout. Keeping the protocol
 * this narrow means the tool layer never imports Python-specific assumptions,
 * and the engine can be swapped or run headless for testing.
 *
 * @module dsh-plc-lab/engine
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { dirname, isAbsolute, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

/** Absolute path of this package's root. */
export const PACKAGE_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')

/** Candidate interpreters, most specific first. */
function pythonCandidates(engineDir) {
  const local = [
    join(engineDir, '.venv', 'Scripts', 'python.exe'),
    join(engineDir, '.venv', 'bin', 'python3'),
    // The development checkout keeps one venv one level up; accept it so a
    // linked directory install works without duplicating llvmlite.
    join(engineDir, '..', '..', '.venv', 'Scripts', 'python.exe'),
    join(engineDir, '..', '..', '.venv', 'bin', 'python3'),
  ]
  return [...local, 'python', 'python3']
}

/** Resolve the interpreter to use, or `undefined` when none exists on disk. */
export function resolvePython(configured, engineDir) {
  if (typeof configured === 'string' && configured.trim().length > 0) {
    const value = configured.trim()
    return isAbsolute(value) ? value : resolve(engineDir, value)
  }
  for (const candidate of pythonCandidates(engineDir)) {
    if (isAbsolute(candidate)) {
      if (existsSync(candidate)) return candidate
      continue
    }
    // A bare name is resolved by spawn through PATH.
    return candidate
  }
  return undefined
}

/**
 * Run one engine command.
 *
 * @param {object} options
 * @param {string} options.engineDir absolute engine directory
 * @param {string} options.python interpreter or PATH name
 * @param {string} options.command engine command name
 * @param {object} options.payload command payload
 * @param {number} options.timeoutMs
 * @param {AbortSignal} [options.signal]
 * @param {string} [options.workspaceRoot] optional workspace root for PLC_LAB_SAVE_ROOT
 * @returns {Promise<{ok: boolean, result?: unknown, error?: string}>}
 */
export function runEngine({ engineDir, python, command, payload, timeoutMs, signal, workspaceRoot }) {
  const script = join(engineDir, 'bridge.py')
  if (!existsSync(script)) {
    return Promise.resolve({ ok: false, error: `engine bridge not found: ${script}` })
  }

  return new Promise((settle) => {
    let child
    try {
      const env = workspaceRoot
        ? { ...process.env, PLC_LAB_SAVE_ROOT: workspaceRoot }
        : process.env
      child = spawn(python, [script, command], {
        cwd: engineDir,
        env,
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (error) {
      settle({ ok: false, error: `failed to start ${python}: ${String(error)}` })
      return
    }

    let stdout = ''
    let stderr = ''
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      if (signal !== undefined) signal.removeEventListener('abort', onAbort)
      settle(value)
    }

    const onAbort = () => {
      child.kill()
      finish({ ok: false, error: 'tool call aborted' })
    }
    const timer = setTimeout(() => {
      child.kill()
      finish({ ok: false, error: `engine timed out after ${timeoutMs}ms` })
    }, timeoutMs)
    if (signal !== undefined) {
      if (signal.aborted) {
        child.kill()
        finish({ ok: false, error: 'tool call aborted' })
        return
      }
      signal.addEventListener('abort', onAbort, { once: true })
    }

    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk })

    child.on('error', (error) => {
      finish({ ok: false, error: `spawn error: ${error.message}${stderr === '' ? '' : `\n${stderr}`}` })
    })
    child.on('close', (code) => {
      // The bridge always prints exactly one JSON object; a non-zero exit with
      // valid JSON still carries the real reason, so parse first.
      const line = stdout.trim().split('\n').filter(Boolean).pop()
      if (line !== undefined) {
        try {
          const parsed = JSON.parse(line)
          if (parsed !== null && typeof parsed === 'object' && 'ok' in parsed) {
            finish({ ok: parsed.ok === true, result: parsed.result, error: parsed.error })
            return
          }
        } catch {
          // fall through to the exit-code report
        }
      }
      finish({
        ok: false,
        error: `engine exited with code ${String(code)}${stderr === '' ? '' : `\n${stderr.slice(-1500)}`}`,
      })
    })

    try {
      child.stdin.end(JSON.stringify(payload ?? {}), 'utf8')
    } catch (error) {
      finish({ ok: false, error: `failed to write payload: ${String(error)}` })
    }
  })
}