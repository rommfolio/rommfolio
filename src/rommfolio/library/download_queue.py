"""FIFO scheduling on the owner thread; only the head may start a worker."""
from collections import deque
from dataclasses import dataclass, replace
from itertools import count
from threading import Event
from time import time

from .history import TransferEvent
from .transfers import DownloadRequest, Transfer


@dataclass
class Pending:
    client: object
    request: DownloadRequest
    history_id: int
    added: int
    canceling: bool = False

    def cancel(self):
        self.canceling = True

    def prepare(self, inventory, settings, config, current):
        if not current():
            raise ValueError("The connection or platform changed. Review the game before downloading.")
        request = self.request
        if request.selection is None:
            request = replace(request, selection=inventory.selection())
        return Transfer(inventory, self.client, settings, config, request, current=current)


@dataclass
class MediaBatch:
    client: object
    title: str
    media_cancel: Event
    history_id = None

    @property
    def canceling(self):
        return self.media_cancel.is_set()

    def cancel(self):
        self.media_cancel.set()


class DownloadQueue:
    def __init__(self):
        self.active: Pending | Transfer | MediaBatch | None = None
        self.waiting: deque[Pending] = deque()
        # Temporary list identities never overlap SQLite history IDs.
        self._ids = count(-1, -1)

    def with_queue(self, client, entries):
        """Keep transfers visible through publication, media work and history clears."""
        live = []
        for job in (self.active, *self.waiting):
            if not isinstance(job, (Pending, Transfer)) or job.client is not client:
                continue
            state = "active" if job is self.active else "queued"
            if isinstance(job, Transfer):
                event = next((e for e in entries if e.id == job.history_id), None)
                if event is not None:
                    live.append(replace(event, state=state, message=""))
                    entries = [e for e in entries if e.id != job.history_id]
                    continue
            request = job.request
            live.append(TransferEvent(job.history_id, request.rom_id, request.title, request.platform_id,
                                      request.platform_title, request.cover_path, request.size, job.added, state, ""))
        return live + entries

    def find(self, client, rom_id):
        for job in (self.active, *self.waiting):
            if isinstance(job, (Pending, Transfer)) and job.client is client and job.request.rom_id == rom_id:
                return job

    def enqueue(self, client, request):
        if isinstance(self.active, MediaBatch) or self.find(client, request.rom_id):
            return None
        job = Pending(client, request, next(self._ids), int(time()))
        if self.active is None:
            self.active = job
        else:
            self.waiting.append(job)
        return job

    def prepared_attempt(self, transfer):
        if self.active.canceling:
            transfer.cancel()
        self.active = transfer
        # Requests submitted during the first asynchronous library lookup
        # must not follow a subsequent library switch.
        for job in self.waiting:
            if job.request.selection is None:
                job.request = replace(job.request, selection=transfer.request.selection)

    def advance(self):
        self.active = self.waiting.popleft() if self.waiting else None
        return self.active

    def cancel_job(self, job, *, clear_queue=False):
        if clear_queue:
            self.waiting.clear()
        if job is self.active:
            job.cancel()
        elif job in self.waiting:
            self.waiting.remove(job)
