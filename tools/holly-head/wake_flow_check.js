const { spawn } = require('child_process'); const fs = require('fs');
const wav = process.argv[2]; const label = process.argv[3];
const port = 9920 + Math.floor(Math.random() * 200);
const ch = spawn('google-chrome', ['--headless=new','--no-sandbox','--disable-gpu','--ignore-certificate-errors','--autoplay-policy=no-user-gesture-required','--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream=' ,'--use-file-for-fake-audio-capture=' + wav + '%noloop','--window-size=1280,720','--remote-debugging-port='+port,'--user-data-dir=/tmp/hh9-'+port,'about:blank'], {stdio:'ignore'});
const sleep = (ms)=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  let tabs; for (let i=0;i<40;i++){ try{ tabs=await (await fetch('http://127.0.0.1:'+port+'/json')).json(); break;}catch{await sleep(250);} }
  const ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r);
  let id=0; const pend={}; const errs=[]; ws.onmessage=(m)=>{const d=JSON.parse(m.data); if(d.id&&pend[d.id]){pend[d.id](d);delete pend[d.id];} if(d.method==='Runtime.exceptionThrown') errs.push(JSON.stringify(d.params.exceptionDetails).slice(0,250));};
  const send=(method,params={})=>new Promise(r=>{const i=++id;pend[i]=r;ws.send(JSON.stringify({id:i,method,params}));});
  const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true,userGesture:true});return r.result?.result?.value ?? r.result?.exceptionDetails?.exception?.description;};
  await send('Runtime.enable'); await send('Page.enable');
  await send('Page.navigate',{url:'https://holly.tail967e3e.ts.net/test/?kiosk=1'}); await sleep(6500);
  await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none")');
  await ev('window.__ev=[]; const t0=performance.now(); window.__iv=setInterval(()=>{ window.__ev.push([Math.round(performance.now()-t0), HollyWake.state.detections, hollyHalSpeaking, isMicRecording, HollyGreet.lastSpoken||"", HollyFiller.state.played, HollyFiller.state.lastSpoken, HollyWake.state.lastText||"", document.querySelectorAll(".message.user").length, document.querySelectorAll(".message.assistant").length]); },100);');
  const started = await ev('HollyWake.start()');
  await sleep(26000);
  const log = await ev('window.__ev');
  const summary = await ev('JSON.stringify({detections:HollyWake.state.detections, lastText:HollyWake.state.lastText, greet:HollyGreet.lastSpoken||null, fillers:HollyFiller.state.played, fillerText:HollyFiller.state.lastSpoken, userMsgs:[...document.querySelectorAll(".message.user")].map(e=>e.textContent.trim().slice(0,80)), assistantMsgs:[...document.querySelectorAll(".message.assistant")].map(e=>e.textContent.trim().slice(0,100))})');
  // compress log: only rows where something changes
  const rows=[]; let prev='';
  for (const r of log) { const key=JSON.stringify(r.slice(1)); if (key!==prev) { rows.push(r); prev=key; } }
  console.log(JSON.stringify({label, started, summary: JSON.parse(summary), changes: rows, errs}, null, 1));
  ws.close(); ch.kill('SIGKILL'); process.exit(0);
})().catch(e=>{console.error(e); ch.kill('SIGKILL'); process.exit(1);});
