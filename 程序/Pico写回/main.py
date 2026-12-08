"""MicroPython on the plug-in RP2040. No outputs are commissioned on first boot."""
from machine import Pin, PWM, UART
from time import ticks_ms, ticks_diff, ticks_add, sleep_ms, sleep_us
import os
import binascii
from control import State, PWM_PINS, decode, packet


class Hardware:
    def __init__(self):
        self.arm_pin = Pin(21, Pin.OUT, value=0)
        self.beat = Pin(20, Pin.OUT, value=0)
        self.route_pin = Pin(19, Pin.OUT, value=0)
        self.seq = Pin(22, Pin.OUT, value=0)
        self.eg = Pin(26, Pin.OUT, value=0)
        self.host = Pin(27, Pin.IN, Pin.PULL_DOWN)
        self.locked = Pin(28, Pin.IN, Pin.PULL_DOWN)
        self.pwms = []
        for gpio in PWM_PINS:
            self.pwms.append(PWM(Pin(gpio), freq=62500, duty_u16=0))

    def ready(self):
        return bool(self.host.value())

    def latched(self):
        return bool(self.locked.value())

    def heartbeat(self):
        self.beat.value(1)
        sleep_us(10)
        self.beat.value(0)

    def arm(self):
        self.arm_pin.value(1)

    def off(self):
        self.arm_pin.value(0)
        self.beat.value(0)
        self.route(False)
        self.pulse(None)
        for pwm in self.pwms:
            pwm.duty_u16(0)

    def write(self, channel, value):
        self.pwms[channel].duty_u16(value)

    def pulse(self, name):
        self.seq.value(int(name == "SEQ"))
        self.eg.value(int(name == "EG"))

    def route(self, enabled):
        self.route_pin.value(int(enabled))


def main():
    hw = Hardware()
    try:
        try:
            from bench_calibration import LIMITS, SLEW_PER_S, PULSE_OUTPUTS, PROFILE_ID
        except ImportError:
            LIMITS = SLEW_PER_S = (0,) * 11
            PULSE_OUTPUTS = {}
            PROFILE_ID = "UNQUALIFIED"
        state = State(LIMITS, SLEW_PER_S, PULSE_OUTPUTS, PROFILE_ID,
                      lambda: binascii.hexlify(os.urandom(8)).decode(), hw)
        uart = UART(0, baudrate=115200, tx=Pin(16), rx=Pin(17), timeout=0, rxbuf=512)
        frame = bytearray()
        discard = False
        while True:
            state.update(ticks_ms(), ticks_diff, ticks_add)
            for c in uart.read(64) or b"":
                if c == 10:
                    if frame and not discard:
                        try:
                            answer = state.command(decode(bytes(frame)), ticks_ms(), ticks_diff, ticks_add)
                        except (ValueError, IndexError, UnicodeError):
                            answer = "REJECT"
                        uart.write(packet(answer))
                    frame = bytearray()
                    discard = False
                elif not discard:
                    if len(frame) >= 127:
                        frame = bytearray()
                        discard = True
                    else:
                        frame.append(c)
            sleep_ms(1)
    finally:
        hw.off()


if __name__ == "__main__":
    main()
