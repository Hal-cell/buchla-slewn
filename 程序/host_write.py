"""Opt-in Radxa UART commissioning tool for the T2.7 write board."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import select
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / "Pico写回"))
from control import TARGETS, decode, packet

CONFIRM = "BENCH-CALIBRATED"


def count(value, a, b):
    if type(value) is not int or not a <= value <= b:
        raise ValueError("integer out of range %r (%d..%d)" % (value, a, b))
    return value


class Profile:
    def __init__(self, data):
        if (data.get("bench_verified") is not True or not str(data.get("unit") or "").strip()
                or not str(data.get("measurement_record") or "").strip()):
            raise ValueError("missing measured unit, record or bench verification")
        self.limits = [0] * 11
        self.slew = [0] * 11
        for name, row in data.get("targets", {}).items():
            index = TARGETS.index(name)
            self.limits[index] = count(row["max_u16"], 1, 65535)
            self.slew[index] = count(row["slew_per_s"], 1, 6553500)
        self.outputs = data.get("pulse_outputs", {})
        if not isinstance(self.outputs, dict) or set(self.outputs) - {"EG", "SEQ", "PULSER"}:
            raise ValueError("pulse_outputs")
        for key, width in self.outputs.items():
            count(width, 1 if key == "PULSER" else 2, 1 if key == "PULSER" else 30)
        if not any(self.limits) and not self.outputs:
            raise ValueError("empty calibration")
        self.seq = data.get("sequencer")
        if self.seq:
            name = self.seq["trigger"]
            if name not in ("SEQ", "EG") or name not in self.outputs:
                raise ValueError("sequencer trigger not qualified")
            count(self.seq["pulse_ms"], 2, self.outputs[name])
            mode = self.seq["mode"]
            if mode not in ("trigger_only", "pitch_and_trigger"):
                raise ValueError("sequencer mode")
            if mode == "pitch_and_trigger":
                if not self.limits[7] or not self.seq["notes"]:
                    raise ValueError("missing CO pitch calibration")
                count(self.seq["settle_ms"], 1, 150)
                for key, value in self.seq["notes"].items():
                    if str(count(int(key), 0, 127)) != key:
                        raise ValueError("MIDI note")
                    count(value, 0, self.limits[7])
        canonical = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        self.id = "P" + hashlib.sha256(canonical.encode()).hexdigest()[:18]

    def pico_source(self):
        return ("# Generated from the measured per-instrument profile.\nPROFILE_ID = %r\n"
                "LIMITS = %r\nSLEW_PER_S = %r\nPULSE_OUTPUTS = %r\n"
                % (self.id, tuple(self.limits), tuple(self.slew), self.outputs))


class Link:
    def __init__(self, port):
        self.port = port
        self.seq = 0
        self.session = None

    def ask(self, text):
        raw = packet(text)
        if self.port.write(raw) != len(raw):
            raise OSError("short UART write")
        line = self.port.read_until(b"\n", 128)
        if not line.endswith(b"\n"):
            raise OSError("UART reply missing")
        return decode(line)

    def command(self, op, *args):
        self.seq += 1
        reply = self.ask(",".join([op, self.session, str(self.seq)] + list(map(str, args))))
        if len(reply) != 3 or reply[:2] != ["OK", str(self.seq)] or reply[2] not in ("PREP","ON"):
            raise ValueError("%s rejected: %s" % (op, reply))
        return reply[2]

    def arm(self, profile):
        reply = self.ask("HELLO")
        if len(reply) != 3 or reply[0] != "SESSION" or reply[2] != profile.id:
            raise ValueError("Pico and host profiles differ")
        self.session = reply[1]
        if self.command("ARM", profile.id) != "PREP":
            raise ValueError("unexpected arm state")
        for _ in range(12):
            time.sleep(.012)
            if self.command("KEEP") == "ON":
                return
        raise RuntimeError("hardware arm readback timed out")


def hold(link, milliseconds, renew):
    deadline = time.monotonic() + milliseconds / 1000
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        renew(max(10, min(80, math.ceil(remaining * 1000))))
        time.sleep(min(.025, remaining))


def bench_action(args, profile, link):
    if args.action == "set":
        idx = TARGETS.index(args.target)
        value = count(args.duty, 0, profile.limits[idx])
        if not profile.limits[idx]:
            raise ValueError("target absent from calibration")
        hold(link, count(args.hold_ms, 10, 10000), lambda ttl: link.command("SET", idx, value, ttl))
    elif args.action == "route":
        if "PULSER" not in profile.outputs:
            raise ValueError("Pulser route not qualified")
        hold(link, count(args.hold_ms, 10, 10000), lambda ttl: link.command("ROUTE", ttl))
    elif args.action == "pulse":
        width = count(args.width_ms, 2, profile.outputs.get(args.output, 0))
        link.command("PULSE", args.output, width)
        hold(link, width+3, lambda _: link.command("KEEP"))


class PanelBridge:
    def __init__(self, link, profile):
        if not profile.seq:
            raise ValueError("sequencer profile required")
        self.link, self.cfg = link, profile.seq
        self.speed = profile.slew[7]
        self.maximum = profile.limits[7]
        self.generation = None
        self.note = self.code = self.fire_at = self.end_at = None
        self.prev_set = self.last_lease = 0.

    def clear(self):
        if self.code is not None:
            self.link.command("SET", 7, 0, 80)
        self.note = self.code = self.fire_at = self.end_at = None

    def event(self, event, now, wall_ms):
        if event.get("stream") != "intent":
            return True
        op = event.get("type")
        if op in ("release_offsets", "program"):
            return False
        if event.get("program") != "seq" or op not in ("note_on", "note_off"):
            return True
        stamp = event.get("sent_unix_ms")
        if type(stamp) not in (float, int) or not 0 <= wall_ms-stamp <= 40:
            raise ValueError("stale panel input")
        generation = count(event["generation"], 0, 2147483647)
        if self.generation is not None and self.generation != generation:
            return False
        self.generation = generation
        note = count(event["note"], 0, 127)
        if op == "note_off":
            if note == self.note:
                self.clear()
            return True
        self.clear()
        self.note = note
        # A missing note-off expires independently, even if idle KEEP packets continue.
        self.end_at = now + .160
        if self.cfg["mode"] == "pitch_and_trigger":
            code = self.cfg["notes"].get(str(note))
            if code is None:
                self.clear()
                return True
            self.code = code
            self.link.command("SET", 7, code, 80)
            self.prev_set = now
            # Worst-case duty slew from any earlier value within the qualified range.
            self.fire_at = now + self.maximum / self.speed + self.cfg["settle_ms"]/1000
        else:
            self.fire_at = now
        return True

    def tick(self, now):
        if self.end_at is not None and now >= self.end_at:
            self.clear()
        if self.code is not None and now - self.prev_set >= .025:
            self.link.command("SET", 7, self.code, 80)
            self.prev_set = now
        if self.fire_at is not None and now >= self.fire_at:
            if now - self.fire_at <= .015:
                self.link.command("PULSE", self.cfg["trigger"], self.cfg["pulse_ms"])
            self.fire_at = None
        if now - self.last_lease >= .025:
            self.link.command("KEEP")
            self.last_lease = now


def bridge(profile, link):
    fd = sys.stdin.fileno()
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        raise ValueError("bridge requires a live panel pipe on stdin")
    panel = PanelBridge(link, profile)
    pending = b""
    while True:
        if select.select([fd], [], [], .005)[0]:
            chunk = os.read(fd, 4096)
            if not chunk:
                return
            pending += chunk
            if len(pending) > 8192:
                raise ValueError("panel backlog")
            *lines, pending = pending.split(b"\n")
            for line in lines:
                if not panel.event(json.loads(line), time.monotonic(), time.time()*1000):
                    return
        panel.tick(time.monotonic())


def parse():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--confirm", help="required for a live session: "+CONFIRM)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("off")
    sub.add_parser("build-config")
    s = sub.add_parser("set")
    s.add_argument("target", choices=TARGETS)
    s.add_argument("duty", type=int)
    s.add_argument("--hold-ms", type=int, required=True)
    s = sub.add_parser("pulse")
    s.add_argument("output", choices=("SEQ", "EG"))
    s.add_argument("width_ms", type=int)
    sub.add_parser("route").add_argument("--hold-ms", type=int, required=True)
    sub.add_parser("bridge")
    return parser.parse_args()


def main():
    args = parse()
    profile = Profile(json.loads(args.profile.read_text())) if args.profile else None
    if args.action == "build-config":
        if profile is None:
            raise ValueError("--profile is required")
        print(profile.pico_source(), end="")
        return
    if not args.port:
        raise ValueError("identify the UART device and supply --port")
    live = args.action not in ("status","off")
    if live and (profile is None or args.confirm != CONFIRM):
        raise ValueError("explicit confirmation and qualified profile required")
    import serial
    with serial.Serial(args.port, 115200, timeout=.045, write_timeout=.04, exclusive=True) as port:
        port.reset_input_buffer()
        link = Link(port)
        if not live:
            print(",".join(link.ask(args.action.upper())))
            return
        try:
            link.arm(profile)
            print("Hardware armed; profile "+profile.id, file=sys.stderr)
            if args.action == "bridge":
                bridge(profile, link)
            else:
                bench_action(args, profile, link)
        finally:
            if link.ask("OFF") != ["OFF"]:
                raise OSError("OFF not acknowledged; check the physical permit")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, RuntimeError, ImportError) as exc:
        sys.exit(str(exc))
