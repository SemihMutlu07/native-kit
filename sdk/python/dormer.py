"""Synchronous, standard-library client for one isolated dormer session (Python 3.9+)."""
from __future__ import annotations

import base64
from concurrent.futures import Future
import json
from pathlib import Path
import subprocess
from threading import Lock, RLock, Thread
import time
from typing import Any, Optional, Union
import uuid


class DormerError(RuntimeError):
    def __init__(self, tool: str, message: str, code: str = "client",
                 result: Optional[dict[str, Any]] = None):
        self.code = code
        # The whole answer of the tool, or None when this client refused the call.
        self.result = result
        super().__init__(f'{tool}: {message}')
        self.tool = tool
        self.message = message


class Call(Future):
    """A call under way, made by Session.start. result() waits for the answer or raises DormerError."""

    def __init__(self, session: Session, tool: str, ident: int):
        super().__init__()
        self.tool = tool
        self._session = session
        self._id = ident
        self._asked = False

    def cancel(self) -> bool:
        """Ask the host to call this off, from any thread. False once it has answered.

        result() then raises the host's own `cancelled` answer, whose `outcome` says how far an action got.
        Work that cannot be stopped still gives its result. Linux ignores a cancel, so there the call completes.
        """
        if self.done():
            return False
        if not self._asked:
            self._asked = True
            self._session._send(b'{"v":2,"cancel":%d}' % self._id)
        return True


class Session:
    """Own one child process. Threads can share it: up to 32 calls run at once, one at a time on each tab."""

    def __init__(self, executable: Optional[Union[str, Path]] = None):
        self._binary = executable or Path(__file__).resolve().parents[1] / 'bin/dormer'
        self._lock = RLock()
        self._open: dict[int, Call] = {}
        self._sequence = 0
        # Why no more calls are taken, once that is so.
        self._ended: Optional[str] = None
        # Held for a whole line, so also by a write that a stuck host does not read.
        self._writing = Lock()
        self._closing = RLock()
        self._process = subprocess.Popen([self._binary, 'session'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        Thread(target=self._read, daemon=True).start()

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        """Fail every open call at once and end the child.

        The host gets 5 seconds after the end of its input to clean up, 5 more after SIGTERM, and is then killed.
        Any thread can close, also while others wait for an answer. Closing again does nothing more.
        """
        self._fail('Session is closed')
        with self._closing:
            proc = self._process
            end = time.monotonic() + 5
            if self._writing.acquire(timeout=5):
                self._writing.release()
                self._end_input()
            for stop in (proc.terminate, proc.kill):
                try:
                    proc.wait(timeout=max(0, end - time.monotonic()))
                    break
                except subprocess.TimeoutExpired:
                    stop()
                    end = time.monotonic() + 5
            proc.wait()
            self._end_input()

    def _end_input(self) -> None:
        try:
            self._process.stdin.close()
        except OSError:
            pass

    def _fail(self, reason: str) -> None:
        with self._lock:
            if self._ended:
                return
            self._ended = reason
            lost, self._open = self._open, {}
        for call in lost.values():
            call.set_exception(DormerError(call.tool, reason))

    def _read(self) -> None:
        """Hand each answer to its call. Runs on a thread of its own until the host closes its output."""
        reason = 'Session exited'
        with self._process.stdout as lines:
            try:
                for line in lines:
                    reply = json.loads(line)
                    result = reply['result']
                    # Every tool answers an object, and `list` answers the catalog.
                    if reply['v'] != 2 or not isinstance(result, (dict, list)):
                        raise ValueError('Unexpected reply')
                    with self._lock:
                        if self._ended:
                            continue
                        call = self._open.pop(reply['id'])
                    if isinstance(result, dict) and 'error' in result:
                        call.set_exception(DormerError(call.tool, result['error'], result.get('code', 'operation_failed'), result))
                    else:
                        call.set_result(result)
            except Exception:
                reason = 'Lost or invalid session response'
        self._fail(reason)
        self.close()

    def _send(self, line: bytes) -> None:
        try:
            with self._writing:
                self._process.stdin.write(line + b'\n')
                self._process.stdin.flush()
        except (OSError, ValueError):
            self._fail('Session exited')
        except BaseException:
            # Half a line may be out, and nothing can follow it.
            self._fail('Session was interrupted')
            raise

    def tools(self) -> list[dict[str, Any]]:
        """Read the catalog from this client's executable."""
        try:
            return json.loads(subprocess.check_output([self._binary, 'list'], timeout=10))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise DormerError('list', str(error)) from error

    def start(self, tool: str, **arguments: Any) -> Call:
        """Send a call and return without waiting for its answer. The Call can be cancelled from any thread."""
        with self._lock:
            self._sequence += 1
            call = Call(self, tool, self._sequence)
        try:
            request = json.dumps({'v': 2, 'id': call._id, 'name': tool, 'arguments': arguments}, allow_nan=False,
                                 separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        except (TypeError, ValueError, RecursionError) as error:
            raise DormerError(tool, str(error)) from error
        if len(request) > 1048576:
            raise DormerError(tool, 'Request exceeds 1 MiB')
        with self._lock:
            if self._ended:
                raise DormerError(tool, self._ended)
            if len(self._open) >= 32:
                raise DormerError(tool, 'Session has 32 calls in flight')
            self._open[call._id] = call
        self._send(request)
        return call

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """Call any catalog tool and wait for its answer. A failed command is never automatically replayed."""
        call = self.start(tool, **arguments)
        try:
            return call.result()
        except BaseException:
            # An interrupted wait does not leave the work running.
            call.cancel()
            raise

    def open(self, url: str, **options: Any) -> Tab:
        options.setdefault('tabId', uuid.uuid4().hex)
        result = self.call('preview_open', url=url, **options)
        return Tab(self, result['tabId'])

    def prepare(self, **options: Any) -> Tab:
        """Pay the first-render cost before the target URL arrives."""
        tab = self.open('about:blank', **options)
        try:
            tab.capture_png()
        except BaseException:
            try:
                tab.close()
            except DormerError:
                pass
            raise
        return tab


class Tab:
    """Owned preview handle. Create via Session.open or Session.prepare."""

    def __init__(self, session: Session, tab_id: str):
        self._session = session
        self.id = tab_id
        self._closed = False

    def __enter__(self) -> Tab:
        return self

    def __exit__(self, kind, *_):
        try:
            self.close()
        except DormerError:
            if kind is None:
                raise

    def close(self) -> None:
        if not self._closed:
            self._session.call('preview_close', tabId=self.id)
            self._closed = True

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        if self._closed:
            raise DormerError(tool, 'Tab is closed')
        scoped = tool.startswith(('preview_', 'scene_')) or tool in ('clock_step', 'tab_fork')
        if not scoped or tool in ('preview_open', 'preview_close', 'preview_check', 'preview_compare', 'scene_diff'):
            raise DormerError(tool, 'Expected an operation on an existing tab')
        # The one tool here that is about no tab. tests/clients.py holds this to the catalog.
        if tool != 'preview_profiles':
            arguments['tabId'] = self.id
        return self._session.call(tool, **arguments)

    def navigate(self, url: str, **options: Any) -> dict[str, Any]:
        return self.call('preview_navigate', url=url, **options)

    def evaluate(self, expression: str) -> Any:
        return self.call('preview_evaluate', expression=expression)['value']

    def capture_png(self) -> bytes:
        image = self.call('preview_capture')['screenshot']
        return base64.b64decode(image['data'], validate=True)
