"""Un único dueño asíncrono por WebSocket; el runtime nunca espera al TCP sin plazo."""
import asyncio
import concurrent.futures
import threading

from websockets.asyncio.client import connect


class ControlTransport:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.socket = None
        self._stopping = False  # Solo lo modifica el hilo del bucle.
        self.thread = threading.Thread(target=self._run, name="control-transport", daemon=True)
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
        finally:
            tasks = asyncio.all_tasks(self.loop)
            for task in tasks:
                task.cancel()
            if tasks:
                self.loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            self.loop.close()

    async def open(self, url, **options):
        self.socket = await connect(url, **options)
        return self.socket

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def abort(self):
        def shutdown():
            # El lector y el runtime pueden pedir el cierre de la misma conexión.
            if self._stopping:
                return
            self._stopping = True
            if self.socket is not None:
                self.socket.transport.abort()
            self.loop.stop()

        try:
            self.loop.call_soon_threadsafe(shutdown)
        except RuntimeError:  # Ya terminó.
            pass

    @staticmethod
    def result(future, timeout, stop=None):
        import time
        deadline = time.monotonic() + timeout
        while stop is None or not stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                return future.result(timeout=min(remaining, 0.05) if stop is not None else remaining)
            except concurrent.futures.TimeoutError:
                if future.done():
                    return future.result()
        future.cancel()
        raise TimeoutError("CONTROL_APPLICATION_TIMEOUT")
