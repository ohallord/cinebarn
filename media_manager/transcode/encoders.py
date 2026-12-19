"""
Encoder profiles for the H.265 worker: NVENC (default), Intel QSV, VAAPI
(Intel/AMD on Linux) and software x265.

Each profile knows its ffmpeg codec, how to build the input/filter/encoder
arguments, and how to run a tiny real test encode so the worker only claims
jobs on hardware that actually works. Pure and DB-free: this package must not import DB or web code.

Quality mapping (APPROXIMATE - no claim of equal quality or equal file size).
The stored per-resolution quality value ("cq", tuned on NVENC) is passed through
to each encoder's closest constant-quality control:

    nvenc     -rc vbr -cq N          (unchanged)
    qsv       -global_quality N      (ICQ; clamped 1..51)
    vaapi     -rc_mode CQP -qp N     (clamped 1..51)
    software  -crf N                 (x265 CRF)

The scales are similar but not identical, and each encoder spends bits
differently, so expect different sizes for the same N. The savings sample
check in the worker measures the real result for whichever encoder runs.
"""
import glob
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_VAAPI_DEVICE = "/dev/dri/renderD128"
AUTO_ORDER = ("nvenc", "qsv", "vaapi")  # software is never part of auto: it is very slow
ALIASES = {"hevc_nvenc": "nvenc", "libx265": "software", "x265": "software",
           "hevc_qsv": "qsv", "hevc_vaapi": "vaapi"}
PROBE_TIMEOUT = 20      # per ffmpeg call
PROBE_BUDGET = 90       # per select(): all probes together
FAIL_THRESHOLD = 3      # consecutive failed probes of the chosen encoder before it is given up


def _profile_name(plan: Dict[str, Any]) -> str:
    return "main10" if plan.get("ten_bit", True) else "main"


def quality_value(name: str, cq: Any) -> int:
    """The stored quality value expressed in this encoder's scale (see module docstring)."""
    value = int(cq)
    if name in ("qsv", "vaapi"):
        return max(1, min(51, value))
    return value


def _sw_steps(plan: Dict[str, Any]) -> List[str]:
    steps = []
    if plan.get("deinterlace"):
        steps.append("bwdif=mode=send_frame")
    width = plan.get("scale_width")
    if width:
        steps.append(f"scale={width}:-2:flags=lanczos")
    return steps


def _maxrate(plan: Dict[str, Any]) -> List[str]:
    max_bps = plan.get("max_video_bps")
    if max_bps:  # never let the encode exceed the source video's bitrate
        return ["-maxrate", str(int(max_bps)), "-bufsize", str(int(max_bps) * 2)]
    return []


@dataclass(frozen=True)
class EncoderProfile:
    """
    name: nvenc | qsv | vaapi | software. NVENC and software x265 args stay in
    ffmpeg_args (byte-for-byte unchanged); qsv/vaapi are built here.
    """
    name: str
    codec: str
    label: str
    hw_decode: bool = False  # the plan's hardware-decodable sources may stay on the device

    def input_args(self, hw_frames: bool, device: str) -> List[str]:
        if self.name == "qsv":
            if hw_frames:
                return ["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"]
            return ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
        if self.name == "vaapi":
            if hw_frames:
                return ["-hwaccel", "vaapi", "-hwaccel_device", device, "-hwaccel_output_format", "vaapi"]
            return ["-vaapi_device", device]
        return []

    def video_filter(self, plan: Dict[str, Any], hw_frames: bool) -> str:
        ten_bit = plan.get("ten_bit", True)
        width = plan.get("scale_width")
        if self.name == "qsv":
            fmt = "p010le" if ten_bit else "nv12"
            if hw_frames:
                opts = []
                if plan.get("deinterlace"):
                    opts.append("deinterlace=2")
                if width:
                    opts.append(f"w={width}:h=-2")
                opts.append(f"format={fmt}")
                return "vpp_qsv=" + ":".join(opts)
            return ",".join(_sw_steps(plan) + [f"format={fmt}", "hwupload=extra_hw_frames=64"])
        fmt = "p010" if ten_bit else "nv12"  # vaapi
        if hw_frames:
            steps = []
            if plan.get("deinterlace"):
                steps.append("deinterlace_vaapi=rate=frame")
            steps.append(f"scale_vaapi=w={width}:h=-2:format={fmt}" if width else f"scale_vaapi=format={fmt}")
            return ",".join(steps)
        return ",".join(_sw_steps(plan) + ["format=" + ("p010le" if ten_bit else "nv12"), "hwupload"])

    def encoder_args(self, plan: Dict[str, Any]) -> List[str]:
        profile = _profile_name(plan)
        q = quality_value(self.name, plan["cq"])
        if self.name == "qsv":
            return (["-c:v", "hevc_qsv", "-preset", "slow", "-global_quality", str(q)]
                    + _maxrate(plan) + ["-profile:v", profile])
        return ["-c:v", "hevc_vaapi", "-rc_mode", "CQP", "-qp", str(q), "-profile:v", profile]

    def probe_args(self, ffmpeg: str, device: str) -> List[str]:
        """A short synthetic encode through this profile (no media files are touched)."""
        src = ["-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=10"]
        head = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error"]
        out = ["-frames:v", "5", "-f", "null", "-"]
        if self.name == "qsv":
            return (head + ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"] + src
                    + ["-vf", "format=nv12,hwupload=extra_hw_frames=64", "-c:v", "hevc_qsv"] + out)
        if self.name == "vaapi":
            return (head + ["-vaapi_device", device] + src
                    + ["-vf", "format=nv12,hwupload", "-c:v", "hevc_vaapi"] + out)
        return head + src + ["-pix_fmt", "yuv420p", "-c:v", self.codec] + out


