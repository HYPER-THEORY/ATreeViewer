"""GPU timing on this machine: what is reachable, and what the renderer uses.

Two mechanisms, one shipped, one kept as the witness.

The shipped one is :class:`CompletionSentinel`. It answers the only question the
contract asks -- "when did the work this frame submitted finish" -- with a four
byte value the frame's own encoder copies and the CPU then maps. wgpu-core hands
a ``MAP_READ`` map back only after the queue has walked past the copy that fills
it, and the copy is the last command of the submission, so a successful map whose
bytes equal :data:`SENTINEL_MAGIC` is proof the frame completed. The wait is
therefore a real GPU completion wait on every device this project runs on, with
no feature request and no second device.

The witness is :func:`timestamp_probe`. wgpu 0.33 does expose timestamp queries
-- ``create_query_set``, ``resolve_query_set``, ``begin_render_pass`` with
``timestamp_writes``, and the ``write_timestamp`` helper under
``wgpu.backends.wgpu_native.extras`` -- and the adapters on the development
machine advertise ``timestamp-query``, ``timestamp-query-inside-encoders`` and
``timestamp-query-inside-passes``. What blocks the renderer from using them is
not the library but the wish list: the process-wide default device the renderer,
``offscreen.py`` and rendercanvas all share is asked for
``device.PREFERRED_FEATURES`` -- ``primitive-index``, nothing else -- so
``timestamp-query`` is not among its features and a query set on it fails
validation inside ``wgpuDeviceCreateQuerySet``. Naming the feature in that list
would put it on the *same* device, since the shared door unions the wish with
what the adapter carries; what would not survive a move is the buffers, because
wgpu objects do not cross devices. :func:`timestamp_probe` therefore keeps a
dedicated device of its own -- the one it was measured with, carrying exactly the
feature it asked for -- and reports the pure GPU span, so a reader can compare
the two numbers and see how much of the completion wait is the GPU.

Nothing in this module is imported by ``ui``; ``render`` must not reach upward,
and the caller that wants a number passes the device or the renderer in.

Failure policy
--------------
Every entry point here returns ``None`` (or an ``"ok": False`` dict) rather than
raising: a timing lane that can break a frame is worse than a missing number, and
contract 9.5 says an unmeasured value never gets dressed up as a zero.
"""

from __future__ import annotations

import struct
import time
from typing import Any, Dict, Optional

import wgpu

#: The word the frame writes into the sentinel source buffer. Any value would do for
#: ordering; this one is load bearing for the *report*, because a destination that reads
#: back anything else is a destination the CPU has not seen the GPU write, which is
#: exactly the case the number must refuse to name.
SENTINEL_MAGIC = 0x5A7A1234

#: Bytes allocated on each side of the sentinel. The copy is four (``copy_size`` must be a
#: multiple of four) and the rest is slack for a map, whose offset and size are further
#: constrained by ``wgpu`` alignment rules; four bytes of real payload inside a 16 byte
#: buffer is what a ``MAP_READ`` map accepts without a stride argument anywhere.
SENTINEL_BYTES = 16

#: The feature the timestamp lane asks for, spelled the way ``enums.FeatureName`` and the
#: adapter's own ``features`` set both spell it.
TIMESTAMP_FEATURE = "timestamp-query"


