"""ARP's own shader reader and module cache (owner dev1).

WGSL has no include mechanism, so a pass is assembled in Python from the files it
needs.  The shipped renderer does that with ``renderer.read_shader``, which prefixes
``common.wgsl`` unconditionally -- and an ARP pass that does not sample a material has
no business compiling ``material_eval`` into it, while one that does needs
``arp_abi.wgsl`` *first*, which ``read_shader`` never puts anywhere.  So ARP has this
loader instead, and nothing in it calls ``read_shader`` or ``common_source``.

Order is the contract (section 14).  An ARP source is

    arp_abi.wgsl -> each include, in the order the caller gave -> the body

``arp_abi.wgsl`` is always present because every ARP struct lives there, and a caller
never names it in ``includes`` -- doing so would concatenate the ABI twice and the
compile error for a duplicate ``ArpCamera`` is a confusing way to say "you listed the
ABI file twice".  ``common`` is an ordinary include, passed the same way::

    module_for(device, "arp_shade", ("arp_lib_shadow", "common"))

which is what makes "some ARP passes see common.wgsl and some do not" a call site
detail rather than a loader policy.

Duplicate include names are refused rather than deduplicated.  A caller that asked for
``common`` twice wanted two different things -- a typo in a tuple, or a helper file that
already pulls in what it names -- and silently dropping the second copy would hide the
mistake while leaving the first one's definitions in an order the caller did not ask
for.  A refusal is also the only way the ``@`` count contract stays meaningful: section
14 makes a library file binding-free and entry-point-free precisely so two passes that
include it cannot declare the same slot twice, and a duplicated include is the same bug
arriving from the other direction.

``module_for`` caches one module per ``(name, includes)`` on one device, keyed by device
identity: wgpu-py lets a module built on device A be handed to device B, where it is
invalid, and a test that builds a second device must not receive the first one's module.

The error types are ``renderer``'s, imported lazily.  ``atreeviewer.render`` deliberately
does not import its submodules, and ``renderer`` is the heavy one, so the import happens
on first use here the way ``voxel_compute._build_pipelines`` does it, and ARP keeps local
subclasses if that import ever fails (a package level cycle would look like an
``AttributeError`` on a half-initialised module, hence the wide guard).
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple

__all__ = [
    "ARP_SHADER_DIR",
    "SHADER_SUFFIX",
    "ABI_SHADER",
    "ENTRY_DIRECTIVES",
    "BINDING_DIRECTIVES",
    "ShaderSourceError",
    "ShaderCompileError",
    "sanitize",
    "arp_source_path",
    "read_arp_file",
    "read_arp_source",
    "declaration_lines",
    "binding_lines",
    "check_library_text",
    "module_for",
    "clear_cache",
    "cache_stats",
    "shader_names",
]

#: ARP reads ``atreeviewer/render/shaders``, the same directory the shipped renderer
#: uses, derived from this file so a checkout anywhere resolves it.  It is a module
#: global rather than a constant read inside the helpers because a test aims the loader
#: at a temporary tree by rebinding this name.
ARP_SHADER_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shaders"
)

SHADER_SUFFIX = ".wgsl"

#: The file that is always first.  Named here so ``read_arp_source`` and the refusal of
#: a caller who repeats it read as one policy.
ABI_SHADER = "arp_abi"

#: Directives that make a WGSL file a pass entry point rather than a library.
ENTRY_DIRECTIVES = ("@compute", "@fragment", "@vertex")

#: Directives that claim a bind slot in a module scope ``var``.  A library file may not
#: carry these (section 14), because two passes that include it would declare one slot
#: twice.  ``@location``, ``@builtin`` and ``@interpolate`` are deliberately absent: they
#: annotate *struct members*, which is exactly what a shared struct does, and
#: ``common.wgsl`` -- a legal include -- carries nine of them.
BINDING_DIRECTIVES = ("@group(", "@binding(")


def _local_sanitize(text):
    # type: (object) -> str
    """``renderer.sanitize`` for the case where that module could not be imported."""
    kept = "".join(char if 32 <= ord(char) < 127 else " " for char in str(text))
    return " ".join(kept.split()).encode("ascii", "backslashreplace").decode("ascii")


def _one_line(text):
    # type: (object) -> str
    """``text`` as one printable ASCII line, the shape contract 7.1 requires."""
    return " ".join(sanitize(text).split())


def _load_renderer_errors():
    # type: () -> tuple
    """``(source error, compile error, sanitize)`` from ``renderer`` when it is reachable.

    ``atreeviewer.render`` does not import its submodules and ``renderer`` is the heavy
    one, so this is the only place the package is pulled in -- the same way
    ``voxel_compute._build_pipelines`` reaches it.  A package level import cycle would
    surface as an ``AttributeError`` on a half built module, hence the wide guard.
    """
    from .. import renderer as _renderer
    return (_renderer.ShaderSourceError, _renderer.ShaderCompileError, _renderer.sanitize)


try:  # pragma: no cover - the normal path is that this succeeds
    ShaderSourceError, ShaderCompileError, sanitize = _load_renderer_errors()
except Exception:  # noqa: BLE001 - see the guard note above

    class ShaderSourceError(RuntimeError):  # type: ignore[no-redef]
        """A ``.wgsl`` file is missing, misnamed, duplicated, or not pure ASCII."""

    class ShaderCompileError(RuntimeError):  # type: ignore[no-redef]
        """An assembled ARP source failed to compile."""

        def __init__(self, stage, detail):
            # type: (str, str) -> None
            self.stage = stage
            self.detail = detail
            RuntimeError.__init__(self, "%s failed: %s" % (stage, _one_line(detail)))

    sanitize = _local_sanitize


_FILE_CACHE = {}  # type: Dict[str, str]
_SOURCE_CACHE = {}  # type: Dict[Tuple[str, Tuple[str, ...]], str]
_MODULE_CACHE = {}  # type: Dict[Tuple[str, Tuple[str, ...]], Tuple[Any, Any]]


# ---------------------------------------------------------------------------
# Names and files
# ---------------------------------------------------------------------------


def _stem(name, what):
    # type: (object, str) -> str
    """Validate one shader name and return it without its suffix."""
    if not isinstance(name, str):
        raise ShaderSourceError("arp %s wants a file name, got %s"
                                % (what, type(name).__name__))
    text = name.strip()
    if text.endswith(SHADER_SUFFIX):
        text = text[:-len(SHADER_SUFFIX)]
    if not text:
        raise ShaderSourceError("arp %s is empty" % what)
    if "/" in text or "\\" in text or ".." in text or os.path.isabs(text):
        raise ShaderSourceError("arp %s wants a bare file name, got %s" % (what, name))
    if not all(char.isalnum() or char == "_" for char in text) or not text[0].isalpha():
        raise ShaderSourceError("arp %s wants letters, digits and underscores, got %s"
                                % (what, name))
    if not text.isascii():
        raise ShaderSourceError("arp %s is not pure ASCII, got %s" % (what, name))
    return text


def arp_source_path(name):
    # type: (object) -> str
    """The path ``name`` resolves to under ``ARP_SHADER_DIR``."""
    return os.path.join(ARP_SHADER_DIR, "%s%s" % (_stem(name, "shader name"), SHADER_SUFFIX))


def shader_names():
    # type: () -> tuple
    """The ARP shaders present in ``ARP_SHADER_DIR``, sorted.

    A convenience for a caller that wants to report which half of the ARP file table
    exists -- section 14's pinned list is a contract test's job, not this loader's, so
    nothing here refuses to load a missing file until it is actually asked for.
    """
    try:
        entries = os.listdir(ARP_SHADER_DIR)
    except OSError:
        return ()
    found = [entry[:-len(SHADER_SUFFIX)] for entry in entries
             if entry.startswith("arp") and entry.endswith(SHADER_SUFFIX)]
    return tuple(sorted(found))


def read_arp_file(name):
    # type: (object) -> str
    """One ``.wgsl`` file from ``ARP_SHADER_DIR``, ASCII checked and cached."""
    stem = _stem(name, "shader name")
    cached = _FILE_CACHE.get(stem)
    if cached is not None:
        return cached
    path = os.path.join(ARP_SHADER_DIR, "%s%s" % (stem, SHADER_SUFFIX))
    if not os.path.isfile(path):
        raise ShaderSourceError("arp shader source missing: %s" % path)
    with open(path, "rb") as handle:
        raw = handle.read()
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ShaderSourceError("arp shader %s is not pure ASCII at byte %d"
                                % (stem, int(exc.start))) from exc
    _FILE_CACHE[stem] = text
    return text


# ---------------------------------------------------------------------------
# Library discipline
# ---------------------------------------------------------------------------


def _without_comments(text):
    # type: (str) -> str
    """``text`` with every comment removed and its line structure kept.

    Line structure matters because a directive sits on its own line in every WGSL file
    this repository ships, and ``declaration_lines`` asks whether a line *begins* with one.
    """
    out = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "/" and index + 1 < length:
            follower = text[index + 1]
            if follower == "/":
                end = text.find("\n", index)
                if end < 0:
                    break
                out.append(" ")
                index = end
                continue
            if follower == "*":
                end = text.find("*/", index + 2)
                stop = length if end < 0 else end + 2
                for chunk in text[index:stop]:
                    if chunk == "\n":
                        out.append("\n")
                out.append(" ")
                index = stop
                continue
        out.append(char)
        index += 1
    return "".join(out)


def declaration_lines(text):
    # type: (str) -> list
    """The ``@`` directive lines in ``text`` that are real declarations, not comments.

    Section 14 lets a library file mention ``@group(0) @binding(4)`` in a header comment
    -- the pinned list test requires an ``@`` byte in every ARP file -- so a plain
    substring search cannot tell a declaration from that note.  Comments are removed
    first, which is the whole trick; a literal ``"@group"`` inside a WGSL string would
    still count, and no shader in this repository has one.
    """
    found = []  # type: List[str]
    for line in _without_comments(text).splitlines():
        body = line.strip()
        if body.startswith("@"):
            found.append(body)
    return found


def binding_lines(text):
    # type: (str) -> list
    """The declaration lines in ``text`` that name a bind slot or an entry point."""
    return [line for line in declaration_lines(text)
            if line.startswith(BINDING_DIRECTIVES) or line.startswith(ENTRY_DIRECTIVES)]


def check_library_text(name, text):
    # type: (object, str) -> None
    """Refuse an included file that declares a bind slot or an entry point.

    That is the section 14 rule for ``arp_lib_*.wgsl``, enforced where it still costs
    nothing: an included file with ``@group`` in it produces a duplicate declaration in
    whichever two passes first pull it together, and the compile error names the
    concatenation, not the file.
    """
    bad = binding_lines(text)
    if bad:
        raise ShaderSourceError("arp include %s declares %s, so it is an entry file and "
                                "cannot be included (%d such lines)"
                                % (_stem(name, "include name"),
                                   _one_line(bad[0][:64]), len(bad)))


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _include_tuple(includes):
    # type: (object) -> tuple
    """``includes`` as validated stems, refusing a repeat and refusing the ABI."""
    if includes is None:
        return ()
    if isinstance(includes, str):
        raise ShaderSourceError("arp includes wants a sequence of names, got the string %s"
                                % _one_line(includes))
    names = []  # type: List[str]
    for item in includes:
        stem = _stem(item, "include name")
        if stem == ABI_SHADER:
            raise ShaderSourceError("arp include %s is always first; do not list it"
                                    % stem)
        if stem in names:
            raise ShaderSourceError("arp include %s is listed twice" % stem)
        names.append(stem)
    return tuple(names)


def read_arp_source(name, includes=()):
    # type: (object, object) -> str
    """The assembled WGSL for one ARP pass: ABI, includes, body.

    The body is never an include of itself, and the result is checked as a whole so an
    in-memory ``common`` swap that carries a non ASCII fragment is caught here rather
    than by the driver.

    ``read_arp_source("arp_abi")`` is the one case where body and ABI are the same file:
    compiling the ABI alone is how a test proves the structs and helpers are valid WGSL,
    so it returns the file instead of prefixing a second copy, which would redefine
    every ``const`` and ``struct`` in it.
    """
    stem = _stem(name, "shader name")
    chain = _include_tuple(includes)
    if stem in chain:
        raise ShaderSourceError("arp shader %s includes itself" % stem)
    key = (stem, chain)
    cached = _SOURCE_CACHE.get(key)
    if cached is not None:
        return cached
    parts = [] if stem == ABI_SHADER else [read_arp_file(ABI_SHADER)]
    for item in chain:
        text = read_arp_file(item)
        check_library_text(item, text)
        parts.append(text)
    parts.append(read_arp_file(stem))
    source = "\n".join(parts)
    try:
        source.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ShaderSourceError("assembled arp shader %s is not pure ASCII at character %d"
                                % (stem, int(exc.start))) from exc
    _SOURCE_CACHE[key] = source
    return source


def _module_label(stem):
    # type: (str) -> str
    """The wgpu label for one ARP module: ``atree-arp-shade`` for ``arp_shade``.

    ``renderer._module`` labels its modules ``atree-<name>``, and the suites that
    count device objects match on a full label rather than a prefix, so an ARP module
    keeps the same shape and stays distinguishable from the shipped pipeline's.  The
    file's own ``arp_`` is dropped because the label already says it.
    """
    return "atree-arp-%s" % (stem[4:] if stem.startswith("arp_") else stem)


def module_for(device, name, includes=()):
    # type: (Any, object, object) -> Any
    """The compiled ``wgpu`` shader module for one ARP pass, cached per device.

    ``device`` is anything with ``create_shader_module``; the cache remembers which
    device a module was built for and rebuilds when the caller hands over a different
    one, so a second device in the same process never receives a foreign module.
    """
    stem = _stem(name, "shader name")
    chain = _include_tuple(includes)
    if stem in chain:
        raise ShaderSourceError("arp shader %s includes itself" % stem)
    source = read_arp_source(stem, chain)
    key = (stem, chain)
    held = _MODULE_CACHE.get(key)
    if held is not None and held[0] is device:
        return held[1]
    try:
        module = device.create_shader_module(label=_module_label(stem), code=source)
    except Exception as exc:  # noqa: BLE001 - the driver raises its own type
        raise ShaderCompileError("arp shader module %s" % stem, str(exc)) from exc
    _MODULE_CACHE[key] = (device, module)
    return module


def clear_cache():
    # type: () -> None
    """Forget every read file, assembled source and compiled module."""
    _FILE_CACHE.clear()
    _SOURCE_CACHE.clear()
    _MODULE_CACHE.clear()


def cache_stats():
    # type: () -> dict
    """How much each cache holds, for a test that wants the reuse proved."""
    return {"files": len(_FILE_CACHE), "sources": len(_SOURCE_CACHE),
            "modules": len(_MODULE_CACHE)}
