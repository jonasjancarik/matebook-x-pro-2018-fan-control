"""Prompt-synchronized access with bounded userspace I/O to Linux's ACPI debugfs interface."""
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


def _evaluate(command):
    fd = None
    started = False
    try:
        fd = os.open(DEVICE, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        # A harmless predefined ACPI object identifies a fresh response even
        # when the initial prompt was delayed, fragmented or lost at startup.
        _send(fd, (SYNC + '\n').encode(), 2)
        _reply(fd, b'Evaluating \\_REV\n', 2)
        started = True
        _send(fd, (command + '\n').encode(), 2)
        method = command.split()[1]
        return _reply(fd, ('Evaluating ' + method + '\n').encode(), 4)
    except (OSError, RuntimeError) as exc:
        raise DebuggerError(str(exc), command_started=started) from exc
    finally:
        if fd is not None:
            os.close(fd)


def evaluate(command, read_only=False):
    """Retry session setup, or a read; never replay an ambiguous write."""
    for attempt in range(2):
        try:
            return _evaluate(command)
        except DebuggerError as exc:
            if attempt or (exc.command_started and not read_only):
                raise
            time.sleep(0.1)
