"""
syncer.py
---------
Core engine for audio-video synchronization.

Provides the AudioVideoSyncer class, which can be driven by a CLI,
a GUI, or any other caller.  All progress and diagnostic messages are
emitted through Python's standard logging module (logger name: "syncer").

Call logger.setup_logging() once in your entry point before creating an
AudioVideoSyncer instance.  If you skip that call, a NullHandler is used
and nothing is printed (library-safe default).

Usage (programmatic):
    from logger import setup_logging
    from syncer import AudioVideoSyncer

    setup_logging()   # console + file, called once at startup

    syncer = AudioVideoSyncer()
    result = syncer.sync(
        video_path="recording.mp4",
        audio_path="master.wav",
        output_path="output.mp4",
        pre_roll_bars=2,
        bpm=120,
        beats_per_bar=4,
    )
    # result is a SyncResult dataclass

Dependencies:
    pip install librosa scipy soundfile numpy
    ffmpeg must be installed and on your PATH
"""

import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

# ── ffmpeg path resolution ────────────────────────────────────────────────────
# When running inside a PyInstaller bundle, sys._MEIPASS points to the
# temporary folder where bundled files are extracted.  We look there first
# so the bundled ffmpeg is used instead of (or when there is no) system one.
def _find_ffmpeg() -> str:
    """Return the path to ffmpeg, preferring a bundled copy if available."""
    return _find_ff_tool("ffmpeg")


def _find_ff_tool(name: str) -> str:
    """
    Locate ffmpeg or ffprobe, checking the PyInstaller bundle first.
    On macOS .app bundles, binaries land in Contents/Frameworks.
    On flat bundles (Linux/Windows), they land in sys._MEIPASS directly.
    """
    if getattr(sys, "frozen", False):
        meipass = sys._MEIPASS
        candidates = [
            os.path.join(meipass, name),
            os.path.normpath(os.path.join(meipass, "..", "Frameworks", name)),
        ]
        for path in candidates:
            if os.path.isfile(path):
                return path
    return name   # fall back to system PATH

FFMPEG_BIN = _find_ffmpeg()

# Obtain the shared logger.  A NullHandler is added so this module is
# safe to import without calling setup_logging() first.
log = logging.getLogger("syncer")
log.addHandler(logging.NullHandler())


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class SyncResult:
    """Returned by AudioVideoSyncer.sync() on success."""
    output_path: str
    offset_sec: float           # detected timing offset
    video_trim_start: float     # seconds trimmed from video start
    video_trim_end: float       # seconds at which video was cut
    master_start: float         # seconds into master where audio begins
    master_end: float           # seconds into master where audio ends
    actual_pre_roll: float      # pre-roll actually applied (may be < requested)
    final_duration: float       # output video duration in seconds
    warnings: list = field(default_factory=list)


# ── Custom exception ──────────────────────────────────────────────────────────

class SyncError(Exception):
    """Raised when synchronization fails for a known reason."""


# ── Main class ────────────────────────────────────────────────────────────────

