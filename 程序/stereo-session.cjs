"use strict";
const fs=require("node:fs"),path=require("node:path");
const RATE=48000,FRAME=4,PRE=2*RATE*FRAME;
function header(n){
  const h=Buffer.alloc(44);h.write("RIFF");h.writeUInt32LE(36+n,4);h.write("WAVEfmt ",8);
  h.writeUInt32LE(16,16);h.writeUInt16LE(1,20);h.writeUInt16LE(2,22);h.writeUInt32LE(RATE,24);
  h.writeUInt32LE(RATE*FRAME,28);h.writeUInt16LE(FRAME,32);h.writeUInt16LE(16,34);h.write("data",36);h.writeUInt32LE(n,40);
  return h;
}
function write(fd, buf, at=null){
  let n=0;
  while(n<buf.length){
    const count=fs.writeSync(fd,buf,n,buf.length-n,at===null?null:at+n);
    if(!count)throw Error("short write");n+=count;
  }
}
class StereoSession {
  constructor(root,source){
    this.root=root;this.source=source;this.trail=Buffer.alloc(0);this.history=[];this.historyBytes=0;
    this.take=null;this.frames=0;this.lastTake=null;
  }
  feed(chunk){
    if(this.trail.length)chunk=Buffer.concat([this.trail,chunk]);
    const size=chunk.length-chunk.length%FRAME;
    this.trail=chunk.subarray(size);
    if(!size)return;
    const audio=chunk.subarray(0,size);
    if(this.take)this.append(audio);
    this.frames+=size/FRAME;
    this.history.push(audio);this.historyBytes+=size;
    while(this.historyBytes>PRE){
      const skip=Math.min(this.historyBytes-PRE,this.history[0].length);
      if(skip===this.history[0].length)this.history.shift();else this.history[0]=this.history[0].subarray(skip);
      this.historyBytes-=skip;
    }
  }
  append(audio){
    if(this.take.bytes+audio.length>0xffffffff-36)throw Error("WAV limit reached. End the session.");
    write(this.take.audio,audio);this.take.bytes+=audio.length;
  }
  begin(scene){
    if(this.take)return;
    fs.mkdirSync(this.root,{recursive:true});
    const dir=fs.mkdtempSync(path.join(this.root,"take-"+Date.now()+"-"));
    const audio=fs.openSync(path.join(dir,"stereo.partial"),"wx");
    let events;
    try{events=fs.openSync(path.join(dir,"events.jsonl"),"wx");}catch(e){fs.closeSync(audio);throw e;}
    this.take={dir,audio,events,bytes:0,start:this.frames-this.historyBytes/FRAME};
    write(audio,header(0));
    for(const block of this.history)this.append(block);
    this.log({type:"record_start",source:this.source,scene,rate:RATE,channels:["A","B"],pre_roll_frames:this.historyBytes/FRAME});
  }
  log(event){
    if(this.take)write(this.take.events,Buffer.from(JSON.stringify({...event,frame:this.frames-this.take.start})+"\n"));
  }
  end(reason="record_stop"){
    if(!this.take)return;
    this.log({type:reason});
    const t=this.take;
    try{
      write(t.audio,header(t.bytes),0);
      fs.fsyncSync(t.audio);fs.fsyncSync(t.events);
    }finally{fs.closeSync(t.audio);fs.closeSync(t.events);this.take=null;}
    fs.renameSync(path.join(t.dir,"stereo.partial"),path.join(t.dir,"stereo.wav"));this.lastTake=t.dir;
  }
}
module.exports={StereoSession,RATE};