PROFILES: Dict[str, EncoderProfile] = {
    "nvenc": EncoderProfile("nvenc", "hevc_nvenc", "NVIDIA NVENC", hw_decode=True),
    "qsv": EncoderProfile("qsv", "hevc_qsv", "Intel QSV", hw_decode=True),
    "vaapi": EncoderProfile("vaapi", "hevc_vaapi", "VAAPI", hw_decode=True),
    "software": EncoderProfile("software", "libx265", "Software x265"),
}


def resolve_name(value: Optional[str]) -> Optional[str]:
    """'auto' | profile name | legacy codec name -> canonical name; None if unknown."""
    key = (value or "auto").strip().lower() or "auto"
    key = ALIASES.get(key, key)
    return key if key == "auto" or key in PROFILES else None


def profile_for(value: Optional[str]) -> EncoderProfile:
    """The profile a config value names; 'auto' (not yet probed) assumes NVENC, the long-standing default."""
    name = resolve_name(value)
    return PROFILES.get(name or "", PROFILES["nvenc"])


@dataclass
class Selection:
    profile: Optional[EncoderProfile]
    reason: str = ""  # why nothing was chosen (empty when a profile was)
    results: Dict[str, Tuple[bool, str]] = field(default_factory=dict)
    wait: bool = False  # hold (do not downgrade): NVIDIA host, or the encoder was named explicitly


