"use strict";
const assert=require("node:assert/strict"),test=require("node:test");
const {Panel, ScanInput, decode}=require("./panel.js");
const press=(p,k,i,n)=>{p.contact(k,i,true,n);p.contact(k,i,false,n+1)};
test("One physical encoder and key have different meanings in both programs",()=>{
 const log=[],p=new Panel(null,e=>log.push(e));p.turn(2,7);press(p,"key",2,10);
 assert.equal(p.scenes[0][2],57);assert.equal(p.scene,2);
 p.select("seq");const before=p.steps[2];p.turn(2,7);press(p,"key",2,20);
 assert.equal(p.pitch[2],67);assert.equal(p.steps[2],!before);p.select("ai");
 assert.equal(p.scene,2);assert.equal(p.scenes[0][2],57);assert.equal(p.scenes[2][2],50);
 assert.ok(log.some(e=>e.type==="ai_parameter"&&e.id==="response"));
});
test("A held key is never reinterpreted across program generations",()=>{
 const p=new Panel();p.contact("key",0,true,0);p.select("seq");p.contact("key",0,true,1);
 p.contact("key",0,false,5);assert.equal(p.steps[0],true);press(p,"key",0,30);
 assert.equal(p.steps[0],false);
});
test("E8 enters launcher, release does not confirm, turning previews, short press selects",()=>{
 const p=new Panel();p.contact("push",7,true,0);p.tick(699);assert.equal(p.menu,null);
 p.tick(700);p.contact("push",7,false,800);assert.equal(p.program,"ai");assert.equal(p.menu,0);
 p.turn(7,1);assert.equal(p.menu,1);press(p,"push",7,850);assert.equal(p.program,"seq");assert.equal(p.menu,null);
});
test("Switching and disabling a sounding step release exactly one note; stalls do not burst",()=>{
 const ev=[],p=new Panel(null,e=>ev.push(e));p.select("seq");press(p,"push",0,0);
 assert.equal(p.sounding,48);press(p,"key",0,2);assert.equal(p.sounding,null);
 p.tick(10000);let n=ev.length;p.tick(15000);assert.ok(ev.length-n<=2);p.select("ai");
 assert.equal(p.playing,false);assert.equal(p.sounding,null);
 assert.equal(ev.filter(e=>e.type==="note_off"&&e.note===48).length,1);
 assert.ok(ev.some(e=>e.type==="release_offsets"&&e.program==="seq"));
});
test("Hold and record do not arm assist; changing programs invalidates runtime state",()=>{
 const ev=[],p=new Panel(null,e=>ev.push(e));press(p,"key",4,1);press(p,"key",5,3);
 assert.equal(p.assist,false);press(p,"key",6,5);press(p,"key",7,7);
 assert.equal(p.hold,false);assert.equal(p.assist,false);assert.equal(p.record,true);
 p.select("seq");p.select("ai");assert.equal(p.record,false);
 assert.equal(ev.filter(e=>e.type==="record_stop").length,1);
});
test("Persistence restores edits while playback/assist remain off; invalid snapshots default",()=>{
 const p=new Panel();p.select("seq");p.turn(7,1000);press(p,"key",1,50);press(p,"push",0,80);
 const saved=p.persist();const q=new Panel(saved);
 assert.equal(q.pitch[7],127);assert.equal(q.steps[1],true);assert.equal(q.playing,false);
 assert.equal(q.program,"seq");assert.equal(q.assist,false);
 const bad=new Panel({version:1,pitch:["oops"]});assert.equal(bad.pitch.length,8);
});
test("Each bit maps to its physical K, switch and AB; active-low keys debounce after startup",()=>{
 for(let i=0;i<8;i++){
  const p=new Panel();p.select("seq");const a=new ScanInput(p),bits="1".repeat(32),before=p.steps[i];
  const offset=(7-i)*4, pattern=(j)=>bits.slice(0,j)+"0"+bits.slice(j+1);
  assert.equal(decode(pattern(offset))[i].key,true);assert.equal(decode(pattern(offset+1))[i].push,true);
  assert.equal(decode(pattern(offset+2))[i].ab,2);assert.equal(decode(pattern(offset+3))[i].ab,1);
  a.sample(bits,0);a.sample(pattern(offset),1);a.sample(bits,3);a.sample(pattern(offset),7);
  a.sample(pattern(offset),18);assert.equal(p.steps[i],before);a.sample(pattern(offset),19);assert.equal(p.steps[i],!before);
 }
});
test("Quadrature yields one detent each way and rejects an invalid two-bit jump",()=>{
 const p=new Panel();p.select("seq");const a=new ScanInput(p),start=p.pitch[0];
 const bits=ab=>"1".repeat(30)+(ab&1)+((ab>>1)&1);
 [3,2,0,1,3].forEach((n,i)=>a.sample(bits(n),i));assert.equal(Math.abs(p.pitch[0]-start),1);
 [1,0,2,3].forEach((n,i)=>a.sample(bits(n),10+i));assert.equal(p.pitch[0],start);
 a.sample(bits(0),25);a.sample(bits(3),26);assert.equal(p.pitch[0],start);
});
test("All eight steps can be independently toggled and retuned; muted steps emit no gates",()=>{
 const log=[],p=new Panel(null,e=>log.push(e));p.select("seq");
 for(let i=0;i<8;i++){const on=p.steps[i];press(p,"key",i,1);assert.equal(p.steps[i],!on);
  if(p.steps[i])press(p,"key",i,3);p.turn(i,1);}
 press(p,"push",0,10);for(let i=1;i<=16;i++)p.tick(11+i*p.stepMs);
 assert.equal(log.filter(e=>e.type==="note_on").length,0);
});
