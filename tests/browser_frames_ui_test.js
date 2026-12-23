/* Real frame preparation against delayed and failed image loads. */
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync('puppy/static/app.js', 'utf8');
const start = source.indexOf('class BrowserView {');
const end = source.indexOf('\n/* ================= ', start);
const loads = [], released = [], presented = [], urls = new Set();
let active = 0, maxActive = 0;
class Image {
  constructor() {
    this.style={cursor:''};this.classList={add:()=>{}};
  }
  set src(url) {
    this.id=url.slice(5);active++;maxActive=Math.max(maxActive,active);loads.push(this);
  }
  replaceWith(image) { presented.push(image.id); }
  // Waiting for decode() after load can add a refresh interval. A loaded
  // replacement must be presented without that additional promise barrier.
  decode() { return new Promise(()=>{}); }
}
const sockets = [];
class WebSocket {
  constructor(url) { this.url=url;this.readyState=1;this.bufferedAmount=0;this.sent=[];sockets.push(this); }
  send(text) { this.sent.push(JSON.parse(text)); }
  close() { this.readyState=3; }
}
WebSocket.OPEN=1;
const context = vm.createContext({
  WebSocket, wsUrl:(bid,path)=>path, backendConnectionAllowed:()=>true,
  noteRemoteSocketReachable:()=>{}, remoteStoppingMessage:()=>'',
  Blob: class { constructor(parts) { this.id=parts[0]; } }, Image,
  URL: {
    createObjectURL(blob) { const url='blob:'+blob.id;urls.add(url);return url; },
    revokeObjectURL(url) { urls.delete(url);released.push(url.slice(5)); },
  },
});
vm.runInContext(source.slice(start,end)+';this.View=BrowserView;',context);
const screen=new Image();screen.className='br-screen';screen.style.cursor='text';
const v=Object.assign(Object.create(context.View.prototype), {
  pendingFrame:null,preparingFrame:false,frameEpoch:0,closed:false,viewerActive:true,
  draws:0,screen,recordFrame(){this.draws++;},clearDead(){},
});
const settle=()=>new Promise(resolve=>setImmediate(resolve));
async function finish(fail=false) {
  const image=loads.shift();active--;
  if(fail)image.onerror(new Error('bad JPEG'));else image.onload();
  await settle();
}
(async()=>{
  v.showFrame('first');v.showFrame('obsolete');v.showFrame('latest');
  assert.equal(loads.length,1,'one preparation at a time');
  assert.equal(v.draws,0,'arrivals do not count as presented frames');
  assert.equal(v.screen,screen,'old image stays visible until the new image loads');
  await finish();
  assert.deepEqual(presented,['first']);assert.equal(loads[0].id,'latest');
  await finish();
  assert.deepEqual(presented,['first','latest']);
  assert.deepEqual(released,['first','latest']);assert.equal(urls.size,0);
  assert.equal(v.screen.style.cursor,'text');assert.equal(v.screen.className,'br-screen');
  assert.equal(v.screen.draggable,false);assert.equal(v.screen.alt,'');
  assert.equal(maxActive,1);assert.equal(v.preparingFrame,false);
  v.showFrame('corrupt');v.showFrame('recovery');
  await finish(true);assert.equal(presented.at(-1),'latest');
  await finish();assert.equal(presented.at(-1),'recovery');
  assert.equal(v.draws,3);assert.equal(urls.size,0);
  for(const reason of ['hide','reconnect','close']) {
    v.closed=false;v.viewerActive=true;
    v.showFrame(reason);v.showFrame('queued-'+reason);
    const before=v.draws;v.resetFrames();
    if(reason==='hide')v.viewerActive=false;
    if(reason==='close')v.closed=true;
    await finish();
    assert.equal(v.draws,before,'late image after '+reason+' cannot be presented');
    assert.equal(loads.length,0);assert.equal(urls.size,0);
    assert.equal(released.at(-1),reason);
  }
  v.closed=false;v.viewerActive=true;
  v.showFrame('old-connection');v.resetFrames();v.showFrame('new-connection');
  await finish();assert.equal(loads[0].id,'new-connection');
  await finish();assert.equal(presented.at(-1),'new-connection');
  assert.equal(urls.size,0);assert.equal(v.preparingFrame,false);
  /* The node paces its frames by the console's answers: to each mark at once,
     and to a frame as soon as it is here, drawn or not. */
  const shown=[],live=Object.assign(Object.create(context.View.prototype),{
    closed:false,ws:null,tab:{bid:0,browserId:'A1B2'},connectionSequence:0,
    clearReconnect(){},resetFrames(){},resetContinuousInput(){},resetCursor(){},
    clearDead(){},setLoading(){},queueCursor(){},showFrame(data){shown.push(data);},
    urlInput:{},backBtn:{},
  });
  const connected=()=>{live.ws=null;live.connect();const ws=sockets.at(-1);
    return [ws,data=>ws.onmessage({data:typeof data==='string'?data:JSON.stringify(data)}),
      name=>ws.onmessage({data:{frame:name}})];};
  let [ws,text,frame]=connected();
  frame('from a node without marks');
  assert.equal(ws.sent.length,0,'a node that marks nothing is answered nothing');
  text({type:'frame_mark',id:7});
  assert.deepEqual(ws.sent,[{type:'frame_mark',id:7}]);
  text({type:'status',url:'about:blank'});
  frame('seven');
  assert.deepEqual(ws.sent.slice(1),[{type:'frame_ack',id:7}],'a message between them changes nothing');
  frame('unmarked');
  assert.equal(ws.sent.length,2,'a mark is of one frame');
  assert.equal(shown.length,3,'every frame is shown');
  text({type:'frame_mark',id:8});
  const old=ws;[ws,text,frame]=connected();
  frame('another connection');
  assert.equal(old.sent.length,3);assert.equal(ws.sent.length,0,'a mark belongs to its connection');
  console.log('PASS: bounded latest-frame loading, answered marks and frames, presented FPS, error recovery, hide/reconnect/close, URL cleanup and cursor preservation');
})().catch(error=>{console.error(error);process.exitCode=1;});
