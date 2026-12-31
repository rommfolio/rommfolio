"""Run window work off-thread and deliver current results on the UI loop."""
import logging
from concurrent.futures import FIRST_COMPLETED, Future, wait
from threading import Thread

log = logging.getLogger(__name__)
_FOREGROUND = object()


class BackgroundTasks:
    """Own request state on the UI thread; workers only compute and post results."""

    def __init__(self, dispatch):
        self._dispatch = dispatch
        self._closed = Future()
        self._pending = {}
        self._extending = False
        self.library_generation = 0
        self.generation = 0

    def post(self, callback, *args):
        def deliver():
            if not self._closed.done():
                callback(*args)
            return False

        if not self._closed.done():
            self._dispatch(deliver)

    def close(self):
        """Stop delivery only once no transfer or scan needs its completion."""
        if not self._closed.done():
            self._closed.set_result(None)
            self.cancel_pending()

    def wait_for_ui(self, result):
        """Release a waiting worker even if the main loop exits first."""
        wait((result, self._closed), return_when=FIRST_COMPLETED)
        if result.done():
            result.result()

    def pending(self, key):
        return key in self._pending

    @property
    def loading_more(self):
        return self._extending and self.pending(_FOREGROUND)

    @property
    def replacing(self):
        return not self._extending and self.pending(_FOREGROUND)

    def cancel_request(self):
        """Discard the current foreground result without canceling its worker."""
        self.generation += 1
        self._pending.pop(_FOREGROUND, None)

    def cancel_pending(self):
        """Discard window-scoped results without interrupting independent transfers."""
        self.invalidate_library()
        self._pending.clear()

    def invalidate_library(self):
        """Discard local results without invalidating independent server cache work."""
        self.cancel_request()
        self.library_generation += 1

    def request(self, fetch, apply, *, on_error, accepts, extend=False, executor=None):
        self.generation += 1
        self._extending = extend
        self.run(fetch, apply, on_error=on_error, accepts=accepts, key=_FOREGROUND, executor=executor)

    def run(self, fetch, apply, *, on_error=None, accepts=None, key=None, library_bound=False,
            executor=None):
        """Start work. A key replaces older work with that key, not other tasks."""
        if self._closed.done():
            return
        token = object()
        library_generation = self.library_generation
        if key is not None:
            self._pending[key] = token

        def finish(callback, value):
            if key is not None and self._pending.get(key) is not token:
                return
            try:
                current_library = not library_bound or library_generation == self.library_generation
                if current_library and callback is not None and (accepts is None or accepts()):
                    callback(value)
            finally:
                # Applying a result can start a new task. Leave that task pending.
                if key is not None and self._pending.get(key) is token:
                    del self._pending[key]

        def worker():
            try:
                result = fetch()
            except Exception as exc:
                if on_error is None:
                    log.exception("Background task failed")
                self.post(finish, on_error, str(exc))
            else:
                self.post(finish, apply, result)

        if executor is None:
            Thread(target=worker, daemon=True).start()
        else:
            executor.submit(worker)
