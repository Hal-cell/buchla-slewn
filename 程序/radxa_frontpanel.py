#!/usr/bin/env python3
"""Radxa ZERO 3W front panel for the Slewn T2.7 stereo carrier. No Buchla edge I/O."""
import argparse
from contextlib import ExitStack
import ctypes
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
LOAD, CLOCK, QH = 8, 4, 7  # RK3566 bank 3, J7 physical 15, 35, 36
TCA = 0x20


def gpio_lines(stack, path):
    import gpiod
    chip = gpiod.Chip(path)
    stack.callback(chip.close)
    # libgpiod 2.x; the label identifies the bank, not /dev/gpiochipN's number.
    if chip.get_info().label != 'gpio3':
        raise ValueError('Selected GPIO chip does not expose Rockchip bank gpio3')
    from gpiod.line import Direction, Value
    pins = chip.request_lines(consumer='slewn-t27-ui', config={
        LOAD: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
        CLOCK: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE),
        QH: gpiod.LineSettings(direction=Direction.INPUT)})
    stack.callback(pins.release)
    def set_pin(line, value):
        pins.set_value(line, Value.ACTIVE if value else Value.INACTIVE)
    def get_qh():
        return pins.get_value(QH) == Value.ACTIVE
    return set_pin, get_qh


def scan32(set_pin, get_qh):
    # Latch with CP low, read the first H input BEFORE the first rising clock.
    set_pin(LOAD, False)
    set_pin(LOAD, True)
    bits = []
    for pos in range(32):
        bits.append('1' if get_qh() else '0')
        if pos != 31:
            set_pin(CLOCK, True)
            set_pin(CLOCK, False)
    return ''.join(bits)


class PanelLEDs:
    def __init__(self, write_reg):
        self.write_reg = write_reg
        self.last = None
        self.apply(255)
        write_reg(3, 0)   # first output latch all high, then set all as outputs

    def apply(self, mask):
        if type(mask) is not int or not 0 <= mask <= 255:
            raise ValueError('Invalid TCA6408 output mask')
        if mask != self.last:
            self.write_reg(1, mask)
            self.last = mask

    def off(self):
        self.write_reg(1, 255)


def check_i2c(bus, root=Path('/sys')):
    dt = root / 'firmware/devicetree/base'
    if b'radxa,zero-3w' not in (dt / 'compatible').read_bytes().split(b'\0'):
        raise ValueError('Expected a ZERO 3W device tree')
    alias = (dt / 'aliases/i2c5').read_bytes().rstrip(b'\0').decode('ascii')
    if not alias.startswith('/') or '..' in Path(alias).parts:
        raise ValueError('Invalid device-tree i2c5 alias')
    actual = root / f'class/i2c-dev/i2c-{bus}/device/of_node'
    if actual.resolve(strict=True) != (dt / alias.lstrip('/')).resolve(strict=True):
        raise ValueError('Selected I2C adapter does not match the i2c5 device-tree alias')


class FBBitfield(ctypes.Structure):
    _fields_ = [(k, ctypes.c_uint32) for k in ('offset', 'length', 'msb_right')]


class FBVar(ctypes.Structure):
    _fields_ = ([(k, ctypes.c_uint32) for k in ('xres', 'yres', 'xvirt', 'yvirt', 'xoff', 'yoff', 'bpp', 'gray')]
                + [(k, FBBitfield) for k in ('r', 'g', 'b', 'a')]
                + [('nonstd', ctypes.c_uint32), ('other', ctypes.c_uint32 * 23)])


