"""
jambot-parakeet — shared on-box speech-to-text for the JamBot fleet.

  POST /transcribe   multipart 'audio'  -> {"text": ..., "duration_s": ..., "rtf": ..., "by": ...}
  GET  /health                          -> {"ok": true, "model": ..., "loaded": bool, "remotes": [...]}

With PARAKEET_REMOTES set, /transcribe asks those addresses first and
does the local work only if none answers well; otherwise it is local.

NVIDIA Parakeet TDT 0.6B v3 (INT8 ONNX) via onnx-asr. CPU-only by design — this
box has no GPU. No API key, no per-call cost, and a clip never leaves our own
computers (the remotes are ours, on the private network).

MODEL LICENCE: CC-BY-4.0. Commercial use is allowed WITH ATTRIBUTION.
See ATTRIBUTION.md beside this file.
"""
import array
import asyncio
import ctypes
import gc
import http.client
import json
import logging
import operator
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import urllib.parse
import wave

from fastapi import FastAPI, File, HTTPException, UploadFile

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [parakeet] %(message)s")
logger = logging.getLogger(__name__)

MODEL_ID = os.getenv("PARAKEET_MODEL", "istupakov/parakeet-tdt-0.6b-v3-onnx")
MAX_BYTES = int(os.getenv("PARAKEET_MAX_BYTES", str(60 * 1024 * 1024)))
# Long recordings are cut into pieces of at most CHUNK_S seconds before
# recognition: the model's memory grows with the square of the length, so
# one 150 s file needed about 6 GB. 0 = never cut.
try:
    CHUNK_S = int(os.getenv("PARAKEET_CHUNK_S", "60"))
except ValueError:
    try:
        CHUNK_S = float(os.getenv("PARAKEET_CHUNK_S", "60"))
    except ValueError:
        CHUNK_S = 60
CHUNK_SEARCH_S = 10.0   # look for a quiet cut in the last this many seconds
CHUNK_WINDOW_S = 0.2    # loudness is measured in windows of this length

# REMOTE TRANSCRIPTION — ask another computer running this same service first.
# PARAKEET_REMOTES is a comma-separated list of base addresses, e.g.
# "http://10.0.0.5:8770,http://10.0.0.6:8770". Empty, missing, or only
# commas/whitespace (e.g. " , ") means no remotes: transcribe() behaves
# exactly as before, locally. The list is re-read from the environment on
# each request (falling back to the value parsed at import time), so a
# changed environment is picked up without a reload of this module.
def _parse_remotes(value=None):
    """Split a PARAKEET_REMOTES value into addresses, dropping empties."""
    if value is None:
        value = os.getenv("PARAKEET_REMOTES", "")
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


REMOTES = _parse_remotes()
REMOTE_CONNECT_TIMEOUT_S = 3.0   # seconds to connect to a remote
REMOTE_COOLDOWN_S = 60.0         # leave out a remote that failed to connect or did not answer in time


def _parse_remote_timeout(value=None):
    """PARAKEET_REMOTE_TIMEOUT_S, seconds to wait for the answer (default 120)."""
    if value is None:
        value = os.getenv("PARAKEET_REMOTE_TIMEOUT_S", "120")
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 120.0
    return parsed if parsed > 0 else 120.0


REMOTE_TIMEOUT_S = _parse_remote_timeout()


def _get_remotes():
    """Current remote addresses, as parsed from the environment if it is set."""
    if "PARAKEET_REMOTES" in os.environ:
        return _parse_remotes()
    return list(REMOTES)


def _get_remote_timeout():
    if "PARAKEET_REMOTE_TIMEOUT_S" in os.environ:
        return _parse_remote_timeout()
    return REMOTE_TIMEOUT_S

