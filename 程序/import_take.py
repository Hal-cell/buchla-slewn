"""Import an ES-9 stereo WAV and hand annotations from a DAW session."""
import argparse,json,shutil,tempfile,wave,os
from pathlib import Path
from math import isfinite
import numpy as np

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("wav","labels","takes"):parser.add_argument(name,type=Path)
    parser.add_argument("--pair",type=int,nargs=2,default=[1,2],metavar=("A","B"),help="1-based channels")
    args=parser.parse_args();labels=json.loads(args.labels.read_text(encoding="utf-8"))
    routing = labels.get("routing", "stereo_lr")
    if routing not in ("stereo_lr","dry_wet","independent_ab"): raise ValueError("invalid routing")
    marks=[];unique=set()
    args.takes.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(prefix=".import-",dir=args.takes))
    try:
        with wave.open(str(args.wav),"rb") as src,wave.open(str(staging/"stereo.wav"),"wb") as dst:
            nc,sw,rate,frames=src.getnchannels(),src.getsampwidth(),src.getframerate(),src.getnframes()
            if rate!=48000 or sw not in (2,3,4) or len(set(args.pair))!=2 or not all(1<=x<=nc for x in args.pair):
                raise ValueError("Export PCM integer WAV, 48 kHz, 2+ channels, and select two distinct valid inputs.")
            dst.setparams((2,2,rate,0,"NONE","not compressed"))
            while True:
                b=src.readframes(16384)
                if not b:break
                if sw==3:
                    u=np.frombuffer(b,"u1").reshape(-1,3).astype(np.int32)
                    x=((u[:,0]|(u[:,1]<<8)|(u[:,2]<<16))<<8)>>16
                elif sw==4:x=np.frombuffer(b,"<i4")>>16
                else:x=np.frombuffer(b,"<i2")
                dst.writeframesraw(x.reshape(-1,nc)[:,[c-1 for c in args.pair]].astype("<i2").tobytes())
        for m in labels["gestures"]:
            begin=float(m["begin_s"]);end=float(m["end_s"])
            if not all(map(isfinite,(begin,end))) or not 0<=begin<end<=frames/rate:raise ValueError("invalid gesture window")
            if not isinstance(m["target"],str) or not m["target"].strip() or m["direction"] not in ("up","down") or m["amount"] not in ("small","medium","large"):
                raise ValueError("invalid gesture label")
            start,anchor=round(begin*rate),round(end*rate)
            if anchor in unique:raise ValueError("overlapping gesture ends")
            unique.add(anchor);marks.extend([dict(type="gesture_anchor",frame=anchor),
                dict(type="gesture_label",frame=anchor,anchor_frame=anchor,start_frame=start,
                     target=m["target"],direction=m["direction"],amount=m["amount"])])
        if not marks:raise ValueError("At least one labeled gesture is required")
        events=[dict(type="record_start",frame=0,source="WAV import",channels=args.pair,rate=rate),
                dict(type="scene_snapshot",frame=0,preset=labels.get("preset"),routing=routing,commanded=labels.get("commanded",{}))]+sorted(marks,key=lambda m:m["frame"])
        (staging/"events.jsonl").write_text("".join(json.dumps(e,ensure_ascii=False)+"\n" for e in events))
        destination=args.takes/("take-es9-"+staging.name.split("-")[-1]);os.rename(staging,destination)
        print(destination)
    finally:
        if staging.exists():shutil.rmtree(staging)
if __name__=="__main__":main()
