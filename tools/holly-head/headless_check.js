// Headless check of Holly's talking head + wake word on holly-test (CDP, no deps)
const { spawn } = require('child_process');
const fs = require('fs');
const URL_ = process.argv[2] || 'https://holly.tail967e3e.ts.net/test/';
const wav = process.argv[3];
const port = 9333 + Math.floor(Math.random() * 200);
const args = ['--headless=new', '--no-sandbox', '--disable-gpu', '--ignore-certificate-errors', '--autoplay-policy=no-user-gesture-required',
  '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--window-size=1280,720', '--remote-debugging-port=' + port, '--user-data-dir=/tmp/hh-chrome-' + port, 'about:blank'];
if (wav) args.push('--use-file-for-fake-audio-capture=' + wav);
const ch = spawn('google-chrome', args, { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  let tabs;
  for (let i = 0; i < 40; i++) { try { tabs = await (await fetch('http://127.0.0.1:' + port + '/json')).json(); break; } catch { await sleep(250); } }
  const tab = tabs.find((t) => t.type === 'page');
  const ws = new WebSocket(tab.webSocketDebuggerUrl);
  await new Promise((r) => ws.onopen = r);
  let id = 0; const pend = {}; const logs = [];
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pend[d.id]) { pend[d.id](d); delete pend[d.id]; }
    if (d.method === 'Runtime.exceptionThrown') logs.push('EXC ' + JSON.stringify(d.params.exceptionDetails).slice(0, 300));
    if (d.method === 'Runtime.consoleAPICalled' && ['error','warning'].includes(d.params.type)) logs.push(d.params.type + ' ' + d.params.args.map(a => a.value || a.description || '').join(' ').slice(0, 200)); };
  const send = (method, params = {}) => new Promise((r) => { const i = ++id; pend[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async (expr) => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }); return r.result?.result?.value ?? r.result?.exceptionDetails?.exception?.description; };
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 720, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: URL_ });
  await sleep(6000);
  const out = {};
  out.ready = await ev('typeof HollyHead!=="undefined" && HollyHead.ready');
  out.mode = await ev('hollyAvatarMode');
  out.wakeBtn = await ev('!!document.getElementById("wake-btn")');
  const shot = async (name) => { const s = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(name, Buffer.from(s.result.data, 'base64')); };
  await shot('./page-1280x720.png');
  // Lip-sync check: play a real Piper WAV through the same analyser path the UI uses
  const b64 = fs.readFileSync(process.env.LIP_WAV || require('path').join(__dirname,'lip-test.wav')).toString('base64');
  const lipP = ev('(async()=>{ primeSpeechAudioContextSync(); await unlockAudioPlayback().catch(()=>{});' +
    'const bytes=Uint8Array.from(atob("' + b64 + '"),c=>c.charCodeAt(0)).buffer;' +
    'const buf=await speechAudioContext.decodeAudioData(bytes); const src=speechAudioContext.createBufferSource(); src.buffer=buf; connectSpeechSource(src);' +
    'openHollyKiosk(); startAvatarLipSync(); const seen={}; let maxOpen=0; let frames=0; let t0=performance.now(); let lastDraw=0;' +
    'document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none"); src.start(); const dur=buf.duration*1000; const samples=[]; setTimeout(()=>{window.__shotNow=true},1800);' +
    'await new Promise(res=>{ const iv=setInterval(()=>{ const s=HollyHead.state; seen[s.viseme]=(seen[s.viseme]||0)+1; maxOpen=Math.max(maxOpen,s.mouthOpen); samples.push(+s.mouthOpen.toFixed(2)); if(performance.now()-t0>dur){clearInterval(iv);res();} },50); });' +
    'finishAvatarLipSync(); await new Promise(r=>setTimeout(r,600)); const after={viseme:HollyHead.state.viseme, mouthOpen:+HollyHead.state.mouthOpen.toFixed(3), speaking:hollyHalSpeaking};' +
    'return {durationMs:Math.round(dur), visemesSeen:seen, maxMouthOpen:+maxOpen.toFixed(2), sample:samples.slice(10,40), after}; })()');
  for (let k=0;k<40;k++){ await sleep(100); if (await ev('!!window.__shotNow')) break; }
  for (const n of [0,1,2]) { await shot('./kiosk-speaking-'+n+'.png'); await sleep(170); }
  out.lip = await lipP;
  
  // FPS of the draw loop in kiosk mode (headless, no GPU)
  out.fps = await ev('(async()=>{ let n=0; const t=performance.now(); const orig=HollyHead.draw; HollyHead.draw=function(...a){n++;return orig.apply(this,a)}; await new Promise(r=>setTimeout(r,3000)); HollyHead.draw=orig; return +(n/((performance.now()-t)/1000)).toFixed(1); })()');
  out.drawCostMs = await ev('(()=>{ const c=document.getElementById("holly-kiosk-canvas"); const ctx=c.getContext("2d"); const t=performance.now(); for(let i=0;i<60;i++) HollyHead.draw(ctx,c.width,c.height,performance.now(),{level:0.6,speaking:true,analyser:speechAnalyser,fake:false}); return +((performance.now()-t)/60).toFixed(2); })()');
  if (wav) {
    out.wakeStart = await ev('HollyWake.start()');
    await sleep(22000);
    out.wake = await ev('({enabled:HollyWake.state.enabled, sent:HollyWake.state.sent, detections:HollyWake.state.detections, lastText:HollyWake.state.lastText, micStatus:document.getElementById("mic-status").textContent, lastUser:[...document.querySelectorAll(".chat-container .user, .chat-container [class*=user]")].map(e=>e.textContent.trim()).slice(-2)})');
    HollyWakeStop: await ev('HollyWake.stop(false)');
  }
  out.kioskDbg = await ev('(()=>{const k=document.getElementById("holly-kiosk"); return k?{hidden:k.hidden, disp:getComputedStyle(k).display, z:getComputedStyle(k).zIndex, parent:k.parentElement.tagName+"#"+k.parentElement.id, cw:k.querySelector("canvas").width}:null})()');
  out.logs = logs.slice(0, 15);
  console.log(JSON.stringify(out, null, 1));
  ws.close(); ch.kill('SIGKILL'); process.exit(0);
})().catch((e) => { console.error(e); ch.kill('SIGKILL'); process.exit(1); });