# IDLE UNLOAD — why this exists (2026-07-25 incident).
# This service is used occasionally but held the ONNX model resident 24/7:
# 2,258 MB RSS + 2,052 MB swap = 4.3 GB, the single largest memory AND swap
# consumer on a 30 GB box that was already full. It pushed the host into
# sustained swapping (21/24 GB swap used, vmstat si/so non-zero), which made
# EVERYTHING slow at once — the desktop stream stuttered, agents crawled — while
# every component still passed its health check. Holding 4.3 GB permanently for a
# service that is idle at 0.14% CPU is the wrong trade.
#
# So: unload the model after IDLE_UNLOAD_S with no traffic and let the next
# caller pay a few seconds to reload it. Set IDLE_UNLOAD_S=0 to disable.
IDLE_UNLOAD_S = int(os.getenv("PARAKEET_IDLE_UNLOAD_S", "900"))   # 15 min
REAP_EVERY_S = int(os.getenv("PARAKEET_REAP_EVERY_S", "60"))
WARM_ON_START = os.getenv("PARAKEET_WARM_ON_START", "1") not in ("0", "false", "no")

app = FastAPI(title="jambot-parakeet")
_model = None
_model_lock = threading.Lock()      # guards load/unload
_inflight = 0                       # transcriptions currently using the model
_inflight_lock = threading.Lock()
_last_used = time.time()

# Remote state: an address that failed to connect is left out until
# _remote_down_until[address] (a time.time() expiry). _remote_succeeded holds
# addresses that have once returned a good answer. /health derives "ok" from
# these two alone and never asks a remote itself.
_remote_down_until = {}
_remote_succeeded = set()
_remote_state_lock = threading.RLock()


def _remote_is_down(address, now=None):
    if now is None:
        now = time.time()
    with _remote_state_lock:
        expiry = _remote_down_until.get(address)
        return expiry is not None and now < expiry


def _remote_mark_down(address, now=None):
    if now is None:
        now = time.time()
    with _remote_state_lock:
        _remote_down_until[address] = now + REMOTE_COOLDOWN_S


def _remote_mark_ok(address):
    with _remote_state_lock:
        _remote_down_until.pop(address, None)
        _remote_succeeded.add(address)


def _remote_ok_state(address, now=None):
    """True if a good answer was once seen, False if left out right now,
    None if not asked yet (or asked but never good and not left out)."""
    if _remote_is_down(address, now=now):
        return False
    with _remote_state_lock:
        return True if address in _remote_succeeded else None


class _RemoteFailure(Exception):
    """A remote attempt failed. ``kind`` is a short fault label only
    ("connect", "connection", "timeout", "http_status", "bad_json",
    "bad_address", "error"); it is what gets logged, never audio or text."""

    def __init__(self, kind, status=None):
        super().__init__(kind)
        self.kind = kind
        self.status = status


def _escape_filename(filename):
    """Make a file name safe inside a quoted multipart header value.

    Backslashes and quote marks are backslash-escaped; CR/LF cannot appear
    in a header line at all, so they become "_" instead of breaking the body.
    """
    if not filename:
        filename = "audio"
    return (filename.replace("\\", "\\\\").replace('"', '\\"')
            .replace("\r", "_").replace("\n", "_"))


def _build_multipart(raw, filename, boundary=None):
    """Return (body_bytes, content_type) for one multipart field 'audio'."""
    if boundary is None:
        boundary = uuid.uuid4().hex
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="audio"; '
        f'filename="{_escape_filename(filename)}"\r\n'
        f"Content-Type: application/octet-stream\r\n"
        f"\r\n"
    ).encode("utf-8")
    body = header + raw + f"\r\n--{boundary}--\r\n".encode("ascii")
    return body, f"multipart/form-data; boundary={boundary}"


