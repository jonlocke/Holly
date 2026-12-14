const { spawn } = require('child_process'); const fs = require('fs');
const port = 9910 + Math.floor(Math.random() * 200);
const ch = spawn('google-chrome', ['--headless=new','--no-sandbox','--disable-gpu','--ignore-certificate-errors','--autoplay-policy=no-user-gesture-required','--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream','--window-size=1280,720','--remote-debugging-port='+port,'--user-data-dir=/tmp/hh8-'+port,'about:blank'], {stdio:'ignore'});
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
  await ev('primeSpeechAudioContextSync(); unlockAudioPlayback().catch(()=>{});');
  // greeting TTS fetch + playback
  out.greet = await ev('(async()=>{ const t0=performance.now(); await HollyGreet.warm(); const warmMs=Math.round(performance.now()-t0); const cached=[...HollyGreet.cache.keys()].length;' +
    'const log=[]; const t1=performance.now(); const p=HollyGreet.speak(); let spoke=false; const iv=setInterval(()=>{ log.push([Math.round(performance.now()-t1), hollyHalSpeaking, HollyHead.state.gaze, +HollyHead.state.onsetSmile.toFixed(2)]); },50);' +
    'const ok=await p; clearInterval(iv); const t2=performance.now(); const first=HollyGreet.lastSpoken; const ok2=await HollyGreet.speak(); const second=HollyGreet.lastSpoken;' +
    'return {warmMs, cached, ok, first, second, repeated: first===second, spokeDuring: log.some(l=>l[1]), gazeDuring: [...new Set(log.filter(l=>l[1]).map(l=>l[2]))], onsetMax: Math.max(...log.map(l=>l[3])), speakMs: Math.round(t2-t1)}; })()');
  // filler: arm, expect it to play after ~700 ms if no reply audio
  out.filler = await ev('(async()=>{ await HollyFiller.warm(); const before=HollyFiller.state.played; const t0=performance.now(); HollyFiller.arm(); const log=[];' +
    'await new Promise(res=>{const iv=setInterval(()=>{ log.push([Math.round(performance.now()-t0), hollyHalSpeaking, HollyFiller.active, HollyHead.state.gaze, hollyAvatarStage.dataset.pose]); if(performance.now()-t0>6000){clearInterval(iv);res();} },50);});' +
    'const started=log.find(l=>l[1]); return {played: HollyFiller.state.played-before, text: HollyFiller.state.lastSpoken, startMs: started?started[0]:null, gazeWhileFiller:[...new Set(log.filter(l=>l[2]&&l[1]).map(l=>l[3]))]}; })()');
  // filler skipped when reply audio starts within 700 ms
  out.fillerSkipped = await ev('(async()=>{ const before=HollyFiller.state.played; HollyFiller.arm(); startAvatarLipSync({fake:true}); await new Promise(r=>setTimeout(r,1600)); finishAvatarLipSync(); return {played: HollyFiller.state.played-before}; })()');
  // toggle
  out.toggle = await ev('(()=>{ const b=document.getElementById("filler-toggle-btn"); const a=b.textContent; b.click(); const c=b.textContent; const stored=localStorage.getItem("holly.fillers"); b.click(); return {initial:a, afterClick:c, stored, restored:b.textContent}; })()');
  out.fillerOff = await ev('(async()=>{ HollyFiller.setEnabled(false); const before=HollyFiller.state.played; HollyFiller.arm(); await new Promise(r=>setTimeout(r,1800)); const played=HollyFiller.state.played-before; HollyFiller.setEnabled(true); return {played}; })()');
  out.errs=errs;
  console.log(JSON.stringify(out,null,1));
  ws.close(); ch.kill('SIGKILL'); process.exit(0);
})().catch(e=>{console.error(e); ch.kill('SIGKILL'); process.exit(1);});