class Framebuffer:
    palette = (0x0841, 0xEF9D, 0xA518, 0x35D6, 0x2104, 0xFCA7)

    def __init__(self, stack, path, expect):
        path = Path(path)
        if not re.fullmatch(r'/dev/fb\d+', str(path)) or not expect:
            raise ValueError('Explicit /dev/fbN and a matching --fb-name are required')
        sysinfo = Path('/sys/class/graphics') / path.name
        name = (sysinfo/'name').read_text().strip()
        if name != expect:
            raise ValueError(f'fb driver mismatch: {name!r} versus {expect!r}')
        self.device = stack.enter_context(path.open('r+b', buffering=0))
        data = bytearray(256)
        fcntl.ioctl(self.device, 0x4600, data, True)   # FBIOGET_VSCREENINFO
        var = FBVar.from_buffer_copy(data)
        rgb = [(a.offset, a.length, a.msb_right) for a in (var.r, var.g, var.b)]
        self.stride = int((sysinfo/'stride').read_text())
        if (sys.byteorder != 'little' or (var.xres, var.yres, var.bpp) != (480, 320, 16)
                or var.xoff or var.yoff or var.gray or var.nonstd or var.a.length
                or rgb != [(11,5,0), (5,6,0), (0,5,0)] or self.stride != 960):
            raise ValueError('Framebuffer needs contiguous 480x320 native little-endian RGB565')
        from PIL import Image, ImageDraw, ImageFont
        self.image = Image.new('L', (480, 320))
        self.draw = ImageDraw.Draw(self.image)
        font = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
        self.font = ImageFont.truetype(font, 14)
        self.title = ImageFont.truetype(font, 20)
        self.lo = [p & 255 for p in self.palette] + [0] * (256 - len(self.palette))
        self.hi = [p >> 8 for p in self.palette] + [0] * (256 - len(self.palette))

    def draw_view(self, view):
        d = self.draw
        d.rectangle((0,0,479,319), fill=0)
        ai = view['program'] == 'ai'
        menu = view['menu']
        if view.get('annotation'):
            d.text((12,10), 'LABEL GESTURE', fill=1, font=self.title)
            for i,(title,val) in enumerate(zip(('Target','Direction','Amount','Last'),view['annotation'])):
                d.text((12,65+i*44), f'E{i+1}  {title}: {val}',fill=3,font=self.title)
            d.text((12,270),'E8 save    E7 cancel',fill=1,font=self.font)
        elif menu is not None:
            d.text((14,10), 'SELECT PROGRAM', fill=1, font=self.title)
            for i,name in enumerate(('AI Assist', 'Step Sequencer')):
                d.text((22,70+i*42), ('>  ' if i==menu else '   ')+name, fill=3 if i==menu else 2, font=self.title)
        else:
            d.text((12,7), 'AI ASSIST' if ai else 'STEP SEQUENCER', fill=1, font=self.title)
            status = ('Scene '+chr(65+view['scene'])) if ai else ('Playing' if view['playing'] else 'Stopped')
            d.text((345,12), status, fill=3, font=self.font)
            for i,enc in enumerate(view['enc']):
                x = 9 + (i%4)*117
                y = 50 + (i//4)*132
                d.text((x,y), enc['label'], fill=2, font=self.font)
                d.text((x,y+23),enc['value'].replace('♯','#'),fill=1,font=self.title)
                d.rectangle((x,y+57,x+101,y+61),fill=4)
                n = round(max(0,min(1,enc['fraction']))*101)
                if n:
                    d.rectangle((x,y+57,x+n,y+61),fill=3)
                active=view['leds'][i]
                d.text((x,y+76), 'K'+str(i+1)+' '+view['keys'][i],fill=5 if active else 2,font=self.font)
        pixels = bytearray(480*320*2)
        pixels[::2] = self.image.point(self.lo).tobytes()
        pixels[1::2] = self.image.point(self.hi).tobytes()
        viewbytes = memoryview(pixels)
        self.device.seek(0)
        while viewbytes:
            n = self.device.write(viewbytes)
            if not n:
                raise IOError('Short framebuffer write')
            viewbytes = viewbytes[n:]


def scanner(proc, scan, stop, errors):
    fd = proc.stdin.fileno()
    os.set_blocking(fd, False)
    last = None
    last_at = 0
    try:
        while not stop.is_set():
            start = time.monotonic()
            bits = scan()
            # An unchanged sample after the debounce interval must reach ScanInput.
            if bits != last or start - last_at >= .020:
                msg = ('{"type":"scan","bits":"'+bits+'"}\n').encode('ascii')
                if os.write(fd, msg) != len(msg):
                    raise IOError('Short write to panel runner')
                last, last_at = bits, start
            stop.wait(max(0, .003 - (time.monotonic()-start)))
    except Exception as exc:
        errors.append(exc)
        stop.set()


def emit(line):
    data = line + b'\n'
    fd = sys.stdout.fileno()
    while data:
        if not select.select([], [fd], [], .1)[1]:
            raise IOError('Intent consumer stalled')
        written = os.write(fd, data)
        if not written:
            raise IOError('Intent stream closed')
        data = data[written:]


def bridge(scan, leds, screen, state, stop, audio_device=None, audio_routing="stereo_lr", preset_id=None, preset_log=None):
    cmd = ['node', str(HERE/'panel-runner.cjs')]
    if state:
        cmd.append(state)
    if audio_device:
        if not state:
            raise ValueError('Stereo recording requires a state path')
        cmd.append(audio_device)
        cmd.append(audio_routing)
        if preset_id or preset_log:
            cmd.append(preset_id or '')
        if preset_log:
            cmd.append(preset_log)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    errors = []
    worker = threading.Thread(target=scanner, args=(proc,scan,stop,errors),daemon=True)
    old_block = os.get_blocking(sys.stdout.fileno())
    os.set_blocking(sys.stdout.fileno(), False)
    os.set_blocking(proc.stdin.fileno(), False)
    worker.start()
    pending = b''
    deadline = None
    try:
        while True:
            if stop.is_set() and deadline is None:
                worker.join(timeout=1)
                if worker.is_alive():
                    raise RuntimeError('GPIO scan failed to stop')
                proc.stdin.close()   # runner emits note_off/release_offsets on EOF
                deadline = time.monotonic() + 2
            if deadline and time.monotonic()>deadline:
                raise RuntimeError('Panel runner shutdown timeout')
            if not select.select([proc.stdout], [], [], .025)[0]:
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                if pending or deadline is None:
                    raise RuntimeError('Unexpected panel runner EOF')
                break
            pending += chunk
            if len(pending) > 131072:
                raise RuntimeError('Oversized panel runner response')
            *records,pending = pending.split(b'\n')
            newest = None
            for line in records:
                msg = json.loads(line)
                if msg['stream'] in ('intent','proposal'):
                    emit(line)
                elif msg['stream']=='panel':
                    newest = msg
                else:
                    raise ValueError('Unknown runner stream')
            if newest is not None and not stop.is_set():
                leds.apply(newest['tca6408_output'])
                if screen:
                    screen.draw_view(newest)
        if errors:
            raise RuntimeError('Input worker failed') from errors[0]
        if proc.wait(timeout=1):
            raise RuntimeError('Panel runner reported failure')
    finally:
        stop.set()
        worker.join(timeout=1)
        proc.stdin.close()
        proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        os.set_blocking(sys.stdout.fileno(), old_block)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gpiochip',required=True,help='device with label gpio3')
    parser.add_argument('--i2c-bus',required=True,type=int,help='Linux adapter for DT i2c5')
    parser.add_argument('--framebuffer',help='specific 480x320 RGB565 framebuffer')
    parser.add_argument('--fb-name',help='exact independently identified panel driver name')
    parser.add_argument('--audio-device', help='exact stereo ALSA capture PCM')
    parser.add_argument('--audio-routing', choices=['stereo_lr','dry_wet','independent_ab'], default='stereo_lr')
    parser.add_argument('--preset-id', help='user label for the current instrument patch')
    parser.add_argument('--preset-state', help='optional JSON snapshot atomically replaced by the external preset sender')
    parser.add_argument('--state', help='writable panel state file')
    args=parser.parse_args()
    if args.audio_device and not args.state:
        parser.error('--audio-device requires --state')
    if bool(args.framebuffer)!=bool(args.fb_name):
        parser.error('--framebuffer and --fb-name must be specified together')
    stop=threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    check_i2c(args.i2c_bus)
    from smbus2 import SMBus
    with ExitStack() as stack:
        screen=Framebuffer(stack,args.framebuffer,args.fb_name) if args.framebuffer else None
        pins=gpio_lines(stack,args.gpiochip)
        bus=stack.enter_context(SMBus(args.i2c_bus))
        leds=PanelLEDs(lambda reg,val:bus.write_byte_data(TCA,reg,val))
        stack.callback(leds.off)
        bridge(lambda: scan32(*pins), leds, screen, args.state, stop, args.audio_device, args.audio_routing, args.preset_id, args.preset_state)


if __name__=='__main__':
    main()