class EncoderDetector:
    """Probes encoders (listed by ffmpeg + a real tiny encode) and caches the verdicts."""

    def __init__(self, ffmpeg: str = "ffmpeg", vaapi_device: str = DEFAULT_VAAPI_DEVICE,
                 run: Callable = subprocess.run, clock: Callable[[], float] = time.monotonic,
                 ok_ttl: float = 600, fail_ttl: float = 60, fail_threshold: int = FAIL_THRESHOLD,
                 budget: float = PROBE_BUDGET, nvidia_smi: str = "nvidia-smi",
                 nvidia_check: Optional[Callable[[], bool]] = None):
        self.ffmpeg = ffmpeg
        self.vaapi_device = vaapi_device
        self.run = run
        self.clock = clock
        self.ok_ttl = ok_ttl
        self.fail_ttl = fail_ttl
        self.fail_threshold = fail_threshold
        self.budget = budget
        self.nvidia_smi = nvidia_smi
        self._nvidia_check = nvidia_check
        self._cache: Dict[str, Tuple[float, bool, str]] = {}
        self._fails: Dict[str, int] = {}          # consecutive failed (fresh) probes per encoder
        self._current: Dict[str, str] = {}        # requested -> encoder in use (sticky)
        self._announced: Dict[str, Tuple[Optional[str], str]] = {}
        self._deadline = float("inf")

    def invalidate(self) -> None:
        self._cache.clear()

    def nvidia_present(self) -> bool:
        """An NVIDIA GPU is on this host (nvidia-smi installed or /dev/nvidia* exists)."""
        if self._nvidia_check is not None:
            return bool(self._nvidia_check())
        return bool(shutil.which(self.nvidia_smi) or glob.glob("/dev/nvidia*"))

    def _run(self, cmd: List[str]):
        remaining = self._deadline - self.clock()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(cmd, 0, output=None, stderr=b"probe time budget exhausted")
        return self.run(cmd, capture_output=True, text=True, timeout=max(1.0, min(PROBE_TIMEOUT, remaining)))

    def _list_encoders(self) -> Tuple[Optional[str], str]:
        try:
            res = self._run([self.ffmpeg, "-hide_banner", "-encoders"])
        except subprocess.TimeoutExpired as e:
            return None, f"probe time budget exhausted or ffmpeg timed out ({e})"
        except OSError as e:
            return None, f"could not run ffmpeg ({self.ffmpeg}): {e}"
        if res.returncode != 0:
            return None, f"ffmpeg -encoders exited {res.returncode}"
        return res.stdout or "", ""

    def check(self, name: str) -> Tuple[bool, str]:
        """(works, why-not). Cached: successes for ok_ttl seconds, failures for fail_ttl."""
        now = self.clock()
        hit = self._cache.get(name)
        if hit and now - hit[0] < (self.ok_ttl if hit[1] else self.fail_ttl):
            return hit[1], hit[2]
        ok, why = self._probe(PROFILES[name])
        self._cache[name] = (now, ok, why)
        self._fails[name] = 0 if ok else self._fails.get(name, 0) + 1
        logger.info(f"[TRANSCODE_WORKER] Encoder {name} ({PROFILES[name].codec}): "
                    + ("works" if ok else f"unavailable - {why}"))
        return ok, why

    def _probe(self, profile: EncoderProfile) -> Tuple[bool, str]:
        listing, err = self._list_encoders()
        if listing is None:
            return False, err
        if profile.codec not in listing.split():
            return False, f"{profile.codec} is not available in this ffmpeg build"
        try:
            res = self._run(profile.probe_args(self.ffmpeg, self.vaapi_device))
        except subprocess.TimeoutExpired as e:
            return False, f"probe time budget exhausted or test encode timed out ({e})"
        except OSError as e:
            return False, f"test encode did not run: {e}"
        if res.returncode != 0:
            lines = (res.stderr or "").strip().splitlines()
            return False, f"test encode failed: {lines[-1].strip() if lines else f'exit {res.returncode}'}"
        return True, ""

    def select(self, requested: Optional[str] = "auto") -> Selection:
        name = resolve_name(requested)
        if name is None:
            return Selection(None, f"Unknown TRANSCODE_ENCODER '{requested}' "
                                   "(use auto, nvenc, qsv, vaapi or software)")
        self._deadline = self.clock() + self.budget
        sel = self._select(name)
        self._announce(name, sel)
        return sel

    def _announce(self, name: str, sel: Selection) -> None:
        state = (sel.profile.name if sel.profile else None, sel.reason)
        if self._announced.get(name) == state:
            return
        self._announced[name] = state
        if sel.profile:
            logger.warning(f"[TRANSCODE_WORKER] Encoder selected: {sel.profile.name} ({sel.profile.codec})")
        else:
            logger.warning(f"[TRANSCODE_WORKER] No encoder in use: {sel.reason}")

    def _select(self, name: str) -> Selection:
        # Auto on an NVIDIA host means "NVENC or wait": a busy session limit or a driver mismatch is a
        # pause, never a silent downgrade. Naming another encoder is the way to opt out.
        nvidia = name == "auto" and self.nvidia_present()
        current = self._current.get(name)
        if current:
            ok, why = self.check(current)
            fails = self._fails.get(current, 0)
            if ok or fails < self.fail_threshold:
                if not ok:
                    logger.warning(f"[TRANSCODE_WORKER] Encoder {current} probe failed ({fails}/"
                                   f"{self.fail_threshold}), keeping it: {why}")
                return Selection(PROFILES[current], "", {current: (ok, why)})
            if nvidia or name != "auto":
                return Selection(None, f"Encoder {current} failed {fails} probes in a row: {why}",
                                 {current: (ok, why)}, wait=True)
            del self._current[name]  # a non-NVIDIA auto host re-evaluates the whole chain
        candidates = ("nvenc",) if nvidia else (AUTO_ORDER if name == "auto" else (name,))
        results: Dict[str, Tuple[bool, str]] = {}
        for candidate in candidates:
            results[candidate] = self.check(candidate)
            if results[candidate][0]:
                self._current[name] = candidate
                return Selection(PROFILES[candidate], "", results)
        if nvidia:
            return Selection(None, f"NVIDIA GPU present but NVENC is unusable ({results['nvenc'][1]}); waiting "
                                   "rather than switching encoder. To use another encoder set TRANSCODE_ENCODER="
                                   "qsv, vaapi or software", results, wait=True)
        if name == "auto":
            detail = "; ".join(f"{n}: {results[n][1]}" for n in candidates)
            return Selection(None, f"No working hardware encoder ({detail}). Software x265 is only used when "
                                   "TRANSCODE_ENCODER=software", results)
        why = results[name][1]
        word = "not available" if "not available" in why else "unusable"
        return Selection(None, f"Encoder {name} requested but {word}: {why}", results, wait=True)
