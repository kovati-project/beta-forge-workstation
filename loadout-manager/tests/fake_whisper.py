"""faster-whisper-server v0.5.0 as far as loadout-manager can tell (#463), after
its model_manager.py, routers/misc.py and routers/stt.py:

* a request puts its model in the list BEFORE loading it, so /api/ps lists a
  model while it loads or downloads, and still after the load failed;
* only the unload of a really loaded model, after the idle TTL, removes it;
* loads are serialized per model: a request waits for the one before it, and
  after a failed load the next request tries again;
* a request the client gave up on keeps its server thread, and with all 40
  threads taken /api/ps does not answer either.

The GPU memory figures are the ones the issues report, not measurements.
"""

import asyncio

import httpx

MODEL = "Systran/faster-whisper-large-v3"
THREADS = 40
IDLE_TTL = 300
LOADING, LOADED, LEAKED, RESIDUE = 1400, 1900, 1434, 686      # MiB


class FakeWhisper:
    def __init__(self, clock):
        self.clock = clock          # {"t": seconds}
        self.loop = None            # for client(): the loop the requests live on
        self.load = "ok"            # what a load does: "ok" | "fail" | "hang"
        self.leaves = LEAKED        # MiB a failed load leaves (0: wrong model name)
        self.residue = RESIDUE      # MiB an idle unload leaves
        self.infer = None           # a Response: what a loaded model answers instead
        self.drop = None            # an httpx error: the connection breaks
        self.attempts = 0           # load attempts
        self.threads = 0
        self.peak = 0
        self.others = []            # other models in the list
        self.ttl = IDLE_TTL         # float("inf"): clients keep the model in use
        self._clean()
        self._jobs = set()
        self._lock = self._gate = self._bound = None

    def _clean(self):
        self.listed = self.loaded = self.loading = False
        self.idle_since = 0.0
        self.leak = self.kept = 0

    # -- what the server holds ------------------------------------------------

    def _expire(self):
        if (self.loaded and not self.threads
                and self.clock["t"] - self.idle_since >= self.ttl):
            self.unload()

    def unload(self):
        """The idle unload. A failed or loading entry stays listed."""
        if self.loaded and not self.threads:
            self.listed = self.loaded = False
            self.kept = self.residue

    def held_mib(self):
        self._expire()
        now = LOADED if self.loaded else LOADING if self.loading else self.kept
        return self.leak + now

    def models(self):
        self._expire()
        return self.others + ([MODEL] if self.listed else [])

    def restart(self):
        """A new server process: nothing listed or held, connections broken."""
        for job, broken in list(self._jobs):
            loop = job.get_loop()
            if not loop.is_closed():
                loop.call_soon_threadsafe(lambda f=broken: f.done() or f.set_result(None))
        self._clean()
        self.threads, self.others = 0, []
        self._lock = self._gate = self._bound = None

    # -- requests -------------------------------------------------------------

    def _sync(self):
        loop = asyncio.get_running_loop()
        if self._bound is not loop:
            self._bound, self._lock, self._gate = loop, asyncio.Lock(), asyncio.Event()

    def finish_load(self, result="ok"):
        """End a hanging load."""
        self.load = result
        if self._gate:
            self._gate.set()

    async def _serve(self):
        """One transcription on a server thread; returns its Response."""
        self._sync()
        lock, gate = self._lock, self._gate
        self.listed = True
        self.threads += 1
        self.peak = max(self.peak, self.threads)
        try:
            async with lock:
                if not self.loaded:
                    self.attempts += 1
                    self.loading = True
                    while self.load == "hang":
                        gate.clear()
                        await gate.wait()
                    self.loading = False
                    if self.load == "fail":
                        self.leak = max(self.leak, self.leaves)
                        return httpx.Response(500, text="Internal Server Error")
                    self.loaded, self.kept = True, 0
            self.idle_since = self.clock["t"]
            return self.infer or httpx.Response(200, json={"text": ""})
        finally:
            if self._lock is lock:      # not reset by a restart meanwhile
                self.threads -= 1

    def client(self):
        """A transcription Open WebUI sends straight to the server."""
        async def send():
            self._sync()
            job = asyncio.ensure_future(self._serve())
            self._jobs.add((job, asyncio.get_running_loop().create_future()))
            for _ in range(5):
                await asyncio.sleep(0)
            return job
        return self.loop.run_until_complete(send())

    async def transcribe(self, request):
        read = request.extensions.get("timeout", {}).get("read")
        self._sync()
        if self.drop:
            if not isinstance(self.drop, httpx.ConnectError):
                self.listed = True      # it got as far as asking for the model
            raise self.drop
        stuck = not self.loaded and self.load == "hang"
        loop = asyncio.get_running_loop()
        job, broken = asyncio.ensure_future(self._serve()), loop.create_future()
        entry = (job, broken)
        self._jobs.add(entry)
        job.add_done_callback(lambda _: self._jobs.discard(entry))
        if stuck and read is not None:
            # no real waiting: the client's read timeout passes, the thread stays
            await asyncio.sleep(0)
            raise httpx.ReadTimeout("still loading", request=request)
        await asyncio.wait({job, broken}, return_when=asyncio.FIRST_COMPLETED)
        if broken.done():
            job.cancel()
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return job.result()

    async def answer(self, request):
        if request.url.path == "/v1/audio/transcriptions":
            return await self.transcribe(request)
        assert request.url.path == "/api/ps"
        if self.threads >= THREADS:
            raise httpx.ReadTimeout("no free thread", request=request)
        return httpx.Response(200, json={"models": self.models()})