class CompletionSentinel:
    """One frame's completion, as a four byte buffer copy the CPU waits on.

    Usage, inside the code that owns the encoder::

        armed = sentinel.arm(encoder)          # appends the last command
        queue.submit([encoder.finish()])       # the submission being measured
        wait_ms = sentinel.collect(started) if armed else None

    ``started`` is the ``time.perf_counter()`` value taken immediately before the
    ``submit`` call, which is where the measured span starts: the call itself, the
    queue's drain, the GPU's work and the CPU's wake-up are all inside it.

    One destination buffer is reused across frames, and it is unmapped again before
    :meth:`collect` returns, so the next frame's copy can be submitted against it. That
    is the same lifecycle :meth:`ViewerRenderer.read_pixels` runs on its readback buffer.
    """

    def __init__(self, device: Any) -> None:
        self._device = device
        self._src: Optional[Any] = None
        self._dst: Optional[Any] = None
        self._error = ""
        #: Frames whose wait this probe answered, and the frames it declined to. A
        #: ``stats`` reader needs the second count: ``last_gpu_wait_ms`` staying ``None``
        #: for a hundred frames is a refusal, not a zero.
        self.measured = 0
        self.refused = 0

    @property
    def error(self) -> str:
        """The one line reason the probe stopped working, ``""`` while it has not failed."""
        return self._error

    def _ensure_buffers(self) -> bool:
        """Build the two buffers once. False with a recorded reason when the device refuses."""
        if self._src is not None and self._dst is not None:
            return True
        try:
            if self._src is None:
                # COPY_DST is not decoration: ``queue.write_buffer`` rejects a destination
                # that does not name it, which is how the seeding of the magic word fails
                # loudly at creation instead of at the first frame.
                self._src = self._device.create_buffer(
                    label="atree-gpu-sentinel-src",
                    size=SENTINEL_BYTES,
                    usage=int(wgpu.BufferUsage.COPY_SRC) | int(wgpu.BufferUsage.COPY_DST),
                )
                self._device.queue.write_buffer(
                    self._src, 0, struct.pack("<I", SENTINEL_MAGIC))
            if self._dst is None:
                self._dst = self._device.create_buffer(
                    label="atree-gpu-sentinel-dst",
                    size=SENTINEL_BYTES,
                    usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
                )
        except Exception as exc:
            self._error = _refusal(exc)
            self._src = None
            self._dst = None
            self.refused += 1
            return False
        return True

    def arm(self, encoder: Any) -> bool:
        """Append the sentinel copy to ``encoder``; True when the frame can be waited on."""
        if not self._ensure_buffers():
            return False
        try:
            encoder.copy_buffer_to_buffer(self._src, 0, self._dst, 0, 4)
        except Exception as exc:
            # An encoder that will not take the copy is an encoder about to fail anyway;
            # the frame reports its own error, and this lane reports only that it measured
            # nothing.
            self._error = _refusal(exc)
            self.refused += 1
            return False
        return True

    def collect(self, started: float) -> Optional[float]:
        """Block until the armed copy lands, and return the milliseconds since ``started``.

        ``None`` on every refusal, including the case the ordering argument depends on: a
        destination that does not read back :data:`SENTINEL_MAGIC` did not go through the
        GPU, so nothing about this frame's completion is known.
        """
        if self._dst is None:
            self.refused += 1
            return None
        try:
            self._dst.map_sync(wgpu.MapMode.READ)
        except Exception as exc:
            self._error = _refusal(exc)
            self.refused += 1
            return None
        try:
            raw = bytes(self._dst.read_mapped()[:4])
            done = time.perf_counter()
        except Exception as exc:
            self._error = _refusal(exc)
            self.refused += 1
            return None
        finally:
            # The buffer has to go back to the GPU before the next frame may copy into it,
            # and a map that failed still needs the cleanup; the reason is already recorded.
            try:
                self._dst.unmap()
            except Exception:
                pass
        if len(raw) < 4 or struct.unpack("<I", raw)[0] != SENTINEL_MAGIC:
            self._error = "sentinel read back %r, not the magic word" % (raw,)
            self.refused += 1
            return None
        self.measured += 1
        return (done - float(started)) * 1000.0

    def dispose(self) -> None:
        """Release both buffers. Idempotent, and never raises out of a teardown path."""
        for name in ("_src", "_dst"):
            buffer = getattr(self, name)
            setattr(self, name, None)
            if buffer is None:
                continue
            try:
                buffer._release()
            except Exception:
                pass


def _one_line(text: str) -> str:
    """First line of a device message, with the control characters that follow it dropped."""
    return " ".join(str(text).split())[:200]


#: The most characters a refusal may occupy, prefix counted. The witness test quotes it.
ERROR_BUDGET = 200


def _refusal(exc: BaseException) -> str:
    """``TypeName: first line``, clamped with the type name counted.

    :func:`_one_line` bounds the message, and every caller puts a type name in front of
    it, so a device message at the bound arrives longer than the bound and a refusal stops
    fitting the one line it promised to be.
    """
    return ("%s: %s" % (type(exc).__name__, _one_line(str(exc))))[:ERROR_BUDGET]


#: Workgroup size of :data:`PROBE_SHADER`, and the iteration count that makes the span long
#: enough to read off a nanosecond counter without turning the probe into a stall. Measured
#: on the development machine: 16384 threads times 2000 iterations is a 0.3-0.6 ms GPU span,
#: which is 300000-600000 counts -- three orders of magnitude above the counter's own noise.
PROBE_WORKGROUP_SIZE = 64
PROBE_THREADS = 65536
PROBE_ITERATIONS = 20000

#: A dependent scalar chain, so the compiler cannot fold it away and the span is the GPU's.
PROBE_SHADER = """
@group(0) @binding(0) var<storage, read_write> data: array<f32>;
@compute @workgroup_size(%(workgroup)s)
fn probe_main(@builtin(global_invocation_id) gid: vec3<u32>) {
    var x = data[gid.x];
    for (var i: u32 = 0u; i < %(iterations)s; i = i + 1u) {
        x = x * 1.000001 + 0.0001;
    }
    data[gid.x] = x;
}
""" % {"workgroup": PROBE_WORKGROUP_SIZE, "iterations": PROBE_ITERATIONS}