def _post_remote(address, raw, filename, timeout_s=None,
                 connect_timeout_s=REMOTE_CONNECT_TIMEOUT_S):
    """Blocking multipart POST of ``raw``/``filename`` to <address>/transcribe.

    This is the one sending function; transcribe() calls it via
    asyncio.to_thread so the event loop is not blocked, and tests replace
    this function outright (no sockets needed there). Returns the parsed
    JSON body (any JSON value — transcribe() checks for a string ``text``).
    Raises _RemoteFailure for connect / timeout / non-200 / bad-JSON faults.

    The connection is opened with a 3 second connect timeout, then the
    socket timeout is switched to ``timeout_s`` (PARAKEET_REMOTE_TIMEOUT_S,
    default 120) for the answer.
    """
    if timeout_s is None:
        timeout_s = _get_remote_timeout()
    try:
        parsed = urllib.parse.urlparse(address)
        scheme, host, port = parsed.scheme.lower(), parsed.hostname, parsed.port
    except ValueError:      # a port that is no number or out of range, a broken [::1]
        raise _RemoteFailure("bad_address")
    if not host or scheme not in ("http", "https") or port == 0:
        raise _RemoteFailure("bad_address")
    port = port or (443 if scheme == "https" else 80)
    # direct=1: the other computer does the work itself and passes nothing on
    path = parsed.path.rstrip("/") + "/transcribe?direct=1"
    conn_class = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = conn_class(host, port, timeout=connect_timeout_s)
    try:
        try:
            conn.connect()
        except (TimeoutError, socket.timeout):
            # A connect timeout is a failure to connect: leave it out.
            raise _RemoteFailure("connect")
        except (ConnectionError, OSError):
            raise _RemoteFailure("connect")
        if getattr(conn, "sock", None) is not None:
            try:
                conn.sock.settimeout(timeout_s)
            except Exception:
                pass
        body, content_type = _build_multipart(raw, filename)
        try:
            conn.request("POST", path, body=body,
                         headers={"Content-Type": content_type})
            response = conn.getresponse()
            status = response.status
            payload = response.read()
        except (TimeoutError, socket.timeout):
            raise _RemoteFailure("timeout")
        except (ConnectionError, OSError, http.client.HTTPException):   # the last one: an answer that is no HTTP, or cut off
            raise _RemoteFailure("connection")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if status != 200:
        raise _RemoteFailure("http_status", status=status)
    try:
        return json.loads(payload.decode("utf-8"))
    except Exception:
        raise _RemoteFailure("bad_json")



def get_model():
    """Load once, lazily. The weights are baked into the image at build time, so
    this is a local read (~seconds), not a download."""
    global _model, _last_used
    _last_used = time.time()
    with _model_lock:
        if _model is None:
            import onnx_asr
            t0 = time.time()
            logger.info("loading %s ...", MODEL_ID)
            _model = onnx_asr.load_model(MODEL_ID)
            logger.info("model ready in %.1fs", time.time() - t0)
        return _model


def _unload_if_idle():
    """Drop the model if nothing has used it for IDLE_UNLOAD_S.

    Refuses while any transcription is in flight — freeing a model mid-recognize
    would crash the request that is using it. The in-flight counter is what makes
    this safe; an idle TIMER alone is not, because a long transcription can span
    several reap ticks without updating _last_used until it finishes.
    """
    global _model
    if _model is None or IDLE_UNLOAD_S <= 0:
        return
    with _inflight_lock:
        if _inflight > 0:
            return
    idle = time.time() - _last_used
    if idle < IDLE_UNLOAD_S:
        return
    with _model_lock:
        if _model is None:
            return
        # Re-check under the lock — a request may have arrived since the check above.
        with _inflight_lock:
            if _inflight > 0:
                return
        _model = None
        gc.collect()
        # gc.collect() frees the Python objects but glibc keeps the ONNX/arena heap mapped, so ~2 GB stayed
        # resident (then swapped) for days after an unload. Hand freed arena pages back to the OS.
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            logger.debug("malloc_trim unavailable", exc_info=True)
    logger.info("model unloaded after %.0fs idle — memory released, next request reloads", idle)


