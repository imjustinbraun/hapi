import math
import struct
import wave
from pathlib import Path

SR = 44100


def write_wav(path: Path, samples: list[float]) -> None:
    peak = max((abs(s) for s in samples), default=1.0) or 1.0
    target = 0.78  # clean headroom (~ -2.1 dBFS)
    scale = target / peak
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        frames = bytearray()
        for s in samples:
            v = int(max(-1.0, min(1.0, s * scale)) * 32767)
            frames.extend(struct.pack("<h", v))
        wf.writeframes(bytes(frames))


def synth_single_chime() -> list[float]:
    """Airbus ECAM Single Chime (Master Caution, Level 2).
    Crisp metallic bell chime centered at ~750 Hz with inharmonic bell partials
    and smooth exponential decay (~1.35 s total with quiet lead-in/out).
    """
    dur = 1.35
    n = int(SR * dur)
    out = [0.0] * n
    partials = [
        (750.0, 1.00, 3.6),
        (1502.0, 0.36, 5.2),
        (2258.0, 0.16, 7.0),
        (3012.0, 0.08, 9.5),
        (560.0, 0.08, 4.4),
    ]
    lead = int(SR * 0.03)
    attack = int(SR * 0.004)
    for i in range(lead, n):
        t = (i - lead) / SR
        env_a = min(1.0, (i - lead) / max(1, attack))
        val = 0.0
        for freq, amp, decay in partials:
            val += amp * math.sin(2.0 * math.pi * freq * t) * math.exp(-decay * t)
        # subtle metallic transient click in first 12 ms
        if t < 0.012:
            val += 0.22 * math.sin(2.0 * math.pi * 3750.0 * t) * math.exp(-260.0 * t)
        # smooth fade tail
        tail = 1.0
        if i > n - int(SR * 0.08):
            tail = (n - i) / (SR * 0.08)
        out[i] = val * env_a * tail
    return out


def synth_crc_warning() -> list[float]:
    """Airbus ECAM Continuous Repetitive Chime / CRC (Master Warning, Level 3).
    Authentic alternating two-tone electronic chime burst (~700 Hz / ~950 Hz),
    3 double-pulse cycles (~3.2 s total) — unmistakable without looping forever.
    """
    dur = 3.20
    n = int(SR * dur)
    out = [0.0] * n

    # Pattern: 3 bursts, each burst = High chime (140 ms) + gap (30 ms) + Low chime (140 ms)
    # separated by 240 ms crisp Airbus cadence, with subtle bell harmonics
    pulses = []
    t0 = 0.04
    for _ in range(4):
        pulses.append((t0, 0.16, 950.0))
        pulses.append((t0 + 0.18, 0.18, 700.0))
        t0 += 0.72

    for start_s, pdur, base_f in pulses:
        s0 = int(start_s * SR)
        pn = int(pdur * SR)
        for j in range(pn):
            idx = s0 + j
            if idx >= n:
                break
            t = j / SR
            atk = min(1.0, t / 0.003)
            rel = min(1.0, (pdur - t) / 0.018)
            env = atk * rel * math.exp(-4.0 * t)
            # Crisp Airbus cockpit buzzer/chime harmonic blend
            val = (
                1.00 * math.sin(2.0 * math.pi * base_f * t)
                + 0.34 * math.sin(2.0 * math.pi * (base_f * 2.0) * t)
                + 0.14 * math.sin(2.0 * math.pi * (base_f * 3.0) * t)
            )
            out[idx] += val * env
    return out


base = Path(__file__).parent
caut = synth_single_chime()
warn = synth_crc_warning()
write_wav(base / "ecam_caution.wav", caut)
write_wav(base / "ecam_warning.wav", warn)
print(f"ecam_caution.wav: {len(caut)/SR:.2f}s, {(base/'ecam_caution.wav').stat().st_size} bytes")
print(f"ecam_warning.wav: {len(warn)/SR:.2f}s, {(base/'ecam_warning.wav').stat().st_size} bytes")
