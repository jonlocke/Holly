const { spawn } = require('child_process'); const fs = require('fs');
const OUT='.'; fs.mkdirSync(OUT+'/frames_onset',{recursive:true});
const port = 9800 + Math.floor(Math.random() * 200);
const ch = spawn('google-chrome', ['--headless=new','--no-sandbox','--disable-gpu','--ignore-certificate-errors','--autoplay-policy=no-user-gesture-required','--window-size=1280,720','--remote-debugging-port='+port,'--user-data-dir=/tmp/hh6-'+port,'about:blank'], {stdio:'ignore'});
const sleep = (ms)=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  let tabs; for (let i=0;i<40;i++){ try{ tabs=await (await fetch('http://127.0.0.1:'+port+'/json')).json(); break;}catch{await sleep(250);} }
  const ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r);
  let id=0; const pend={}; ws.onmessage=(m)=>{const d=JSON.parse(m.data); if(d.id&&pend[d.id]){pend[d.id](d);delete pend[d.id];}};
  const send=(method,params={})=>new Promise(r=>{const i=++id;pend[i]=r;ws.send(JSON.stringify({id:i,method,params}));});
  const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true,userGesture:true});return r.result?.result?.value ?? r.result?.exceptionDetails?.exception?.description;};
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',{width:1280,height:720,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url:'https://holly.tail967e3e.ts.net/test/?kiosk=1'}); await sleep(6500);
  await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none")');
  const b64 = fs.readFileSync('lip-test.wav').toString('base64');
  await ev('(async()=>{ primeSpeechAudioContextSync(); await unlockAudioPlayback().catch(()=>{}); const bytes=Uint8Array.from(atob("'+b64+'"),c=>c.charCodeAt(0)).buffer; window.__buf=await speechAudioContext.decodeAudioData(bytes); })()');
  const res = await ev('(async()=>{ setAvatarState("smiling"); await new Promise(r=>setTimeout(r,1500));' +
    'const c=document.getElementById("holly-kiosk-canvas"); const marks=[0,100,200,400,700,1100]; const shots=[]; let mi=0; const log=[];' +
    'const t0=performance.now(); window.__t0=t0; const src=speechAudioContext.createBufferSource(); src.buffer=window.__buf; connectSpeechSource(src); startAvatarLipSync(); src.start();' +
    'await new Promise(res=>{ const iv=setInterval(()=>{ const t=performance.now()-t0; const s=HollyHead.state; log.push([Math.round(t),+s.onsetSmile.toFixed(3),+s.smileW.toFixed(3),s.viseme]);' +
    'if(mi<marks.length && t>=marks[mi]){ shots.push({mark:marks[mi], t:Math.round(t), onset:+s.onsetSmile.toFixed(2), smileW:+s.smileW.toFixed(2), viseme:s.viseme, png:c.toDataURL("image/png")}); mi++; }' +
    'if(mi>=marks.length){clearInterval(iv);res();} },8); }); finishAvatarLipSync();' +
    // pause > 2 s then speak again: should retrigger
    'await new Promise(r=>setTimeout(r,2600)); const t1=performance.now(); const src2=speechAudioContext.createBufferSource(); src2.buffer=window.__buf; connectSpeechSource(src2); startAvatarLipSync(); src2.start(); const log2=[];' +
    'await new Promise(res=>{const iv=setInterval(()=>{const t=performance.now()-t1; log2.push([Math.round(t),+HollyHead.state.onsetSmile.toFixed(2)]); if(t>1500){clearInterval(iv);res();}},40);}); finishAvatarLipSync();' +
    'return {shots, log:log.filter((_,i)=>i%3===0), retrigger: log2.filter((_,i)=>i%3===0)}; })()');
  for (const s of res.shots) fs.writeFileSync(OUT+'/frames_onset/onset-'+String(s.mark).padStart(4,'0')+'.png', Buffer.from(s.png.split(',')[1],'base64'));
  console.log(JSON.stringify(res.shots.map(({png,...r})=>r)));
  console.log('trace', JSON.stringify(res.log));
  console.log('retrigger after 2.6s pause', JSON.stringify(res.retrigger));
  ws.close(); ch.kill('SIGKILL'); process.exit(0);
})().catch(e=>{console.error(e); ch.kill('SIGKILL'); process.exit(1);});
