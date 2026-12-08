"""Offline tests; no GPIO, I2C, framebuffer or attached Easel required."""
import json
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from radxa_frontpanel import CLOCK, LOAD, Framebuffer, PanelLEDs, bridge, check_i2c, scan32


def fixture():
    stop = threading.Event()
    masks = []
    visible = []
    led = PanelLEDs(lambda reg, value: masks.append([reg, value]))
    class Screen:
        def draw_view(self, view):
            visible.append(view)
    bit = '1'*32
    def gesture():
        nonlocal bit
        deadline = time.monotonic()+3
        while not visible and time.monotonic()<deadline:
            time.sleep(.01)
        time.sleep(.03)
        bit = '1'*24 + '0' + '1'*7  # K2 / Scene B
        time.sleep(.12)
        bit = '1'*32
        time.sleep(.10)
        stop.set()
    t = threading.Thread(target=gesture)
    t.start()
    try:
        bridge(lambda:bit,led,Screen(),None,stop)
    finally:
        t.join()
        led.off()
    print(json.dumps({'masks':masks, 'scenes':[v['scene'] for v in visible]}))


class AdapterTest(unittest.TestCase):
    def test_bit_order(self):
        want='10001111001010110110100101010010'
        pos=-1
        def set_pin(pin,val):
            nonlocal pos
            if pin==LOAD and not val:
                pos=0
            elif pin==CLOCK and val:
                pos+=1
        self.assertEqual(scan32(set_pin,lambda:want[pos]=='1'),want)
        self.assertEqual(pos,31)

    def test_led_registers(self):
        writes=[]
        leds=PanelLEDs(lambda reg,v:writes.append((reg,v)))
        for value in (255,254,254,127):
            leds.apply(value)
        with self.assertRaises(ValueError):
            leds.apply(256)
        leds.off()
        self.assertEqual(writes,[(1,255),(3,0),(1,254),(1,127),(1,255)])

    def test_alias_matches_linux_number_independently(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            dt=root/'firmware/devicetree/base'
            (dt/'aliases').mkdir(parents=True)
            (dt/'compatible').write_bytes(b'radxa,zero-3w\0rockchip,rk3566\0')
            node=dt/'i2c@fake'
            node.mkdir()
            (dt/'aliases/i2c5').write_bytes(b'/i2c@fake\0')
            device=root/'class/i2c-dev/i2c-2/device'
            device.mkdir(parents=True)
            (device/'of_node').symlink_to(node)
            check_i2c(2,root)
            (device/'of_node').unlink()
            (device/'of_node').symlink_to(dt)
            with self.assertRaises(ValueError):
                check_i2c(2,root)

    def test_rgb565_rendering(self):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            self.skipTest('Optional framebuffer dependency Pillow is absent')
        fb=Framebuffer.__new__(Framebuffer)
        fb.device=io.BytesIO()
        fb.image=Image.new('L',(480,320))
        fb.draw=ImageDraw.Draw(fb.image)
        fb.font=fb.title=ImageFont.load_default()
        fb.lo=[p&255 for p in fb.palette]+[0]*(256-len(fb.palette))
        fb.hi=[p>>8 for p in fb.palette]+[0]*(256-len(fb.palette))
        view={'menu':None,'program':'ai','scene':0,'playing':False,'enc':[
            {'label':'Depth','value':'15%','fraction':.15}]*8,'keys':['Scene A']*8,'leds':[True]*8}
        for menu in (None,1):
            view['menu']=menu
            fb.draw_view(view)
            pixels=fb.device.getvalue()
            self.assertEqual(len(pixels),480*320*2)
            self.assertEqual(pixels[:2],fb.palette[0].to_bytes(2,'little'))
            self.assertIn(fb.palette[3].to_bytes(2,'little'),pixels)

    def test_runner_and_graceful_stop(self):
        proc=subprocess.run([sys.executable,__file__,'--fixture'],check=True,capture_output=True,timeout=10)
        records=[json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r['scene'] for r in records[:-1] if r['type']=='ai_scene'],[1])
        self.assertEqual(records[-2]['type'],'release_offsets')
        self.assertEqual(records[-1]['scenes'],[0,1])
        self.assertEqual(records[-1]['masks'],[[1,255],[3,0],[1,126],[1,125],[1,255]])


if __name__=='__main__':
    if '--fixture' in sys.argv:
        fixture()
    else:
        unittest.main()
