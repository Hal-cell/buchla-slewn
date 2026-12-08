"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const { StereoSession, RATE } = require("./stereo-session.cjs");
const { Panel } = require("./panel.js");

test("interleaved samples survive irregular USB reads, pre-roll, and final header rewrite", t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "slewn-test-"));
  t.after(() => fs.rmSync(root,{recursive:true,force:true}));
  const frames = 3*RATE, b = Buffer.alloc(frames*4);
  for(let i=0;i<frames;i++){b.writeInt16LE(2500+i%700,4*i);b.writeInt16LE(-3500-i%350,4*i+2);}
  const s = new StereoSession(root,"fixture");
  const split = Math.floor(2.5*RATE)*4;
  s.feed(b.subarray(0,split-3));s.feed(b.subarray(split-3,split));
  s.begin(0);s.feed(b.subarray(split,split+7));s.feed(b.subarray(split+7));s.end();
  const w = fs.readFileSync(path.join(s.lastTake,"stereo.wav"));
  assert.equal(w.readUInt16LE(22),2);assert.equal(w.readUInt32LE(24),48000);
  assert.equal(w.readUInt32LE(40),w.length-44);assert.equal(w.readUInt32LE(4),w.length-8);
  assert.deepEqual(w.subarray(44),b.subarray(split-2*RATE*4));
  const marks = fs.readFileSync(path.join(s.lastTake,"events.jsonl"),"utf8").trim().split("\n").map(JSON.parse);
  assert.equal(marks[0].pre_roll_frames,2*RATE);
  assert.equal(marks.at(-1).frame,w.readUInt32LE(40)/4);
});

test("panel labels the preceding gesture on the sample timeline and K8 releases during annotation", () => {
  const events=[],p = new Panel(null,e=>events.push(e));
  const press = (kind,i) => {p.contact(kind,i,true,100);p.contact(kind,i,false,200);};
  press("key",4);press("push",0);assert.deepEqual(p.view().annotation,["co_timbre","up","small","2 s"]);
  p.turn(0,1);p.turn(1,-1);p.turn(2,1);p.turn(3,-2);
  press("key",7);press("push",7);
  assert.deepEqual(events.map(e=>e.type),["record_start","gesture_anchor","release_offsets","gesture_label"]);
  const x=events.at(-1);assert.deepEqual([x.target,x.direction,x.amount,x.seconds],["mo_index","down","medium",.5]);
  assert.equal(p.view().annotation,null);
});