def timestamp_probe() -> Dict[str, Any]:
    """Measure one real GPU span twice: by timestamp counter, and by waiting for it.

    Runs on a device dedicated to the probe (``get_device`` with
    ``required_features=("timestamp-query",)``) because the shared default device is
    asked for ``device.PREFERRED_FEATURES`` only -- ``primitive-index``, never this
    feature -- and answers a query set with a validation error.
    When the feature is granted the report carries ``gpu_ms`` (the counter delta, pure GPU)
    and ``wait_ms`` (the completion wait of the same submission, the quantity the renderer
    publishes), so the substitution the renderer had to make is a measured sentence rather
    than an assertion.

    This is a witness for the docs and the tools, not a render path: nothing here runs
    while a viewport draws, and the second device it builds is its own.
    """
    from .device import get_device

    report: Dict[str, Any] = {
        "ok": False,
        "feature": TIMESTAMP_FEATURE,
        "adapter": "",
        "backend": "",
        "error": "",
        "gpu_ms": None,
        "wait_ms": None,
        "counts": None,
        # Present from the start rather than added once the device exists: a reader that
        # walks the report should not have to know which of the four failure returns it
        # got. Overwritten with the real answer as soon as a sentinel can be armed.
        "sentinel": None,
    }
    try:
        adapter, device, queue = get_device(required_features=(TIMESTAMP_FEATURE,))
    except Exception as exc:
        report["error"] = _refusal(exc)
        return report
    info = getattr(adapter, "info", None) or {}
    report["adapter"] = _one_line(str(info.get("device") or info.get("description") or ""))
    report["backend"] = str(info.get("backend_type") or "")
    if TIMESTAMP_FEATURE not in set(str(f) for f in getattr(device, "features", ())):
        report["error"] = "device came back without the feature it was asked for"
        return report
    sentinel: Optional[CompletionSentinel] = None
    try:
        query_set = device.create_query_set(label="atree-probe-queries",
                                            type="timestamp", count=2)
        resolve = device.create_buffer(
            label="atree-probe-resolve",
            size=2 * 8,
            usage=int(wgpu.BufferUsage.QUERY_RESOLVE) | int(wgpu.BufferUsage.COPY_SRC),
        )
        # A QUERY_RESOLVE buffer may not be mapped -- wgpu asks for a copy into a
        # COPY_DST | MAP_READ buffer first -- so the counters land here before the CPU reads
        # them, which is also the second completion signal in this submission.
        resolved = device.create_buffer(
            label="atree-probe-resolved",
            size=2 * 8,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        cells = device.create_buffer(
            label="atree-probe-cells",
            size=PROBE_THREADS * 4,
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST)
            | int(wgpu.BufferUsage.COPY_SRC),
        )
        module = device.create_shader_module(label="atree-probe-kernel", code=PROBE_SHADER)
        layout = device.create_bind_group_layout(entries=[{
            "binding": 0,
            "visibility": int(wgpu.ShaderStage.COMPUTE),
            "buffer": {"type": wgpu.BufferBindingType.storage},
        }])
        bind_group = device.create_bind_group(
            layout=layout,
            entries=[{"binding": 0, "resource": {"buffer": cells, "offset": 0,
                                                 "size": PROBE_THREADS * 4}}],
        )
        pipeline = device.create_compute_pipeline(
            label="atree-probe-pipeline",
            layout=device.create_pipeline_layout(bind_group_layouts=[layout]),
            compute={"module": module, "entry_point": "probe_main"},
        )
        encoder = device.create_command_encoder(label="atree-probe-frame")
        # The pass itself, bracketed by the counters. ``timestamp_writes`` on the pass
        # descriptor is the WebGPU spelling wgpu-py forwards; the encoder level
        # ``write_timestamp`` is the wgpu-native extra, and the pass form is what a driver
        # is allowed to schedule tightly around the work.
        pass_encoder = encoder.begin_compute_pass(label="atree-probe-pass", timestamp_writes={
            "query_set": query_set,
            "beginning_of_pass_write_index": 0,
            "end_of_pass_write_index": 1,
        })
        pass_encoder.set_pipeline(pipeline)
        pass_encoder.set_bind_group(0, bind_group, [])
        pass_encoder.dispatch_workgroups(PROBE_THREADS // PROBE_WORKGROUP_SIZE, 1, 1)
        pass_encoder.end()
        encoder.resolve_query_set(query_set, 0, 2, resolve, 0)
        encoder.copy_buffer_to_buffer(resolve, 0, resolved, 0, 16)
        # Last command of the submission, so its completion is the frame's completion.
        sentinel = CompletionSentinel(device)
        armed = sentinel.arm(encoder)
        started = time.perf_counter()
        queue.submit([encoder.finish()])
        # Mapping the copied counters is itself a queue-ordered wait, so the read below
        # cannot happen before the submission retired. ``device._poll_wait`` was tried for
        # this job on the development machine and returned 1.8 ms after a 7 ms kernel: with a
        # null submission index it does maintenance, it does not wait.
        resolved.map_sync(wgpu.MapMode.READ)
        try:
            raw = bytes(resolved.read_mapped()[:16])
        finally:
            resolved.unmap()
        wait_ms = sentinel.collect(started) if armed else None
        counts = [struct.unpack_from("<Q", raw, offset)[0] for offset in (0, 8)]
        report["counts"] = counts
        report["gpu_ms"] = (counts[1] - counts[0]) / 1.0e6
        report["wait_ms"] = wait_ms
        report["sentinel"] = bool(armed)
        report["ok"] = bool(counts[1] > counts[0])
        if not report["ok"]:
            report["error"] = "the two counters came back identical or out of order"
    except Exception as exc:
        report["error"] = _refusal(exc)
    try:
        sentinel.dispose()
    except Exception:
        pass
    return report
