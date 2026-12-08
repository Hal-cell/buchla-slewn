"""Train a small, inspectable forward model from labeled stereo changes (requires numpy)."""
import argparse
from collections import defaultdict
import json
import hashlib
from pathlib import Path
import wave
import numpy as np

RATE = 48000
BANDS = (30, 120, 350, 1000, 2500, 6000, 14000, 22000)


def windows(wav, first, count):
    if first < 0 or count < 2048 or first + count > wav.getnframes():
        raise ValueError("incomplete before/after audio")
    wav.setpos(first)
    return np.frombuffer(wav.readframes(count), "<i2").reshape(-1, 2).astype(float) / 32768


def describe(x):
    # Each channel has its own level, envelope and log-frequency bands.
    frames = np.lib.stride_tricks.sliding_window_view(x, 2048, axis=0)[::1024]
    spectrum = abs(np.fft.rfft(frames * np.hanning(2048), axis=-1)) ** 2
    hz = np.fft.rfftfreq(2048, 1 / RATE)
    env = np.sqrt(np.mean(frames ** 2, axis=-1))
    db = lambda power: 10 * np.log10(np.maximum(power, 1e-12))
    quantities = [db(np.mean(x*x, axis=0)), db(np.quantile(env,.9,axis=0)**2) - db(np.quantile(env,.2,axis=0)**2)]
    for low, high in zip(BANDS, BANDS[1:]):
        quantities.append(db(spectrum[:, :, (hz>=low)&(hz<high)].mean(axis=(0,2))))
    return np.stack(quantities, axis=1).flatten()


def extract(take):
    examples=[]
    events=[json.loads(s) for s in (take/"events.jsonl").read_text().splitlines()]
    if any(e["type"]=="capture_interrupted" for e in events):
        return [], ["interrupted audio stream"]
    excluded=[]
    digest=hashlib.sha256()
    with (take/"stereo.wav").open("rb") as source:
        for block in iter(lambda:source.read(1024*1024),b""):
            digest.update(block)
    recording_id=digest.hexdigest()
    with wave.open(str(take/"stereo.wav"),"rb") as w:
        if (w.getnchannels(),w.getframerate(),w.getsampwidth()) != (2,RATE,2):
            raise ValueError("expected two-channel, 48 kHz signed 16-bit PCM")
        for e in events:
            if e["type"]!="gesture_label":continue
            begin,end=e["start_frame"],e["anchor_frame"]
            try:
                n=RATE//2
                if not 0<=begin<end:raise ValueError("empty gesture")
                before=windows(w,begin-n,n);after=windows(w,end,n)
                if any(other is not e and other["type"]=="gesture_label" and
                       other["start_frame"]<end+n and other["anchor_frame"]>begin-n for other in events):
                    raise ValueError("overlapping gestures")
                if any(other["type"] in ("preset_command","gesture_anchor") and
                       begin-n <= other["frame"] < end+n and
                       not(other["type"]=="gesture_anchor" and other["frame"]==end)
                       for other in events):
                    raise ValueError("another action overlaps comparison")
                if any(np.max(abs(x))>=.9999 for x in (before,after)):
                    raise ValueError("clipped comparison")
                if all(np.max(abs(x)) < .0005 for x in (before,after)):
                    raise ValueError("both windows silent")
                a=describe(before);b=describe(after)
                snapshot=next((s for s in events if s['type']=='scene_snapshot'), {})
                scene=next((s for s in reversed(events) if s['frame']<=begin and s['type'] in ('scene_snapshot','preset_command')), {})
                examples.append(dict(target=e["target"],direction=e["direction"],amount=e["amount"],
                                     preset=scene.get("preset"),routing=snapshot.get("routing","stereo_lr"),recording_id=recording_id,take=take.name,at=end,
                                     baseline=a.tolist(),delta=(b-a).tolist()))
            except ValueError as exc: excluded.append(f"{end}: {exc}")
    return examples,excluded


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("takes",type=Path);ap.add_argument("model",type=Path)
    args=ap.parse_args()
    groups=defaultdict(list);examples=[];rejected=[];seen=set()
    for path in sorted(args.takes.glob("*/stereo.wav")):
        entries,issues=extract(path.parent)
        rejected.extend([[path.parent.name,s] for s in issues])
        for e in entries:
            key=(e['recording_id'],e['at'])
            if key in seen:
                rejected.append([path.parent.name,"duplicate recording and gesture anchor"]);continue
            seen.add(key);examples.append(e)
            groups[(e['preset'],e['routing'],e['target'],e['direction'],e['amount'])].append(e)
    if not examples:raise SystemExit("No usable before/after examples. "+str(rejected[:3]))
    effects=[dict(preset=p,routing=r,target=t,direction=d,amount=a,samples=len(g),independent_takes=len({e['recording_id'] for e in g}),
                  median_delta=np.median([e["delta"] for e in g],axis=0).tolist(),
                  median_abs_deviation=np.median(abs(np.array([e["delta"] for e in g])-np.median([e["delta"] for e in g],axis=0)),axis=0).tolist())
             for (p,r,t,d,a),g in groups.items()]
    data=dict(format=1,rate=RATE,channel_order=["A","B"],features=["rms_db","envelope_spread_db"]+
              [f"{lo}-{hi}Hz" for lo,hi in zip(BANDS,BANDS[1:])],effects=effects,examples=examples,rejected=rejected)
    with args.model.open("x",encoding="utf8") as f: json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False)
    print(f"{len(examples)} labeled examples, {len(effects)} effects, {len(rejected)} skipped")
if __name__=="__main__":main()
