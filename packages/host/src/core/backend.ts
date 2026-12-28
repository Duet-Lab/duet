/*
 * The backend's Python environment, as Host's clients need it.
 *
 * Host no longer runs the backend: `duet backend` owns its lifecycle (core/duet-cli.ts).
 * The Claude wrapper and the MCP bridge of AI clients still run with DuetData/.venv.
 */
import { join } from 'path'

/** The interpreter of a venv: Scripts/python.exe on Windows, bin/python3 elsewhere. */
export const venvPythonPath = (
  venvDir: string,
  platform: NodeJS.Platform = process.platform
): string => {
  return platform === 'win32'
    ? join(venvDir, 'Scripts', 'python.exe')
    : join(venvDir, 'bin', 'python3')
}
