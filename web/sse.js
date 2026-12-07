/** Decode AG-UI JSON events carried by SSE, independently of byte chunk boundaries. */
export class SseDecoder {
  constructor() { this.pending=''; this.id=null; this.data=[]; }
  feed(chunk, final=false) {
    this.pending+=chunk;
    if(this.pending.length>1_000_000) throw Error('이벤트 크기가 너무 커요.');
    const result=[];
    while(true){
      const end=this.pending.search(/[\r\n]/);
      if(end===-1)break;
      const ch=this.pending[end];
      if(ch==='\r' && end===this.pending.length-1 && !final)break;
      const skip=ch==='\r' && this.pending[end+1]==='\n'?2:1;
      const line=this.pending.slice(0,end);
      this.pending=this.pending.slice(end+skip);
      if(!line){
        if(this.data.length) result.push({id:this.id,event:JSON.parse(this.data.join('\n'))});
        this.id=null;this.data=[];
      }else if(!line.startsWith(':')){
        const cut=line.indexOf(':');
        if(cut<0)continue;
        const key=line.slice(0,cut),value=line.slice(cut+1).replace(/^ /,'');
        if(key==='id' && /^\d{1,18}$/.test(value))this.id=value;
        if(key==='data')this.data.push(value);
      }
    }
    if(final && (this.pending || this.data.length))throw Error('연결이 기록 중간에서 끊겼어요.');
    return result;
  }
}