class AudioVideoSyncer:
    """
    Synchronizes a mastered audio track with a recorded video.

    All status output is emitted via the "syncer" logger:
      INFO  — step headings and key results (shown on console by default)
      DEBUG — fine-grained detail and ffmpeg commands (file only by default)
    """

    ANALYSIS_SR  = 22050   # Hz — sufficient for cross-correlation accuracy
    CORR_CAP_SEC = 300     # 5-minute cap on cross-correlation window

    # ── Public API ────────────────────────────────────────────────────────────

    def sync(
        self,
        video_path: str,
        audio_path: str,
        output_path: str,
        pre_roll_bars: float = 0.0,
        bpm: Optional[float] = None,
        beats_per_bar: int = 4,
    ) -> SyncResult:
        """
        Run the full sync pipeline.

        Parameters
        ----------
        video_path      : path to recorded video file
        audio_path      : path to mastered audio file
        output_path     : destination for the synced output video
        pre_roll_bars   : bars of lead-in before beat 1 (0 = disabled)
        bpm             : song tempo — required when pre_roll_bars > 0
        beats_per_bar   : time-signature numerator (default 4)

        Returns
        -------
        SyncResult

        Raises
        ------
        SyncError   on any known failure (bad files, no overlap, ffmpeg error)
        """
        warnings = []

        # ── Validate inputs ───────────────────────────────────────────────
        self._validate_inputs(video_path, audio_path, pre_roll_bars, bpm)

        # ── Pre-roll in seconds ───────────────────────────────────────────
        if pre_roll_bars and pre_roll_bars > 0:
            pre_roll_sec = self.bars_to_seconds(pre_roll_bars, bpm, beats_per_bar)
            log.debug(
                "Pre-roll: %.4g bar(s) x %d/4 @ %.4g BPM = %.3fs lead-in before beat 1",
                pre_roll_bars, beats_per_bar, bpm, pre_roll_sec,
            )
        else:
            pre_roll_sec = 0.0

        SR = self.ANALYSIS_SR

        with tempfile.TemporaryDirectory() as tmpdir:

            # ── Step 1: extract audio ─────────────────────────────────────
            log.info("[1/5] Extracting audio tracks for analysis...")
            video_wav  = os.path.join(tmpdir, "video_audio.wav")
            master_wav = os.path.join(tmpdir, "master_audio.wav")

            self._extract_audio(video_path, video_wav, SR)
            self._convert_to_wav(audio_path, master_wav, SR)

            # ── Step 2: load & resample ───────────────────────────────────
            log.info("[2/5] Loading audio data...")
            master_data, master_sr = self._load_wav(master_wav)
            video_data,  video_sr  = self._load_wav(video_wav)

            if master_sr != SR:
                master_data = self._resample(master_data, master_sr, SR)
            if video_sr != SR:
                video_data = self._resample(video_data, video_sr, SR)

            master_duration = len(master_data) / SR
            video_duration  = len(video_data)  / SR
            log.info("  Master duration : %.2fs", master_duration)
            log.info("  Video duration  : %.2fs", video_duration)

            # ── Step 3: cross-correlate ───────────────────────────────────
            log.info("[3/5] Finding sync offset via cross-correlation...")
            offset_sec = self._find_offset(master_data, video_data, SR)

            direction = (
                "video starts after master begins"
                if offset_sec > 0
                else "video starts before master begins"
            )
            log.info("  Detected offset: %+.3fs  (%s)", offset_sec, direction)

            # ── Step 4: compute trim points ───────────────────────────────
            log.info("[4/5] Computing sync plan...")

            # video_frame_t  <->  master_time = offset_sec + t
            beat1_in_video   = -offset_sec
            video_trim_start = max(0.0, beat1_in_video - pre_roll_sec)
            video_trim_end   = min(video_duration, master_duration - offset_sec)

            actual_pre_roll = beat1_in_video - video_trim_start

            if pre_roll_sec > 0 and actual_pre_roll < pre_roll_sec - 0.001:
                shortfall = pre_roll_sec - actual_pre_roll
                msg = (
                    f"Only {actual_pre_roll:.3f}s of pre-roll available "
                    f"(requested {pre_roll_sec:.3f}s; "
                    f"video starts {shortfall:.3f}s too late)."
                )
                warnings.append(msg)
                log.warning(msg)

            master_start = max(0.0, offset_sec)
            master_end   = min(
                master_duration,
                master_start + (video_trim_end - video_trim_start) - actual_pre_roll,
            )
            final_duration = video_trim_end - video_trim_start

            if final_duration <= 0:
                raise SyncError(
                    "No overlapping region found between video and master audio. "
                    "Check that both files contain the same song."
                )

            log.info(
                "  Video trim   : %.3fs -> %.3fs  (%.3fs)",
                video_trim_start, video_trim_end, final_duration,
            )
            if pre_roll_sec > 0:
                log.info(
                    "  Pre-roll kept: %.3fs  (audio silent before beat 1)",
                    actual_pre_roll,
                )
            log.info("  Master clip  : %.3fs -> %.3fs", master_start, master_end)

            # ── Step 5: render ────────────────────────────────────────────
            log.info("[5/5] Rendering output: %s", output_path)
            self._render(
                video_path, audio_path, output_path,
                video_trim_start, video_trim_end,
                master_start, master_end,
                actual_pre_roll,
            )

        log.info("Done!  Output saved to: %s", output_path)
        log.info("  Final duration: ~%.2fs", final_duration)

        return SyncResult(
            output_path=output_path,
            offset_sec=offset_sec,
            video_trim_start=video_trim_start,
            video_trim_end=video_trim_end,
            master_start=master_start,
            master_end=master_end,
            actual_pre_roll=actual_pre_roll,
            final_duration=final_duration,
            warnings=warnings,
        )

    # ── Static helpers (usable without an instance) ───────────────────────────

    @staticmethod
    def bars_to_seconds(bars: float, bpm: float, beats_per_bar: int = 4) -> float:
        """Convert bars to seconds given tempo and time signature."""
        return bars * beats_per_bar * (60.0 / bpm)

    @staticmethod
    def format_time(seconds: float) -> str:
        """Format seconds as HH:MM:SS.mmm for ffmpeg -ss / -to arguments."""
        seconds = max(0.0, seconds)
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = seconds % 60
        return f"{h:02d}:{m:02d}:{s:06.3f}"

    @staticmethod
    def check_dependencies() -> dict:
        """
        Check whether required external tools are available.

        Returns a dict: {"ffmpeg": bool, "ffprobe": bool}
        """
        results = {}
        for tool in ("ffmpeg", "ffprobe"):
            binary = _find_ff_tool(tool)
            try:
                subprocess.run(
                    [binary, "-version"],
                    capture_output=True, check=True,
                )
                results[tool] = True
            except (FileNotFoundError, subprocess.CalledProcessError):
                results[tool] = False
        return results

    # ── Private helpers ───────────────────────────────────────────────────────

    def _validate_inputs(self, video_path, audio_path, pre_roll_bars, bpm):
        for path, label in [(video_path, "video"), (audio_path, "audio")]:
            if not os.path.exists(path):
                raise SyncError(f"{label} file not found: {path}")
        if pre_roll_bars and pre_roll_bars > 0 and bpm is None:
            raise SyncError("bpm is required when pre_roll_bars > 0")

    def _run_ffmpeg(self, cmd: list, desc: str = ""):
        """Run an ffmpeg command, log it at DEBUG level, raise SyncError on failure."""
        log.debug("ffmpeg: %s", desc or " ".join(cmd))
        log.debug("  cmd: %s", " ".join(cmd))
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            log.error("ffmpeg command failed (exit %d)", result.returncode)
            log.debug("ffmpeg stderr:\n%s", result.stderr[-2000:])
            raise SyncError(
                f"ffmpeg command failed:\n{result.stderr[-2000:]}"
            )
        return result

    def _extract_audio(self, video_path, out_wav, sample_rate):
        self._run_ffmpeg(
            [FFMPEG_BIN, "-y", "-i", video_path,
             "-ac", "1", "-ar", str(sample_rate), "-vn", out_wav],
            desc="Extracting audio from video",
        )

    def _convert_to_wav(self, audio_path, out_wav, sample_rate):
        self._run_ffmpeg(
            [FFMPEG_BIN, "-y", "-i", audio_path,
             "-ac", "1", "-ar", str(sample_rate), out_wav],
            desc="Converting mastered audio to WAV for analysis",
        )

    def _load_wav(self, path):
        import soundfile as sf
        data, sr = sf.read(path, always_2d=False)
        if data.ndim > 1:
            data = data.mean(axis=1)
        return data.astype(np.float32), sr

    def _resample(self, data, orig_sr, target_sr):
        import librosa
        return librosa.resample(data, orig_sr=orig_sr, target_sr=target_sr)

    def _find_offset(self, master_audio, video_audio, sr) -> float:
        from scipy.signal import correlate

        log.debug("  Cross-correlation: capping signals at %ds", self.CORR_CAP_SEC)

        def norm(x):
            x = x - x.mean()
            std = x.std()
            return x / std if std > 0 else x

        cap = sr * self.CORR_CAP_SEC
        a = norm(master_audio[:cap])
        b = norm(video_audio[:cap])

        log.debug("  Correlation arrays: master=%d samples, video=%d samples", len(a), len(b))
        corr = correlate(a, b, mode="full")
        lag = int(np.argmax(np.abs(corr))) - (len(b) - 1)
        offset = lag / sr
        log.info("  Raw lag: %d samples  (%.4fs at %dHz)", lag, offset, sr)
        return offset

    def _render(
        self,
        video_path, audio_path, output_path,
        video_trim_start, video_trim_end,
        master_start, master_end,
        actual_pre_roll,
    ):
        ft = self.format_time
        adelay_ms = round(actual_pre_roll * 1000)

        base_cmd = [
            FFMPEG_BIN, "-y",
            "-ss", ft(video_trim_start), "-to", ft(video_trim_end), "-i", video_path,
            "-ss", ft(master_start),     "-to", ft(master_end),      "-i", audio_path,
            "-map", "0:v",
            "-map", "1:a",
        ]

        if actual_pre_roll > 0.001:
            log.debug("  Applying adelay: %dms", adelay_ms)
            base_cmd += ["-af", f"adelay={adelay_ms}|{adelay_ms},apad"]

        base_cmd += [
            "-c:v", "copy",   # lossless video copy — no re-encode
            "-c:a", "aac",
            "-b:a", "320k",
            "-shortest",
            output_path,
        ]

        self._run_ffmpeg(base_cmd, desc="Muxing video + mastered audio")