@app.on_event("startup")
async def _startup():
    if WARM_ON_START:
        # Warm in a worker thread so it cannot block the event loop (and the
        # health endpoint) during the multi-second load.
        def _warm():
            try:
                get_model()
            except Exception as e:  # never crash the container over a warm failure
                logger.error("startup warm failed (will retry on first request): %s", e)
        threading.Thread(target=_warm, daemon=True).start()

    async def _reaper():
        while True:
            await asyncio.sleep(REAP_EVERY_S)
            try:
                await asyncio.to_thread(_unload_if_idle)
            except Exception:
                logger.exception("idle reaper tick failed")   # never kill the loop
    if IDLE_UNLOAD_S > 0:
        asyncio.create_task(_reaper())
        logger.info("idle-unload armed: %ss idle -> release model (~2GB)", IDLE_UNLOAD_S)


@app.get("/health")
def health():
    """`loaded:false` is NORMAL here — it means the model was released after idle,
    not that the service is broken. `ok` is the liveness signal; a caller that
    treats loaded:false as "down" would be reading a memory optimisation as an
    outage."""
    # Remotes are reported from local state only: asking nobody here keeps
    # /health fast even when a remote is down.
    return {
        "ok": True,
        "model": MODEL_ID,
        "loaded": _model is not None,
        "idle_unload_s": IDLE_UNLOAD_S,
        "idle_s": round(time.time() - _last_used, 1),
        "remotes": [
            {"address": address, "url": address, "ok": _remote_ok_state(address)}
            for address in _get_remotes()
        ],
    }


def _to_wav16k(src: str, dst: str) -> bool:
    """Normalise anything ffmpeg understands to 16 kHz mono PCM.

    Browsers send webm/opus; phones send m4a; the recorder may send wav already.
    Parakeet wants 16 kHz mono, so normalise rather than trusting the caller.
    """
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", src, "-ar", "16000", "-ac", "1", "-f", "wav", dst],
        capture_output=True, timeout=120,
    )
    if r.returncode != 0:
        logger.warning("ffmpeg failed: %s", r.stderr.decode()[:300])
        return False
    return True


def cut_points(energies, chunk_s=CHUNK_S, search_s=CHUNK_SEARCH_S,
               window_s=CHUNK_WINDOW_S, sample_rate=16000, total_samples=None):
    """Sample offsets at which to cut, given per-window loudness.

    ``energies`` holds one energy (sum of squared samples) per ``window_s``
    seconds, in order from the start of the recording. For each piece whose
    nominal end (start + ``chunk_s``) is not the end of the recording, the
    cut is the end of the quietest complete window in the last ``search_s``
    seconds of the piece; ties go to the latest such window. If every
    window in that search range is equally loud, the cut is the nominal
    end of the piece. Returns offsets excluding 0 and the total length,
    so no sample is lost or read twice. Pure: no FastAPI, no model.
    """
    if not chunk_s or chunk_s <= 0 or not energies:
        return []
    window_samples = int(round(window_s * sample_rate))
    chunk_samples = int(round(chunk_s * sample_rate))
    search_samples = int(round(search_s * sample_rate))
    if window_samples <= 0 or chunk_samples <= 0:
        return []
    if total_samples is None:
        total_samples = len(energies) * window_samples
    if total_samples <= chunk_samples:
        return []
    points = []
    start = 0
    while start + chunk_samples < total_samples:
        nominal_end = start + chunk_samples
        search_start = max(start, nominal_end - search_samples)
        # First window starting at/after search_start, last window ending
        # at/before nominal_end (complete windows only).
        first_window = (search_start + window_samples - 1) // window_samples
        last_window = nominal_end // window_samples - 1
        if last_window < first_window or first_window >= len(energies):
            cut = nominal_end
        else:
            last_window = min(last_window, len(energies) - 1)
            if all(e == energies[first_window]
                   for e in energies[first_window:last_window + 1]):
                cut = nominal_end
            else:
                best_idx = first_window
                best_energy = energies[best_idx]
                for idx in range(first_window + 1, last_window + 1):
                    if energies[idx] <= best_energy:  # <= : latest wins ties
                        best_energy = energies[idx]
                        best_idx = idx
                cut = (best_idx + 1) * window_samples
                if cut <= start or cut > nominal_end:
                    cut = nominal_end
        if cut <= start:
            cut = nominal_end
        points.append(cut)
        start = cut
    return points


