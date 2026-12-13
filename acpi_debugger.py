"""Prompt-synchronized access with bounded userspace I/O to Linux's ACPI debugfs interface."""
from contextlib import contextmanager
import os
import select
import time

DEVICE = '/sys/kernel/debug/acpi/acpidbg'
PROMPT = b'\n- '
SYNC = 'evaluate \\_REV'


class DebuggerError(RuntimeError):
    def __init__(self, message, command_started=False):
        super().__init__(message)
        self.command_started = command_started


def _reply(fd, marker, timeout):
    deadline = time.monotonic() + timeout
    data = bytearray()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('no complete debugger response')
        if not select.select([fd], [], [], left)[0]:
            continue
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            continue
        # The debugfs reader can briefly return zero while its thread starts.
        if not chunk:
            time.sleep(min(0.01, left))
            continue
        data.extend(chunk)
        if len(data) > 65536:
            raise RuntimeError('debugger response exceeds 64 KiB')
        start = data.find(marker)
        if start >= 0 and data.endswith(PROMPT):
            return bytes(data[start:]).decode('utf-8', errors='replace')


def _send(fd, data, timeout):
    deadline = time.monotonic() + timeout
    sent = 0
    while sent < len(data):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('debugger command could not be sent')
        if not select.select([], [fd], [], left)[1]:
            continue
        try:
            count = os.write(fd, data[sent:])
        except BlockingIOError:
            continue
        if not count:
            time.sleep(min(0.01, left))
            continue
        sent += count


_session = None


class Session:
    def __init__(self):
        self.fd = None

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)

    def request(self, command):
        started = False
        stage = 'open'
        try:
            if self.fd is None:
                self.fd = os.open(DEVICE, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
                stage = 'synchronize'
                _send(self.fd, (SYNC + '\n').encode(), 1)
                _reply(self.fd, b'Evaluating \\_REV\n', 1)
            stage = 'send'
            started = True
            _send(self.fd, (command + '\n').encode(), 1)
            stage = 'receive'
            method = command.split()[1]
            return _reply(self.fd, ('Evaluating ' + method + '\n').encode(), 2)
        except BaseException as exc:
            self.close()
            if isinstance(exc, InterruptedError) or not isinstance(exc, (OSError, RuntimeError)):
                raise
            raise DebuggerError(f'{stage}: {exc}', command_started=started) from exc


@contextmanager
def persistent():
    """Only the single-threaded profile daemon retains the exclusive reader."""
    global _session
    if _session is not None:
        raise RuntimeError('Debugger session already active')
    _session = Session()
    try:
        yield
    finally:
        session, _session = _session, None
        session.close()


def _evaluate(command):
    if _session is not None:
        return _session.request(command)
    with persistent():
        return _session.request(command)


def evaluate(command, read_only=False):
    """Retry session setup, or a read; never replay an ambiguous write."""
    for attempt in range(2):
        try:
            return _evaluate(command)
        except DebuggerError as exc:
            if attempt or (exc.command_started and not read_only):
                raise
            time.sleep(0.1)
