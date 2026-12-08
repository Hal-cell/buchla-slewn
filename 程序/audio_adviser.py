"""Compare a stereo reference with a new stereo observation using the gesture model."""
import argparse
import json
import wave
from pathlib import Path

import numpy as np
from train_audio import describe, windows, RATE

WINDOW = RATE // 2


def read_observation(path, end):
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 2, 2):
            raise ValueError("Use stereo 48 kHz PCM16 WAV, in the same channel order as training")
        last = wav.getnframes() if end is None else round(end * RATE)
        signal = windows(wav, last-WINDOW, WINDOW)
        if np.max(abs(signal)) >= .9999 or np.max(abs(signal)) < .0005:
            raise ValueError("Clipped or silent observation")
        return describe(signal)


def suggest(model, preset, routing, current, desired):
    # Both halves of the feature vector are separate channels. Ignore spectral
    # bands near the numerical floor, where changes in quantization noise dominate.
    used = np.maximum(current, desired) > -75
    diff = (desired-current)[used]
    if not len(diff) or np.linalg.norm(diff) < 1.0:
        return None
    candidates = []
    for effect in model["effects"]:
        if (effect["preset"], effect["routing"], effect["amount"]) != (preset, routing, "small"):
            continue
        if effect["independent_takes"] < 3 or effect["target"] == "other":
            continue
        trend = np.asarray(effect["median_delta"])[used]
        spread = np.asarray(effect["median_abs_deviation"])[used]
        if not np.all(np.isfinite(trend)) or np.linalg.norm(trend) <= np.linalg.norm(spread):
            continue
        # Compare an action observed at the labeled size. Never extrapolate a drive voltage.
        gain = np.linalg.norm(diff) - np.linalg.norm(diff-trend)
        if gain > max(.5,np.linalg.norm(spread)):
            candidates.append((gain, effect))
    if not candidates:
        return None
    gain, chosen = max(candidates, key=lambda pair:pair[0])
    return dict(target=chosen["target"], direction=chosen["direction"], amount="small",
                independent_takes=chosen["independent_takes"], estimated_feature_gain=round(float(gain),3))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("model",type=Path);p.add_argument("current",type=Path);p.add_argument("goal",type=Path)
    p.add_argument("--preset",required=True)
    p.add_argument("--routing",choices=["stereo_lr","dry_wet","independent_ab"],default="stereo_lr")
    p.add_argument("--current-end",type=float);p.add_argument("--goal-end",type=float)
    args=p.parse_args()
    model=json.loads(args.model.read_text())
    proposal=suggest(model,args.preset,args.routing,read_observation(args.current,args.current_end),
                     read_observation(args.goal,args.goal_end))
    print(json.dumps({"kind":"listening_suggestion","next_manual_action":proposal},ensure_ascii=False))


if __name__=="__main__":
    main()