def _window_energies(wf, window_samples):
    """Stream a wave file object, returning one energy per window.

    Reads one window at a time instead of loading the whole recording
    into memory.
    """
    energies = []
    while True:
        raw = wf.readframes(window_samples)
        if not raw:
            break
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder != "little":
            samples.byteswap()
        energies.append(sum(map(operator.mul, samples, samples)))
    return energies


def split_wav(path, folder, chunk_s=CHUNK_S):
    """Cut a 16 kHz mono 16-bit wav into pieces of at most ``chunk_s`` seconds.

    Returns a list of paths in order. Returns ``[path]`` untouched when
    ``chunk_s`` <= 0, when the file is not a 16 kHz mono 16-bit wav (e.g.
    the original upload when ffmpeg failed), or when it already fits in
    one piece. Pieces are written as ``chunk_000.wav`` etc. in ``folder``
    and together contain exactly the samples of the original, in order.
    Pure: no FastAPI, no model; stdlib ``wave``/``array`` only.
    """
    if not chunk_s or chunk_s <= 0:
        return [path]
    try:
        with wave.open(path, "rb") as wf:
            params = wf.getparams()
            if (params.sampwidth != 2 or params.nchannels != 1
                    or params.framerate != 16000):
                return [path]
            nframes = wf.getnframes()
            chunk_samples = int(round(chunk_s * params.framerate))
            if chunk_samples <= 0 or nframes <= chunk_samples:
                return [path]
            energies = _window_energies(
                wf, int(round(CHUNK_WINDOW_S * params.framerate)))
    except Exception:
        return [path]
    points = cut_points(energies, chunk_s=chunk_s, search_s=CHUNK_SEARCH_S,
                        window_s=CHUNK_WINDOW_S, sample_rate=params.framerate,
                        total_samples=nframes)
    if not points:
        return [path]
    if not folder:
        folder = os.path.dirname(os.path.abspath(path)) or "."
    try:
        os.makedirs(folder, exist_ok=True)
        boundaries = [0] + points + [nframes]
        out_paths = []
        with wave.open(path, "rb") as wf_in:
            for i in range(len(boundaries) - 1):
                remaining = boundaries[i + 1] - boundaries[i]
                out_path = os.path.join(folder, f"chunk_{i:03d}.wav")
                with wave.open(out_path, "wb") as wf_out:
                    wf_out.setparams((wf_in.getnchannels(), wf_in.getsampwidth(),
                                      wf_in.getframerate(), 0, "NONE",
                                      "not compressed"))
                    while remaining > 0:
                        raw = wf_in.readframes(min(remaining, 16000))
                        if not raw:
                            break
                        wf_out.writeframes(raw)
                        remaining -= len(raw) // wf_in.getsampwidth()
                out_paths.append(out_path)
    except Exception:
        for out_path in out_paths:
            try:
                os.remove(out_path)
            except OSError:
                pass
        return [path]
    return out_paths


