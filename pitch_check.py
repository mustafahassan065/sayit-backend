"""
SAIT pitch verification: measures what a generated recording ACTUALLY does, so intonation is checked with numbers, not by ear alone.

  python pitch_check.py recording.mp3 [more.mp3 ...] [--text "I was hoping to see you again tonight."]

For every file it prints
  final tone   FALLING / LEVEL / RISING   (pitch change over the last ~0.45 s of voiced speech, in semitones; a statement should be FALLING, at least -1.5 st)
  pauses       every silence longer than 0.18 s inside the speech (start time and length)
  speech rate  words per second (needs --text) and the speaking time
  peak         where the highest pitch is (the emphasis), as a share of the speech

The same analyze() function is used by the server test bench:  /voice-model/lab?secret=...&matrix=1  (variants x voices, with a verdict next to each audio).
Needs: numpy and ffmpeg (pip install numpy; apt install ffmpeg). Pitch tracking is a normalised autocorrelation (70-400 Hz), median-smoothed.
"""
import subprocess
import sys

try:
    import numpy as np
except Exception:          # pragma: no cover
    np = None

SR = 16000
HOP = 160          # 10 ms
WIN = 640          # 40 ms


def _decode(data):
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("ffmpeg could not decode the audio: " + p.stderr.decode(errors="ignore")[:200])
    return np.frombuffer(p.stdout, dtype=np.float32)


def _f0(x):
    n = 1 + max(0, (len(x) - WIN) // HOP)
    rms = np.zeros(n)
    f0 = np.zeros(n)
    lo, hi = SR // 400, SR // 70
    for i in range(n):
        f = x[i * HOP:i * HOP + WIN]
        if len(f) < WIN:
            break
        rms[i] = float(np.sqrt(np.mean(f * f)))
    gate = max(0.01 * float(rms.max() or 1), 0.2 * float(np.percentile(rms[rms > 0], 50)) if (rms > 0).any() else 0)
    for i in range(n):
        if rms[i] < gate:
            continue
        f = x[i * HOP:i * HOP + WIN]
        f = f - f.mean()
        ac = np.correlate(f, f, mode="full")[len(f) - 1:]
        if ac[0] <= 0:
            continue
        ac = ac / ac[0]
        seg = ac[lo:hi]
        k = int(np.argmax(seg))
        if seg[k] > 0.45:
            f0[i] = SR / (lo + k)
    # median smoothing and removal of isolated frames / octave jumps
    sm = f0.copy()
    for i in range(2, n - 2):
        w = f0[i - 2:i + 3]
        v = w[w > 0]
        sm[i] = float(np.median(v)) if f0[i] > 0 and len(v) >= 3 else 0.0
    return rms, sm


def analyze(data, text=""):
    """Returns a dict: final_tone, final_change_st, pauses[{at, len}], speech_s, rate_wps, peak_pos, voiced_frames."""
    if np is None:
        raise RuntimeError("numpy is not installed (pip install numpy)")
    x = _decode(data)
    if len(x) < SR // 2:
        raise RuntimeError("audio too short")
    rms, f0 = _f0(x)
    t = np.arange(len(f0)) * HOP / SR
    voiced = f0 > 0
    if voiced.sum() < 8:
        return {"final_tone": "UNKNOWN", "final_change_st": 0.0, "pauses": [], "speech_s": 0.0, "rate_wps": None, "peak_pos": None, "voiced_frames": int(voiced.sum())}
    st = np.zeros(len(f0))
    med = float(np.median(f0[voiced]))
    st[voiced] = 12 * np.log2(f0[voiced] / med)
    tv, sv = t[voiced], st[voiced]
    t_end = tv[-1]
    sel = tv >= t_end - 0.45
    if sel.sum() >= 5:
        slope = float(np.polyfit(tv[sel], sv[sel], 1)[0])
        change = slope * (tv[sel][-1] - tv[sel][0])
    else:
        change = 0.0
    tone = "FALLING" if change <= -1.5 else ("RISING" if change >= 1.0 else "LEVEL")
    # pauses: silent stretches between first and last speech frame
    thr = 0.08 * float(np.percentile(rms[rms > 0], 90))
    sp = rms > thr
    idx = np.where(sp)[0]
    pauses = []
    if len(idx):
        a, b = idx[0], idx[-1]
        i = a
        while i <= b:
            if not sp[i]:
                j = i
                while j <= b and not sp[j]:
                    j += 1
                d = (j - i) * HOP / SR
                if d >= 0.18:
                    pauses.append({"at": round(i * HOP / SR, 2), "len": round(d, 2)})
                i = j
            else:
                i += 1
        speech_s = (b - a) * HOP / SR
    else:
        speech_s = 0.0
    words = len(text.split()) if text else 0
    pk = float((tv[int(np.argmax(sv))] - tv[0]) / max(1e-6, (tv[-1] - tv[0])))
    return {"final_tone": tone, "final_change_st": round(change, 2), "pauses": pauses, "speech_s": round(speech_s, 2),
            "rate_wps": round(words / speech_s, 2) if (words and speech_s) else None, "peak_pos": round(pk, 2), "voiced_frames": int(voiced.sum())}


def summary(r):
    p = ", ".join(f"{q['len']:.2f}s at {q['at']:.2f}s" for q in r["pauses"]) or "none"
    return (f"final tone {r['final_tone']} ({r['final_change_st']:+.1f} st) | pauses: {p} | speech {r['speech_s']}s"
            + (f" | {r['rate_wps']} words/s" if r.get("rate_wps") else "") + (f" | pitch peak at {int((r['peak_pos'] or 0) * 100)}% of the phrase" if r.get("peak_pos") is not None else ""))


if __name__ == "__main__":
    args = sys.argv[1:]
    text = ""
    if "--text" in args:
        i = args.index("--text")
        text = args[i + 1] if i + 1 < len(args) else ""
        del args[i:i + 2]
    if not args:
        sys.exit(__doc__)
    for f in args:
        with open(f, "rb") as fh:
            print(f, "->", summary(analyze(fh.read(), text)))