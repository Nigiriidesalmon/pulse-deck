from __future__ import annotations

import asyncio
import contextlib
import os
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, List, Optional


@dataclass
class StreamLaunch:
    command: List[str]
    cleanup_paths: List[str] = field(default_factory=list)
    context: Dict[str, Any] = field(default_factory=dict)
    creationflags: int = 0


LaunchFactory = Callable[[str], StreamLaunch]
LaunchCallback = Callable[[StreamLaunch], None]
StartCallback = Callable[[StreamLaunch, float], None]
StopCallback = Callable[[StreamLaunch, str], None]


class SharedFFmpegBroadcaster:
    """Run one bounded FFmpeg process and fan its bytes out to web clients."""

    def __init__(
        self,
        launch_factory: LaunchFactory,
        on_ready: Optional[LaunchCallback] = None,
        on_started: Optional[StartCallback] = None,
        on_stopped: Optional[StopCallback] = None,
        chunk_size: int = 8192,
        queue_chunks: int = 64,
        idle_timeout_sec: float = 4.0,
    ):
        self.launch_factory = launch_factory
        self.on_ready = on_ready
        self.on_started = on_started
        self.on_stopped = on_stopped
        self.chunk_size = max(1024, int(chunk_size))
        self.queue_chunks = max(16, int(queue_chunks))
        self.idle_timeout_sec = max(1.0, float(idle_timeout_sec))

        self._restart_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._genre: Optional[str] = None
        self._session_id = 0
        self._task: Optional[asyncio.Task] = None
        self._process: Optional[asyncio.subprocess.Process] = None
        self._subscribers: Dict[int, asyncio.Queue] = {}
        self._next_subscriber_id = 0

    async def subscribe(self, genre: str) -> AsyncIterator[bytes]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=self.queue_chunks)

        async with self._restart_lock:
            is_active = self._task is not None and not self._task.done()
            if not is_active or self._genre != genre:
                await self._stop_current()
                launch = self.launch_factory(genre)
                async with self._state_lock:
                    self._session_id += 1
                    session_id = self._session_id
                    launch.context["session_id"] = session_id
                    self._genre = genre
                    self._next_subscriber_id += 1
                    subscriber_id = self._next_subscriber_id
                    self._subscribers[subscriber_id] = queue
                    self._task = asyncio.create_task(self._run(session_id, launch))
                self._call(self.on_ready, launch)
            else:
                async with self._state_lock:
                    session_id = self._session_id
                    self._next_subscriber_id += 1
                    subscriber_id = self._next_subscriber_id
                    self._subscribers[subscriber_id] = queue

        async def iterator() -> AsyncIterator[bytes]:
            try:
                while True:
                    chunk = await queue.get()
                    if chunk is None:
                        break
                    yield chunk
            finally:
                await self._remove_subscriber(session_id, subscriber_id)

        return iterator()

    async def close(self) -> None:
        async with self._restart_lock:
            await self._stop_current()

    async def _run(self, session_id: int, launch: StreamLaunch) -> None:
        process = None
        stderr_task = None
        stderr_lines: List[str] = []
        error = ""

        try:
            process = await asyncio.create_subprocess_exec(
                *launch.command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=launch.creationflags,
            )
            async with self._state_lock:
                if session_id != self._session_id:
                    process.terminate()
                    return
                self._process = process

            stderr_task = asyncio.create_task(self._drain_stderr(process, stderr_lines))
            first_chunk = True
            while True:
                chunk = await process.stdout.read(self.chunk_size)
                if not chunk:
                    break
                if first_chunk:
                    first_chunk = False
                    self._call(self.on_started, launch, time.time())
                await self._broadcast(session_id, chunk)

            return_code = await process.wait()
            if return_code:
                error = "\n".join(stderr_lines[-12:]) or f"FFmpeg exited with code {return_code}"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = str(exc)
        finally:
            if process is not None and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()

            if stderr_task is not None:
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stderr_task

            for path in launch.cleanup_paths:
                with contextlib.suppress(OSError):
                    os.unlink(path)

            queues: List[asyncio.Queue] = []
            async with self._state_lock:
                if session_id == self._session_id:
                    queues = list(self._subscribers.values())
                    self._subscribers.clear()
                    self._task = None
                    self._process = None
                    self._genre = None
            for queue in queues:
                self._finish_queue(queue)
            self._call(self.on_stopped, launch, error)

    async def _broadcast(self, session_id: int, chunk: bytes) -> None:
        async with self._state_lock:
            if session_id != self._session_id:
                return
            subscribers = list(self._subscribers.items())

        stale = []
        for subscriber_id, queue in subscribers:
            try:
                queue.put_nowait(chunk)
            except asyncio.QueueFull:
                stale.append((subscriber_id, queue))

        if stale:
            async with self._state_lock:
                if session_id == self._session_id:
                    for subscriber_id, queue in stale:
                        self._subscribers.pop(subscriber_id, None)
                        self._finish_queue(queue, discard=True)

    async def _remove_subscriber(self, session_id: int, subscriber_id: int) -> None:
        should_schedule_stop = False
        async with self._state_lock:
            if session_id == self._session_id:
                self._subscribers.pop(subscriber_id, None)
                should_schedule_stop = not self._subscribers and self._task is not None
        if should_schedule_stop:
            asyncio.create_task(self._stop_if_idle(session_id))

    async def _stop_if_idle(self, session_id: int) -> None:
        await asyncio.sleep(self.idle_timeout_sec)
        async with self._state_lock:
            should_stop = (
                session_id == self._session_id
                and not self._subscribers
                and self._task is not None
            )
        if should_stop:
            async with self._restart_lock:
                await self._stop_current()

    async def _stop_current(self) -> None:
        async with self._state_lock:
            task = self._task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _drain_stderr(
        self,
        process: asyncio.subprocess.Process,
        lines: List[str],
    ) -> None:
        while True:
            raw = await process.stderr.readline()
            if not raw:
                return
            lines.append(raw.decode("utf-8", errors="replace").strip())
            if len(lines) > 64:
                del lines[: len(lines) - 64]

    @staticmethod
    def _finish_queue(queue: asyncio.Queue, discard: bool = False) -> None:
        if discard:
            while not queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
        try:
            queue.put_nowait(None)
        except asyncio.QueueFull:
            while not queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(None)

    @staticmethod
    def _call(callback, *args) -> None:
        if callback is None:
            return
        with contextlib.suppress(Exception):
            callback(*args)
