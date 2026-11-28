"""Serialize speech generation and playback for queued and immediate requests."""

from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
import threading

import sounddevice as sd


@dataclass(eq=False)
class SpeechRequest:
    text: str
    language: str
    speaker: str
    device: int
    monitor_device: int | None
    monitor_volume: float
    model_id: str | None = field(default=None, kw_only=True)
    cancelled: threading.Event = field(default_factory=threading.Event)


class SpeechPlayback:
    def __init__(self, synthesize, sample_rate):
        self.synthesize = synthesize
        self.sample_rate = sample_rate
        self.events = SimpleQueue()
        self.condition = threading.Condition()
        self.current = None
        self.pending = deque()
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="speech-playback")
        self.thread.start()

    def submit(self, request, interrupt, *, enqueue=False):
        with self.condition:
            if self.closed:
                return False
            if interrupt:
                self._cancel()
            elif not enqueue and (self.current is not None or self.pending):
                return False
            self.pending.append(request)
            self.condition.notify()
            return True

    def _cancel(self):
        if self.current is not None:
            self.current.cancelled.set()
        self.current = None
        self.pending.clear()

    def stop(self):
        with self.condition:
            self._cancel()

    def close(self):
        with self.condition:
            self._cancel()
            self.closed = True
            self.condition.notify()

    def drain(self):
        try:
            while True:
                yield self.events.get_nowait()
        except Empty:
            return

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                request = self.current = self.pending.popleft()
                self.events.put((request, "generating", None))
            status, error = "done", None
            try:
                audio = self.synthesize(request)
                if request.cancelled.is_set():
                    continue
                self.events.put((request, "playing", None))
                self._play(audio, request)
            except Exception as exc:
                status, error = "error", str(exc)
            finally:
                with self.condition:
                    if self.current is request:
                        self.current = None
                    if not request.cancelled.is_set():
                        self.events.put((request, status, error))

    def _output(self, audio, device, cancelled):
        position = 0

        def callback(output, frames, timing, status):
            nonlocal position
            output.fill(0)
            if cancelled.is_set():
                raise sd.CallbackAbort
            count = min(frames, len(audio) - position)
            output[:count, 0] = audio[position:position + count]
            position += count
            if position == len(audio):
                raise sd.CallbackStop

        return sd.OutputStream(device=device, channels=1, dtype="float32", samplerate=self.sample_rate,
                               latency="low", callback=callback)

    def _play(self, audio, request):
        outputs = [(audio, request.device)]
        if request.monitor_device is not None and request.monitor_device != request.device:
            outputs.append((audio * request.monitor_volume, request.monitor_device))
        with ExitStack() as stack:
            streams = []
            for samples, device in outputs:
                if request.cancelled.is_set():
                    return
                stream = self._output(samples, device, request.cancelled)
                stack.callback(stream.close)
                streams.append(stream)
            for stream in streams:
                if request.cancelled.is_set():
                    return
                stream.start()
                stack.callback(stream.abort)
            while any(stream.active for stream in streams):
                if request.cancelled.wait(0.01):
                    return
