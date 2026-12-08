"""T2.7 Pico protocol, with injectable IO and wrap-safe millisecond clocks."""
TARGETS = ("eg_sustain", "eg_decay", "lpg1_level", "lpg2_level", "pulser_period",
           "mo_index", "mo_freq", "co_pitch", "co_timbre", "eg_attack", "co_wave_mix")
PWM_PINS = (6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 18)
LEASE_MS = 90
PRECHARGE_MS = 70
HEARTBEAT_MS = 20
STATES = ("OFF", "PREP", "ON")


def crc16(data):
    value = 65535
    for byte in data:
        value ^= byte << 8
        for _ in range(8):
            value = ((value << 1) ^ (0x1021 if value & 0x8000 else 0)) & 65535
    return value


def packet(text):
    raw = text.encode("ascii")
    return raw + ("*%04X\n" % crc16(raw)).encode()


def decode(line):
    if len(line) > 128:
        raise ValueError("frame length")
    raw, check = line.rstrip(b"\r\n").rsplit(b"*", 1)
    if len(check) != 4 or int(check, 16) != crc16(raw):
        raise ValueError("checksum")
    return raw.decode("ascii").split(",")


def integers(values, low, high):
    return len(values) == 11 and all(type(v) is int and low <= v <= high for v in values)


class State:
    def __init__(self, limits, slew, pulse_outputs, profile, token, io):
        if not integers(limits, 0, 65535) or not integers(slew, 0, 6553500):
            raise ValueError("calibration")
        if any(limit and not speed for limit, speed in zip(limits, slew)):
            raise ValueError("missing slew rate")
        if not profile or len(profile) > 32 or any(c not in
                "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in profile):
            raise ValueError("profile id")
        if type(pulse_outputs) is not dict or not set(pulse_outputs) <= {"SEQ", "EG", "PULSER"}:
            raise ValueError("pulse output")
        if any(type(width) is not int or not 2 <= width <= 30 for name, width in pulse_outputs.items() if name != "PULSER"):
            raise ValueError("pulse width")
        if "PULSER" in pulse_outputs and pulse_outputs["PULSER"] != 1:
            raise ValueError("route qualifier")
        self.limits = tuple(limits)
        self.slew = tuple(slew)
        self.pulses = dict(pulse_outputs)
        self.profile = profile
        self.token = token
        self.io = io
        self.reset()

    def reset(self):
        self.io.off()
        self.phase = "OFF"
        self.session = self.token()
        self.seq = -1
        self.goal = [0] * 11
        self.actual = [0] * 11
        self.expires = [None] * 11
        self.rem = [0] * 11
        self.last = self.moved = self.start = self.last_beat = None
        self.arm_edge = self.gate_until = self.route_until = None

    def update(self, now, diff, add):
        if self.phase == "OFF":
            return
        if not self.io.ready() or diff(now, self.last) >= LEASE_MS:
            self.reset()
            return
        if self.phase == "ON" and not self.io.latched():
            self.reset()
            return
        if self.last_beat is None or diff(now, self.last_beat) >= HEARTBEAT_MS:
            self.io.heartbeat()
            self.last_beat = now
        if self.phase == "PREP":
            if self.arm_edge is None and diff(now, self.start) >= PRECHARGE_MS:
                self.io.arm()
                self.arm_edge = now
            if self.arm_edge is not None and self.io.latched():
                self.phase = "ON"
                self.moved = now
            elif self.arm_edge is not None and diff(now, self.arm_edge) >= 8:
                self.reset()
            return
        if self.gate_until is not None and diff(now, self.gate_until) >= 0:
            self.io.pulse(None)
            self.gate_until = None
        if self.route_until is not None and diff(now, self.route_until) >= 0:
            self.io.route(False)
            self.route_until = None
        elapsed = max(0, diff(now, self.moved))
        self.moved = now
        for i in range(11):
            if self.expires[i] is not None and diff(now, self.expires[i]) >= 0:
                self.goal[i] = 0
                self.expires[i] = None
            delta = self.goal[i] - self.actual[i]
            if not delta:
                self.rem[i] = 0
                continue
            allowance, self.rem[i] = divmod(self.slew[i] * elapsed + self.rem[i], 1000)
            step = min(abs(delta), allowance)
            if step:
                self.actual[i] += step if delta > 0 else -step
                self.io.write(i, self.actual[i])

    def command(self, cols, now, diff, add):
        self.update(now, diff, add)
        if cols == ["OFF"]:
            self.reset()
            return "OFF"
        if cols == ["HELLO"]:
            return "SESSION," + self.session + "," + self.profile
        if cols == ["STATUS"]:
            return "STATE,%s,%d,%d,%s" % (
                self.phase, self.io.ready(), self.io.latched(), self.profile)
        if len(cols) < 3 or cols[1] != self.session:
            raise ValueError("session")
        seq = int(cols[2])
        if not self.seq < seq <= 2147483647:
            raise ValueError("sequence")
        op = cols[0]
        if op == "ARM" and len(cols) == 4:
            if (self.phase != "OFF" or not self.io.ready() or self.io.latched()
                    or cols[3] != self.profile or not (any(self.limits) or self.pulses)):
                raise ValueError("unqualified")
            self.phase = "PREP"
            self.start = now
        elif op == "KEEP" and len(cols) == 3 and self.phase != "OFF":
            pass
        elif self.phase != "ON":
            raise ValueError("not physically armed")
        elif op == "SET" and len(cols) == 6:
            i, value, ttl = (int(v) for v in cols[3:])
            if not 0 <= i < 11 or not self.limits[i] or not 0 <= value <= self.limits[i] or not 10 <= ttl <= 250:
                raise ValueError("range")
            self.goal[i] = value
            self.expires[i] = add(now, ttl)
        elif op == "PULSE" and len(cols) == 5:
            name, ms = cols[3], int(cols[4])
            if (name not in ("SEQ", "EG") or name not in self.pulses or not 2 <= ms <= self.pulses[name]
                    or self.gate_until is not None or self.route_until is not None and name == "SEQ"):
                raise ValueError("pulse")
            self.io.pulse(name)
            self.gate_until = add(now, ms)
        elif op == "ROUTE" and len(cols) == 4:
            ttl = int(cols[3])
            if "PULSER" not in self.pulses or self.gate_until is not None or not 0 <= ttl <= 250:
                raise ValueError("route")
            self.io.route(ttl != 0)
            self.route_until = add(now, ttl) if ttl else None
        else:
            raise ValueError("opcode")
        self.seq = seq
        self.last = now
        return "OK,%d,%s" % (seq, self.phase)
