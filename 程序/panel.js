/* Shared panel state for the Radxa event adapter and the offline browser preview. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.SlewnPanel = factory();
})(globalThis, function () {
  "use strict";
  const programs = ["ai", "seq"];
  const aiControls = [
    ["depth", "Depth", "干预量"], ["variation", "Variation", "变化范围"],
    ["response", "Response", "响应速度"], ["glide", "Glide", "平滑时间"],
    ["pitchRange", "Pitch range", "音高范围"], ["toneRange", "Tone range", "音色范围"],
    ["density", "Density", "动作密度"], ["memory", "Memory", "历史权重"]
  ];
  const targets = ["co_timbre","mo_index","eg_decay","eg_attack","eg_sustain","lpg1_level","lpg2_level","pulser_period","mo_freq","co_pitch","co_wave_mix","reverb","master_volume","other"];
  const amounts = ["small","medium","large"];
  const durations = [.25,.5,1,2,4,8];
  const aiKeys = ["Scene A", "Scene B", "Scene C", "Scene D", "Record", "Hold AI", "Assist", "Bypass"];
  const initialMacros = [15, 20, 50, 55, 10, 20, 30, 50];
  const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
  const validInts = (a, lo, hi) => Array.isArray(a) && a.length === 8 &&
    a.every(n => Number.isInteger(n) && n >= lo && n <= hi);
  const validScene = n => Number.isInteger(n) && n >= 0 && n < 4;
  function noteName(n) { return ["C","C♯","D","D♯","E","F","F♯","G","G♯","A","A♯","B"][n % 12] + (Math.floor(n / 12) - 1); }

  class Panel {
    constructor(saved, emit = () => {}) {
      const s = saved && saved.version === 1 ? saved : {};
      this.scene = validScene(s.scene) ? s.scene : 0;
      this.scenes = Array.isArray(s.scenes) && s.scenes.length === 4 && s.scenes.every(a => validInts(a, 0, 100)) ?
        s.scenes.map(a => a.slice()) : Array.from({length: 4}, () => initialMacros.slice());
      this.pitch = validInts(s.pitch, 0, 127) ? s.pitch.slice() : [48, 55, 60, 62, 63, 67, 65, 55];
      this.steps = Array.isArray(s.steps) && s.steps.length === 8 && s.steps.every(x => typeof x === "boolean") ?
        s.steps.slice() : [true, false, true, false, true, true, false, true];
      this.program = programs.includes(s.program) ? s.program : "ai";
      this.emit = emit;
      this.held = new Map();
      this.menu = null;
      this.label = null;
      this.generation = 0;
      this.record = this.assist = this.hold = this.playing = false;
      this.sounding = this.cursor = null;
      this.stepMs = 60000 / 112 / 4;
      this.nextStep = this.gateOff = Infinity;
    }
    persist() {
      return {version:1, program:this.program, scene:this.scene, scenes:this.scenes.map(a=>a.slice()),
        pitch:this.pitch.slice(), steps:this.steps.slice()};
    }
    event(type, data={}) { this.emit(Object.assign({type, program:this.program, generation:this.generation}, data)); }
    clearGate() {
      if (this.sounding !== null) this.event("note_off", {note:this.sounding});
      this.sounding = null;
      this.gateOff = Infinity;
    }
    stop() {
      this.clearGate();
      this.playing = false;
      this.cursor = null;
      this.nextStep = Infinity;
    }
    select(id) {
      if (!programs.includes(id)) return;
      this.menu = null;
      if (id === this.program) return;
      this.stop();
      this.label = null;
      if (this.record) this.event("record_stop");
      this.event("release_offsets");
      this.hold = this.record = this.assist = false;
      this.program = id;
      this.generation++;
      this.event("program");
      // Held contacts remain registered until release. No held event can cross generations.
    }
    turn(i, detents) {
      if (!Number.isInteger(i) || i < 0 || i >= 8 || !Number.isInteger(detents) || detents === 0) return;
      if (this.label) {
        const fields=["target","direction","amount","duration"], limits=[targets.length-1,1,2,durations.length-1];
        if(i<fields.length) this.label[fields[i]]=clamp(this.label[fields[i]]+detents,0,limits[i]);
        return;
      }
      if (this.menu !== null) {
        if (i === 7) this.menu = clamp(this.menu + detents, 0, programs.length - 1);
        return;
      }
      if (this.program === "ai") {
        const row = this.scenes[this.scene];
        row[i] = clamp(row[i] + detents, 0, 100);
        this.event("ai_parameter", {id:aiControls[i][0], value:row[i] / 100});
      } else {
        this.pitch[i] = clamp(this.pitch[i] + detents, 0, 127);
        this.event("step_edit", {step:i, note:this.pitch[i], on:this.steps[i]});
      }
    }
    contact(kind, i, down, now) {
      if (!["key","push"].includes(kind) || !Number.isInteger(i) || i < 0 || i >= 8 || !Number.isFinite(now)) return;
      const id = kind + i;
      const press = this.held.get(id);
      if (!down) {
        if (!press) return;
        this.held.delete(id);
        if (press.generation !== this.generation || kind !== "push" || press.consumed) return;
        if(this.label) {
          if(i===7){
            const v=this.label;
            this.event("gesture_label",{target:targets[v.target],direction:v.direction?"up":"down",amount:amounts[v.amount],seconds:durations[v.duration]});
            this.label=null;
          }else if(i===6){this.event("gesture_cancel");this.label=null;}
          return;
        }
        if (this.menu !== null) {
          if (i === 7) this.select(programs[this.menu]);
          return;
        }
        if (i === 7 && now - press.time >= 700) {
          this.menu = programs.indexOf(this.program);
        } else if (this.program==="ai" && this.record && i===0) {
          this.event("gesture_anchor");this.label={target:0,direction:1,amount:0,duration:3};
        } else if (this.program === "seq" && i === 0) {
          if (this.playing) this.stop();
          else { this.playing = true; this.nextStep = now; this.tick(now); }
        }
        return;
      }
      if (press) return;
      this.held.set(id,{time:now, generation:this.generation, consumed:false});
      if(this.label && kind==="key" && i===7){this.assist=this.hold=false;this.event("release_offsets");return;}
      if (this.label || this.menu !== null || kind === "push") return;
      if (this.program === "seq") {
        this.steps[i] = !this.steps[i];
        if (this.cursor === i && !this.steps[i]) this.clearGate();
        this.event("step_edit", {step:i, note:this.pitch[i], on:this.steps[i]});
      } else if (i < 4) {
        this.scene = i; this.event("ai_scene", {scene:i, values:this.scenes[i].slice()});
      } else if (i === 4) {
        this.record = !this.record; this.event(this.record ? "record_start" : "record_stop");
      } else if (i === 5) {
        this.hold = !this.hold; this.event("hold_ai", {on:this.hold});
      } else if (i === 6) {
        this.assist = !this.assist; this.event(this.assist ? "request_assist" : "release_offsets");
      } else {
        this.assist = this.hold = false; this.event("release_offsets");
      }
    }
    tick(now) {
      const m = this.held.get("push7");
      if (!this.label && this.menu === null && m && !m.consumed && m.generation === this.generation && now-m.time >= 700) {
        this.menu = programs.indexOf(this.program); m.consumed = true;
      }
      if (!this.playing) return;
      if (now >= this.gateOff) this.clearGate();
      if (now < this.nextStep) return;
      // Skip missed steps after stalls. Never burst queued notes or replay stale gates.
      const skipped = Math.floor((now-this.nextStep)/this.stepMs);
      const edge = this.nextStep + skipped*this.stepMs;
      this.cursor = ((this.cursor === null ? -1 : this.cursor) + skipped + 1) % 8;
      this.nextStep = edge + this.stepMs;
      this.clearGate();
      if (this.steps[this.cursor] && now < edge + this.stepMs/2) {
        this.sounding = this.pitch[this.cursor]; this.gateOff = edge + this.stepMs/2;
        this.event("note_on",{note:this.sounding,step:this.cursor});
      }
    }
    view() {
      const ai = this.program === "ai";
      const annotation=this.label ? [targets[this.label.target],this.label.direction?"up":"down",amounts[this.label.amount],durations[this.label.duration]+" s"] : null;
      return {program:this.program, menu:this.menu, annotation,scene:this.scene, playing:this.playing, cursor:this.cursor,
        enc:ai? aiControls.map((c,i)=>({label:c[1],value:this.scenes[this.scene][i]+"%",fraction:this.scenes[this.scene][i]/100})) :
          this.pitch.map((n,i)=>({label:"Step "+(i+1),value:noteName(n),fraction:n/127})),
        keys:ai?aiKeys.slice():this.steps.map((_,i)=>"Step "+(i+1)),
        leds:ai?[0,1,2,3].map(i=>i===this.scene).concat([this.record,this.hold,this.assist,!this.assist]):this.steps.slice()};
    }
  }
  function decode(scan) {
    if (typeof scan!=="string" || !/^[01]{32}$/.test(scan)) throw Error("Expected 32 raw QH samples");
    return Array.from({length:8},(_,i)=>{
      const p=(7-i)*4;
      return {key:scan[p]==="0", push:scan[p+1]==="0", ab:(Number(scan[p+3])<<1)|Number(scan[p+2])};
    });
  }
  // Pass debounced contacts or use this adapter for raw 74HC165 scan samples.
  class ScanInput {
    constructor(panel, polarity=1, edges=4) {
      if (![1,-1].includes(polarity) || ![1,2,4].includes(edges)) throw Error("Invalid encoder configuration");
      this.panel=panel; this.polarity=polarity; this.edges=edges; this.slots=null;
    }
    sample(bits, now) {
      const row=decode(bits);
      if (!this.slots) {
        this.slots=row.map(v=>({ab:v.ab,part:0, contacts:Object.fromEntries(["key","push"].map(k=>[k,{raw:v[k],stable:v[k],at:now}]))}));
        return;
      }
      const quad=[0,-1,1,0,1,0,0,-1,-1,0,0,1,0,1,-1,0];
      row.forEach((v,i)=>{
        const s=this.slots[i];
        if ((s.ab ^ v.ab)===3) s.part=0;
        else s.part+=quad[(s.ab<<2)|v.ab];
        s.ab=v.ab;
        if (Math.abs(s.part)>=this.edges) { this.panel.turn(i,Math.sign(s.part)*this.polarity); s.part=0; }
        for (const k of ["key","push"]) {
          const c=s.contacts[k];
          if (v[k]!==c.raw) { c.raw=v[k]; c.at=now; }
          if (c.raw!==c.stable && now-c.at>=12) {
            c.stable=c.raw; this.panel.contact(k,i,c.stable,now);
          }
        }
      });
    }
  }
  return {Panel, ScanInput, decode, programs, aiControls, noteName};
});
