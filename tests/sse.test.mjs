import test from 'node:test';
import assert from 'node:assert/strict';
import {SseDecoder} from '../web/sse.js';

test('CRLF frames and JSON survive every possible chunk boundary',()=>{
 const wire=': comment\r\nid: 4\r\ndata: {"type":\r\ndata: "RUN_STARTED"}\r\n\r\nid: 5\ndata: {"type":"RUN_FINISHED"}\n\n';
 for(let i=0;i<=wire.length;i++){
   const d=new SseDecoder();
   assert.deepEqual([...d.feed(wire.slice(0,i)),...d.feed(wire.slice(i),true)],[
      {id:'4',event:{type:'RUN_STARTED'}},{id:'5',event:{type:'RUN_FINISHED'}}]);
 }
});
test('a stream with an incomplete event is detected',()=>{
 const d=new SseDecoder();
 assert.throws(()=>d.feed('id: 4\ndata: {',true));
});
