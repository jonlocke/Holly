const { spawn } = require('child_process'); const fs = require('fs');
const OUT='.';
const port = 9900 + Math.floor(Math.random() * 200);
const ch = spawn('google-chrome', ['--headless=new','--no-sandbox','--disable-gpu','--ignore-certificate-errors','--autoplay-policy=no-user-gesture-required','--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream','--window-size=1280,720','--remote-debugging-port='+port,'--user-data-dir=/tmp/hh7-'+port,'about:blank'], {stdio:'ignore'});
const sleep = (ms)=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  let tabs; for (let i=0;i<40;i++){ try{ tabs=await (await fetch('http://127.0.0.1:'+port+'/json')).json(); break;}catch{await sleep(250);} }
  const ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r);
  let id=0; const pend={}; const errs=[]; ws.onmessage=(m)=>{const d=JSON.parse(m.data); if(d.id&&pend[d.id]){pend[d.id](d);delete pend[d.id];} if(d.method==='Runtime.exceptionThrown') errs.push(JSON.stringify(d.params.exceptionDetails).slice(0,250));};
  const send=(method,params={})=>new Promise(r=>{const i=++id;pend[i]=r;ws.send(JSON.stringify({id:i,method,params}));});
  const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true,userGesture:true});return r.result?.result?.value ?? r.result?.exceptionDetails?.exception?.description;};
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',{width:1280,height:720,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url:'https://holly.tail967e3e.ts.net/test/?kiosk=1'}); await sleep(6500);
  await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none")');
  const out={};
  out.api = await ev('JSON.stringify({greet:typeof HollyGreet, filler:typeof HollyFiller, fillerBtn:document.getElementById("filler-toggle-btn")?.textContent})');
  // gaze during speech: start from thinking look-away, then speak
  const b64 = fs.readFileSync('lip-test.wav').toString('base64');
  out.gaze = await ev('(async()=>{ primeSpeechAudioContextSync(); await unlockAudioPlayback().catch(()=>{}); const bytes=Uint8Array.from(atob("'+b64+'"),c=>c.charCodeAt(0)).buffer; const buf=await speechAudioContext.decodeAudioData(bytes);' +
    'setAvatarState("thinking"); await new Promise(r=>setTimeout(r,2500)); const before={gaze:HollyHead.state.gaze, key:HollyHead.state.key};' +
    'const src=speechAudioContext.createBufferSource(); src.buffer=buf; connectSpeechSource(src); startAvatarLipSync(); src.start(); const t0=performance.now(); const log=[]; const shots={};' +
    'await new Promise(res=>{const iv=setInterval(()=>{const t=performance.now()-t0; const s=HollyHead.state; log.push([Math.round(t),s.gaze,s.key,+s.eyeOffX.toFixed(1),+s.eyeOffY.toFixed(1),s.focus]);' +
    'if(!shots.a && t>1500){shots.a=document.getElementById("holly-kiosk-canvas").toDataURL("image/png"); shots.at=Math.round(t);}' +
    'if(!shots.b && t>3200){shots.b=document.getElementById("holly-kiosk-canvas").toDataURL("image/png");}' +
    'if(t>buf.duration*1000+100){clearInterval(iv);res();}},40);}); finishAvatarLipSync();' +
    'const after=[]; const t1=performance.now(); await new Promise(res=>{const iv=setInterval(()=>{after.push([Math.round(performance.now()-t1),HollyHead.state.gaze,HollyHead.state.focus]); if(performance.now()-t1>6000){clearInterval(iv);res();}},100);});' +
    'return {before, log:log.filter((_,i)=>i%4===0), after:after.filter((_,i)=>i%3===0), shots}; })()');
  for (const k of ['a','b']) if (out.gaze.shots[k]) fs.writeFileSync(OUT+'/speaking-eyes-on-camera-'+k+'.png', Buffer.from(out.gaze.shots[k].split(',')[1],'base64'));
  delete out.gaze.shots;
  out.errs=errs;
  console.log(JSON.stringify(out));
  ws.close(); ch.kill('SIGKILL'); process.exit(0);
})().catch(e=>{console.error(e); ch.kill('SIGKILL'); process.exit(1);});
