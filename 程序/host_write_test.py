"""Offline tests for the GPIO state model and host. No instrument or serial device needed."""
import unittest
from host_write import Profile, Link, PanelBridge, decode, packet
from control import State


class IO:
    def __init__(self):
        self.power = self.permit = True
        self.lat = False
        self.edges = 0
        self.duty = [0] * 11
        self.gates = []
        self.routing = False

    def ready(self): return self.power
    def latched(self): return self.lat
    def heartbeat(self): self.edges += 1
    def arm(self): self.lat = self.power and self.permit and self.edges >= 2
    def write(self, i, val): self.duty[i] = val
    def pulse(self, name): self.gates.append(name)
    def route(self, enabled): self.routing = enabled
    def off(self):
        self.duty = [0] * 11
        self.gates.append(None)
        self.routing = False
        self.lat = False


def diff(a, b): return (a-b+2048) % 4096 - 2048
def plus(a, b): return (a+b) % 4096


class Protocol(unittest.TestCase):
    def setUp(self):
        self.io = IO()
        self.tokens = iter("ABCDEFGH")
        limits = [0] * 11
        speeds = [0] * 11
        limits[7], speeds[7] = 600, 2000
        self.st = State(limits, speeds, {"EG":8, "SEQ":6, "PULSER":1},
                        "T27", lambda:next(self.tokens), self.io)
        self.start = 4060  # Every arm crosses the host clock's simulated wrap.

    def op(self, op, ms, seq, *args):
        return self.st.command([op, self.st.session, str(seq)]+list(map(str,args)),
                               plus(self.start,ms), diff, plus)

    def tick(self, ms):
        self.st.update(plus(self.start,ms), diff, plus)

    def armed(self):
        self.assertEqual(self.op("ARM",0,0,"T27"),"OK,0,PREP")
        self.assertEqual(self.op("KEEP",30,1),"OK,1,PREP")
        self.assertEqual(self.op("KEEP",70,2),"OK,2,ON")

    def test_readback_and_stale_generation(self):
        self.armed()
        self.op("SET",72,3,7,400,80)
        self.tick(90)
        self.assertEqual(self.io.duty[7],36)
        old = self.st.session
        self.io.lat = False
        self.tick(91)
        self.assertEqual(self.st.phase,"OFF")
        self.assertEqual(self.io.duty[7],0)
        with self.assertRaises(ValueError):
            self.st.command(["KEEP",old,"5"],plus(self.start,92),diff,plus)

    def test_bad_arming_conditions(self):
        self.io.permit = False
        self.op("ARM",0,0,"T27")
        self.tick(30)
        self.tick(70)
        with self.assertRaises(ValueError):
            self.op("PULSE",72,1,"EG",2)
        self.tick(79)
        self.assertEqual(self.st.phase,"OFF")

    def test_time_slew_and_expired_target(self):
        self.armed()
        self.op("SET",70,3,7,600,50)
        self.tick(80)
        for _ in range(25): self.tick(80)
        self.assertEqual(self.io.duty[7],20)
        self.tick(100)
        self.op("KEEP",115,4)
        self.assertEqual(self.io.duty[7],90)
        self.tick(125)
        self.assertLess(self.io.duty[7],90)
        self.tick(179)
        self.assertEqual(self.io.duty[7],0)
        self.op("KEEP",180,5)
        self.tick(270)
        self.assertEqual(self.st.phase,"OFF")

    def test_gate_mutual_exclusion_and_maximum_width(self):
        self.armed()
        self.op("ROUTE",71,3,50)
        with self.assertRaises(ValueError): self.op("PULSE",72,4,"SEQ",4)
        self.op("ROUTE",73,4,0)
        with self.assertRaises(ValueError): self.op("PULSE",74,5,"EG",9)
        self.op("PULSE",75,5,"EG",7)
        self.assertEqual(self.io.gates[-1],"EG")
        self.tick(82)
        self.assertIsNone(self.io.gates[-1])
        with self.assertRaises(ValueError): self.op("PULSE",83,5,"EG",4)

    def test_rejected_messages_and_power_cut(self):
        self.armed()
        with self.assertRaises(ValueError): self.op("SET",71,3,7,601,50)
        with self.assertRaises(ValueError): self.op("SET",71,3,0,0,50)
        with self.assertRaises(ValueError): decode(packet("HELLO").replace(b"HELLO",b"CELLO"))
        self.io.power = False
        self.tick(72)
        self.assertEqual(self.st.phase,"OFF")

    def test_default_closed(self):
        stock=State((0,)*11,(0,)*11,{},"UNQUALIFIED",lambda:"stock",self.io)
        with self.assertRaises(ValueError):
            stock.command(["ARM","stock","1","UNQUALIFIED"],0,diff,plus)


class MockLink:
    def __init__(self): self.ops=[]
    def command(self,*args): self.ops.append(args); return "ON"


class Host(unittest.TestCase):
    def setUp(self):
        self.data={"bench_verified":True,"unit":"fake","measurement_record":"simulation",
                   "targets":{"co_pitch":{"max_u16":100,"slew_per_s":20000}},
                   "pulse_outputs":{"EG":5},
                   "sequencer":{"mode":"pitch_and_trigger","trigger":"EG","pulse_ms":5,
                                "notes":{"60":75},"settle_ms":10}}
        self.profile=Profile(self.data);self.link=MockLink();self.p=PanelBridge(self.link,self.profile)
        self.msg={"stream":"intent","type":"note_on","program":"seq","generation":0,
                  "sent_unix_ms":2000,"note":60}

    def test_command_and_pitch_settling(self):
        self.p.event(self.msg,1,2010)
        self.p.tick(1.010)
        self.assertNotIn(("PULSE","EG",5),self.link.ops)
        self.p.tick(1.016)
        self.assertIn(("PULSE","EG",5),self.link.ops)
        self.p.tick(1.2)
        self.assertIn(("SET",7,0,80),self.link.ops)

    def test_rejects_replay_and_skips_uncalibrated_notes(self):
        with self.assertRaises(ValueError): self.p.event(self.msg,1,2050)
        self.p.event(dict(self.msg,note=62),1,2003);self.p.tick(1.04)
        self.assertFalse(any(op[0] in ("PULSE","SET") for op in self.link.ops))
        self.assertFalse(self.p.event(dict(self.msg,type="release_offsets"),1.1,2003))
        with self.assertRaises(ValueError):Profile(dict(self.data,bench_verified=False))

    def test_release_before_settle(self):
        self.p.event(self.msg,1,2003)
        self.p.event(dict(self.msg,type="note_off"),1.008,2010)
        self.p.tick(1.018)
        self.assertNotIn(("PULSE","EG",5),self.link.ops)

    def test_hash_changes_with_calibration(self):
        self.data["targets"]["co_pitch"]["max_u16"]=101
        self.assertNotEqual(self.profile.id,Profile(self.data).id)
        self.assertIn(self.profile.id,self.profile.pico_source())


if __name__=="__main__": unittest.main()
