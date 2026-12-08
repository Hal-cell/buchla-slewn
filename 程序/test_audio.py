"""End-to-end checks with generated sounds. No audio device is opened."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import wave
import numpy as np
from train_audio import extract
from audio_adviser import read_observation, suggest
from find_audio import locate

HERE = Path(__file__).resolve().parent


class StereoTests(unittest.TestCase):
    def test_daw_import_and_forward_model(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            takes=root/"takes"
            # Four original ES-9 tracks. Input 2 changes level, input 4 stays constant.
            n=48000*3
            t=np.arange(n)/48000
            a=(np.sin(2*np.pi*330*t)*(2000+6000*(t>=1.25))).astype("<i2")
            b=(np.sin(2*np.pi*1500*t)*4500).astype("<i2")
            raw=np.stack((np.zeros(n),a,np.zeros(n),b),axis=1).astype("<i4")<<8
            triplets=raw.astype("<i4").view("u1").reshape(-1,4)[:,:3].tobytes()
            with wave.open(str(root/"in.wav"),"wb") as source:
                source.setparams((4,3,48000,0,"NONE",""))
                source.writeframes(triplets)
            marks=dict(preset="p1",routing="dry_wet",gestures=[
                dict(target="co_timbre",begin_s=1,end_s=1.25,direction="up",amount="small")])
            (root/"marks.json").write_text(json.dumps(marks))
            for i in (0,0,1,2):
                # Three distinct recordings, with one reimport to check deduplication.
                original=np.frombuffer(triplets,"u1").copy().reshape(-1,4,3)
                original[0,1,1]=i
                with wave.open(str(root/"in.wav"),"wb") as source:
                    source.setparams((4,3,48000,0,"NONE",""));source.writeframes(original.tobytes())
                subprocess.run([sys.executable,str(HERE/"import_take.py"),str(root/"in.wav"),str(root/"marks.json"),
                                str(takes),"--pair","2","4"],check=True,capture_output=True)
            take=next(takes.iterdir())
            with wave.open(str(take/"stereo.wav"),"rb") as source:
                out=np.frombuffer(source.readframes(n),"<i2").reshape(-1,2)
                np.testing.assert_array_equal(out[1:,0],a[1:])
                np.testing.assert_array_equal(out[:,1],b)
            subprocess.run([sys.executable,str(HERE/"train_audio.py"),str(takes),str(root/"m.json")],check=True,capture_output=True)
            m=json.loads((root/"m.json").read_text()); effect=m["effects"][0]
            self.assertEqual(effect["independent_takes"],3)
            self.assertEqual(len(m["rejected"]),1)
            self.assertGreater(effect["median_delta"][0],11)
            self.assertAlmostEqual(effect["median_delta"][9],0,places=4)
            current=read_observation(take/"stereo.wav",1);goal=read_observation(take/"stereo.wav",2)
            self.assertEqual(suggest(m,"p1","dry_wet",current,goal)["target"],"co_timbre")
            self.assertIsNone(suggest(m,"p1","stereo_lr",current,goal))
            self.assertIsNone(suggest(m,"p1","dry_wet",goal,goal))
            with (take/"events.jsonl").open("a") as f:f.write('{"type":"capture_interrupted","frame":100}\n')
            self.assertEqual(extract(take)[0],[])

    def test_device_identity_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder);root=p/"sound";root.mkdir()
            for num,pid in ((1,"29c0"),(2,"29c2"),(3,"29c0")):
                usb=p/("1-"+str(num));usb.mkdir()
                (usb/"idVendor").write_text("08bb");(usb/"idProduct").write_text(pid)
                dev=usb/"audio"/("pcmC%dD0c"%num);dev.mkdir(parents=True)
                (root/dev.name).symlink_to(dev)
            self.assertEqual(locate(root,"1-1"),"hw:1,0")
            with self.assertRaises(ValueError):locate(root)
            with self.assertRaises(ValueError):locate(root,"1-2")


if __name__=="__main__":
    unittest.main()

