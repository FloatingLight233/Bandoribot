"""Run the Irodori-TTS API in its own console and copy Python output to a log."""
import contextlib
from pathlib import Path
import runpy
import sys
import traceback


class ConsoleLog:
    def __init__(self, console, log):
        self.console, self.log = console, log

    def write(self, text):
        self.log.write(text)
        self.log.flush()
        if self.console is not None:
            self.console.write(text)
        return len(text)

    def flush(self):
        self.log.flush()
        if self.console is not None:
            self.console.flush()

    def isatty(self):
        return self.console is not None and self.console.isatty()

    @property
    def encoding(self):
        return getattr(self.console, 'encoding', 'utf-8')


def main():
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW('Irodori-TTS')
    log_path, script, *arguments = sys.argv[1:]
    sys.argv = [script, *arguments]
    sys.path.insert(0, str(Path(script).resolve().parent))
    with open(log_path, 'a', encoding='utf-8', buffering=1) as log:
        with contextlib.redirect_stdout(ConsoleLog(sys.stdout, log)), contextlib.redirect_stderr(ConsoleLog(sys.stderr, log)):
            try:
                print('Irodori-TTS | ' + script, flush=True)
                runpy.run_path(script, run_name='__main__')
            except Exception:
                traceback.print_exc()
                return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
