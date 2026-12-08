"use strict";
const fs=require("node:fs"),path=require("node:path"),readline=require("node:readline");
const {performance}=require("node:perf_hooks"),{spawn}=require("node:child_process");
const {Panel,ScanInput}=require("./panel.js"),{StereoSession}=require("./stereo-session.cjs");
const stateFile=process.argv[2] && path.resolve(process.argv[2]);
const device=process.argv[3];  // Exact, verified ALSA capture PCM, e.g. hw:CARD=...,DEV=0
const routing=process.argv[4]||"stereo_lr";
if(!["stereo_lr","dry_wet","independent_ab"].includes(routing))throw Error("Unknown input routing");
const report=e=>process.stdout.write(JSON.stringify({...e,sent_unix_ms:Date.now()})+"\n");
const store=stateFile?path.dirname(stateFile):null;
if(store)fs.mkdirSync(store,{recursive:true});
if(device&&!store)throw Error("Capture requires an explicit state path");
const capture=store?new StereoSession(path.join(store,"takes"),device||"panel preview"):null;
let state=stateFile&&fs.existsSync(stateFile)?JSON.parse(fs.readFileSync(stateFile)):{};
let panel,input,recorder=null,fresh=0,anchor=null,signature="",closed=false,persisted="";
let preset=process.argv[5]||null,commands={};
const presetLog=process.argv[6];
let previousManifest="",manifestError="";
function refreshPreset(){
  if(!presetLog)return;
  try{
    const raw=fs.readFileSync(presetLog,"utf8");
    if(raw===previousManifest)return;
    const item=JSON.parse(raw);
    if(typeof item.preset!=="string"||!item.preset.trim()||!item.commanded||
       Array.isArray(item.commanded)||typeof item.commanded!=="object"||
       !Object.values(item.commanded).every(Number.isFinite))throw Error("Invalid preset manifest");
    preset=item.preset;commands={...item.commanded};previousManifest=raw;manifestError="";
    if(capture?.take)capture.log({type:"preset_command",preset,commanded:{...commands},source:"sender_manifest"});
  }catch(err){
    if(String(err)!==manifestError)process.stderr.write("Preset state unavailable: "+err.message+"\n");
    if(previousManifest && capture?.take)capture.log({type:"preset_command",preset:null,commanded:{},source:"manifest_lost"});
    previousManifest="";manifestError=String(err);preset=null;commands={};
  }
}
refreshPreset();
function save(){
  if(!stateFile)return;
  const json=JSON.stringify(panel.persist());if(json===persisted)return;
  const tmp=stateFile+"."+process.pid+".partial";fs.writeFileSync(tmp,json);fs.renameSync(tmp,stateFile);persisted=json;
}
function output(event){
  if(event.type==="record_start"){
    if(!recorder || !fresh || performance.now()-fresh>1000){
      panel.record=false;report({stream:"intent",type:"capture_unavailable",program:"ai"});return;
    }
    anchor=null;capture.begin(panel.scene);
    capture.log({type:"scene_snapshot",values:panel.scenes[panel.scene].slice(),preset,routing,commanded:{...commands}});
  }else if(event.type==="record_stop"){
    anchor=null;if(capture)capture.end();
  }else if(capture && capture.take){
    if(event.type==="gesture_anchor")anchor=capture.frames-capture.take.start;
    if(event.type==="gesture_cancel")anchor=null;
    if(event.type==="gesture_label"){
      if(anchor!==null)capture.log({...event,anchor_frame:anchor,start_frame:Math.max(0,anchor-Math.round(event.seconds*48000))});
      anchor=null;
    }else capture.log(event);
  }
  report({stream:"intent",...event,at_ms:performance.now()});
}
panel=new Panel(state,output);input=new ScanInput(panel);
function view(){
  const v=panel.view(),sig=JSON.stringify(v);if(sig===signature)return;signature=sig;
  report({...v,stream:"panel",tca6408_output:v.leds.reduce((m,on,i)=>on?m&~(1<<i):m,255)});
}
function lost(reason){
  if(capture && capture.take)capture.end("capture_interrupted");
  if(capture){capture.history=[];capture.historyBytes=0;capture.trail=Buffer.alloc(0);}
  panel.record=false;panel.label=null;panel.assist=false;anchor=null;fresh=0;
  output({type:"release_offsets",program:panel.program,generation:panel.generation,reason});view();
}
if(device){
  recorder=spawn("arecord",["--fatal-errors","-q","-D",device,"-t","raw","-f","S16_LE","-r","48000","-c","2"],{stdio:["ignore","pipe","inherit"]});
  recorder.stdout.on("data",buf=>{fresh=performance.now();capture.feed(buf)});
  recorder.on("error",e=>{if(!closed){recorder=null;lost(e.message)}});
  recorder.on("close",()=>{recorder=null;if(!closed)lost("ALSA capture ended")});
}
const lines=readline.createInterface({input:process.stdin});
lines.on("line",str=>{
  try {
    const m=JSON.parse(str),now=performance.now();
    if(m.type==="scan")input.sample(m.bits,now);
    else if(m.type==="turn")panel.turn(m.index,m.ticks);
    else if(m.type==="contact"&&typeof m.down==="boolean")panel.contact(m.kind,m.index,m.down,now);
    else if(m.type==="program")panel.select(m.id);
    else if(m.type==="preset_command" && typeof m.preset==="string" && typeof m.target==="string" &&
            Number.isFinite(m.sent_value)) {
      if(preset!==m.preset){preset=m.preset;commands={};}
      commands[m.target]=m.sent_value;
      if(capture && capture.take)capture.log({type:m.type,preset:m.preset,target:m.target,sent_value:m.sent_value});
    }else throw Error("Invalid panel input");
    view();
  }catch(e){process.stderr.write(e.message+"\n")}
});
const clock=setInterval(()=>{const now=performance.now();if(recorder&&fresh&&now-fresh>1000)lost("capture timed out");panel.tick(now);view()},5);
const saver=setInterval(save,500);
const manifestTimer=presetLog?setInterval(refreshPreset,100):null;
function close(){
  if(closed)return;closed=true;clearInterval(clock);clearInterval(saver);if(manifestTimer)clearInterval(manifestTimer);panel.stop();
  if(capture)capture.end("session_close");
  if(recorder)recorder.kill("SIGTERM");
  output({type:"release_offsets",program:panel.program,generation:panel.generation});save();lines.close();
}
lines.on("close",close);for(const s of ["SIGINT","SIGTERM"]) process.on(s,()=>{close();process.stdin.destroy()});view();