@app.post("/transcribe")
async def transcribe(audio: UploadFile = File(...), direct: bool = False):
    raw = await audio.read()
    if not raw:
        raise HTTPException(status_code=400, detail="empty audio")
    if len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"audio exceeds {MAX_BYTES} bytes")

    # Remote first, one address after the other. The first good answer
    # (a JSON object whose "text" is a string) is returned with "by" set
    # to that address; no local model is loaded and no ffmpeg runs.
    # Anything else moves on to the next address, then to local work.
    # One warning per failed address: address and fault kind only,
    # never the audio or any text. An address left out after a connect
    # failure is skipped for REMOTE_COOLDOWN_S without a new attempt.
    # A clip that was passed on already (direct=1) is never passed on again:
    # a list that names this computer itself, or two that name each other,
    # would send it round in circles.
    for address in ([] if direct else _get_remotes()):
        if _remote_is_down(address):
            continue
        try:
            result = await asyncio.to_thread(_post_remote, address, raw, audio.filename)
        except _RemoteFailure as exc:
            # a computer that takes the clip and then hangs would cost every clip the full waiting time
            if exc.kind in ("connect", "connection", "timeout", "bad_address"):
                _remote_mark_down(address)
            if exc.status is not None:
                logger.warning("remote %s failed: %s (%s)", address, exc.kind, exc.status)
            else:
                logger.warning("remote %s failed: %s", address, exc.kind)
            continue
        except (TimeoutError, socket.timeout):
            _remote_mark_down(address)
            logger.warning("remote %s failed: timeout", address)
            continue
        except (ConnectionError, OSError):
            _remote_mark_down(address)
            logger.warning("remote %s failed: connect", address)
            continue
        except Exception:
            logger.warning("remote %s failed: error", address)
            continue
        if not isinstance(result, dict):
            logger.warning("remote %s failed: bad_response", address)
            continue
        if not isinstance(result.get("text"), str):
            logger.warning("remote %s failed: missing_text", address)
            continue
        _remote_mark_ok(address)
        out = dict(result)
        out["by"] = address
        return out

    tmpdir = tempfile.mkdtemp(prefix="parakeet-")
    try:
        src = os.path.join(tmpdir, "in" + (os.path.splitext(audio.filename or "")[1] or ".bin"))
        wav = os.path.join(tmpdir, "in16k.wav")
        with open(src, "wb") as f:
            f.write(raw)

        if not _to_wav16k(src, wav):
            # Fall back to the original bytes — some inputs are already correct
            # and ffmpeg's failure may be about metadata, not audio.
            wav = src

        # Cut long 16 kHz mono recordings into pieces first; split_wav
        # returns [wav] untouched for short files, non-wav fallbacks and
        # CHUNK_S <= 0, so those go exactly the way they did before.
        pieces = [wav]
        if CHUNK_S:
            try:
                pieces = split_wav(wav, tmpdir, CHUNK_S)
            except Exception:
                logger.exception("chunking failed, recognising whole file")
                pieces = [wav]

        global _inflight, _last_used
        t0 = time.time()
        # Mark in-flight BEFORE resolving the model so the idle reaper cannot free
        # it between get_model() returning and recognize() using it. One
        # increment covers all pieces, decremented once in finally below.
        with _inflight_lock:
            _inflight += 1
        try:
            model = get_model()
            texts = []
            for piece in pieces:
                texts.append(model.recognize(piece))
            text = " ".join(part for part in
                            ((t or "").strip() for t in texts) if part)
        except Exception as e:
            logger.exception("recognition failed")
            raise HTTPException(status_code=500, detail=f"recognition failed: {e}")
        finally:
            with _inflight_lock:
                _inflight -= 1
            # Stamp on COMPLETION too: a long transcription would otherwise let
            # _last_used age past the idle window while it was still running.
            _last_used = time.time()
        elapsed = time.time() - t0

        # Report real-time factor so callers can see it degrade under load
        # instead of guessing. rtf < 1 means faster than realtime.
        dur = None
        try:
            p = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", wav],
                capture_output=True, timeout=20,
            )
            dur = round(float(p.stdout.decode().strip()), 2)
        except Exception:
            # ffprobe may be absent; a 16 kHz wav carries its own duration.
            try:
                with wave.open(wav, "rb") as wf:
                    if wf.getframerate():
                        dur = round(wf.getnframes() / wf.getframerate(), 2)
            except Exception:
                pass

        out = {"text": (text or "").strip(), "elapsed_s": round(elapsed, 2)}
        if len(pieces) > 1:
            out["pieces"] = len(pieces)
        if dur:
            out["duration_s"] = dur
            out["rtf"] = round(elapsed / dur, 3) if dur > 0 else None
        out["by"] = "local"
        logger.info("transcribed %.1fs audio in %.2fs (rtf=%s)", dur or -1, elapsed, out.get("rtf"))
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
