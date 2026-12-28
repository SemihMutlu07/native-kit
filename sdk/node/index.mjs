import { execFile, spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const require = createRequire(import.meta.url);

/** What a call throws. result is the whole answer of the tool, or undefined when this client gave up on the call. */
export class DormerError extends Error {
  constructor(tool, message, code = 'client', result = undefined, options = undefined) {
    super(message, options);
    this.name = 'DormerError';
    this.tool = tool;
    this.code = code;
    this.result = result;
  }
}

function unwrap(tool, result) {
  if (typeof result.error === 'string') throw new DormerError(tool, result.error, result.code ?? 'operation_failed', result);
  return result;
}

/** Do the client's own part of a call. Whatever goes wrong there is a client error. */
function attempt(tool, work) {
  try {
    return work();
  } catch (cause) {
    throw new DormerError(tool, cause.message, 'client', undefined, { cause });
  }
}

/** Direct calls are synchronous and require the macOS main thread. */
export function call(name, args = {}) {
  return unwrap(name, attempt(name, () => JSON.parse(require('./dormer.node')(name, JSON.stringify(args)))));
}

/** One child, with independent request IDs and ordered operations per tab. */
export class Session {
  #child;
  #executable;
  // Why no more calls are taken, once that is so.
  #ended;
  #pending = new Map();
  #sequence = 0;
  #exit;

  constructor(executable = fileURLToPath(new URL('../bin/dormer', import.meta.url))) {
    this.#executable = executable;
    const child = this.#child = spawn(executable, ['session'], { stdio: ['pipe', 'pipe', 'inherit'] });
    // A child that never started has a close event and no exit event.
    this.#exit = new Promise(resolve => child.once('exit', resolve).once('close', resolve));
    child.on('error', error => this.#end(error.message, error));
    child.stdin.on('error', error => this.#end(error.message, error));
    child.once('close', (code, signal) => this.#end(`Session exited (${signal ?? code})`));
    // readline also ends a line at U+2028, which the title of a page can hold.
    let rest = '';
    child.stdout.setEncoding('utf8').on('data', text => {
      const lines = text.split('\n');
      while (lines.length > 1) {
        this.#answer(rest + lines.shift());
        rest = '';
      }
      rest += lines[0];
    });
  }

  #answer(line) {
    try {
      const { v, id, result } = JSON.parse(line);
      const request = this.#pending.get(id);
      if (v !== 2 || !request || !result) throw Error('Unexpected reply');
      this.#pending.delete(id);
      request.resolve(result);
    } catch (error) {
      this.#end('Lost or invalid session response', error);
    }
  }

  /** Give up on every open call and end the child: end of input, SIGTERM after 5 seconds, SIGKILL after 10. */
  #end(reason, cause) {
    if (this.#ended) return;
    this.#ended = reason;
    for (const { name, reject } of this.#pending.values()) {
      reject(new DormerError(name, reason, 'client', undefined, { cause }));
    }
    this.#pending.clear();
    const child = this.#child;
    child.stdin.end();
    const timers = [setTimeout(() => child.kill(), 5000), setTimeout(() => child.kill('SIGKILL'), 10000)];
    this.#exit.then(() => {
      timers.forEach(timer => clearTimeout(timer));
      child.stdout.destroy();
    });
  }

  /** The catalog of this client's executable. */
  async tools() {
    try {
      const { stdout } = await promisify(execFile)(this.#executable, ['list'], { timeout: 10000, killSignal: 'SIGKILL' });
      return JSON.parse(stdout);
    } catch (cause) {
      throw new DormerError('list', cause.message, 'client', undefined, { cause });
    }
  }

  /**
   * Aborting signal asks the host to call this off. The promise then rejects with the host's own `cancelled` answer,
   * whose outcome says how far an action got. Work that cannot be stopped still gives its result, and Linux ignores
   * a cancel. A signal that is already aborted sends nothing.
   */
  async call(name, args = {}, { signal } = {}) {
    const id = ++this.#sequence;
    const line = attempt(name, () => JSON.stringify({ v: 2, id, name, arguments: args }));
    if (signal?.aborted) throw new DormerError(name, 'Cancelled', 'cancelled');
    if (this.#ended) throw new DormerError(name, this.#ended);
    if (this.#pending.size >= 32) throw new DormerError(name, 'Session has 32 calls in flight');
    if (Buffer.byteLength(line) > 1048576) throw new DormerError(name, 'Request exceeds 1 MiB');
    const cancel = () => {
      if (this.#pending.has(id)) this.#child.stdin.write(`{"v":2,"cancel":${id}}\n`);
    };
    signal?.addEventListener('abort', cancel, { once: true });
    try {
      return unwrap(name, await new Promise((resolve, reject) => {
        this.#pending.set(id, { name, resolve, reject });
        this.#child.stdin.write(line + '\n');
      }));
    } finally {
      signal?.removeEventListener('abort', cancel);
    }
  }

  /** Reject every open call and wait for the child to end, 10 seconds at most. Closing again does nothing more. */
  async close() {
    this.#end('Session is closed');
    await this.#exit;
  }
}
