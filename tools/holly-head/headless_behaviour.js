// Headless check of Holly's talking head v2 on holly-test (CDP, no deps)
const { spawn } = require('child_process');
const fs = require('fs');
const URL_ = process.argv[2] || 'https://holly.tail967e3e.ts.net/test/';
const OUT = process.argv[3] || './holly-head-shots';
fs.mkdirSync(OUT, { recursive: true });
const port = 9333 + Math.floor(Math.random() * 200);
const args = ['--headless=new', '--no-sandbox', '--disable-gpu', '--ignore-certificate-errors', '--autoplay-policy=no-user-gesture-required',
  '--window-size=1280,720', '--remote-debugging-port=' + port, '--user-data-dir=/tmp/hh2-chrome-' + port, 'about:blank'];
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
  const ev = async (expr) => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true, userGesture: true }); return r.result?.result?.value ?? r.result?.exceptionDetails?.exception?.description; };
  await send('Runtime.enable'); await send('Page.enable');
  const shot = async (name) => { const s = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(OUT + '/' + name + '.png', Buffer.from(s.result.data, 'base64')); };
  const out = {};
  const view = async (w, h, mobile) => { await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: !!mobile }); };
  await view(1280, 720);
  await send('Page.navigate', { url: URL_ + (URL_.includes('?') ? '&' : '?') + 'kiosk=1' });
  await sleep(7000);
  out.ready = await ev('HollyHead.ready + " " + HollyHead.loaded');
  out.meta = await ev('JSON.stringify({manifest:document.querySelector("link[rel=manifest]")?.href, cap:document.querySelector("meta[name=apple-mobile-web-app-capable]")?.content, bar:document.querySelector("meta[name=apple-mobile-web-app-status-bar-style]")?.content, icon:document.querySelector("link[rel=apple-touch-icon]")?.href, userSelect:getComputedStyle(document.getElementById("holly-kiosk")).userSelect, callout:getComputedStyle(document.getElementById("holly-kiosk")).webkitTouchCallout, fsSupported:HollyFS.supported()})');
  await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none")');
  // margin tracker: bounding box of bright pixels (hair/face) over time
  await ev('window.__bb={minY:1e9,minX:1e9,maxX:0,n:0}; window.__bbIv=setInterval(()=>{const c=document.getElementById("holly-kiosk-canvas"); const x=c.getContext("2d"); const w=c.width,h=c.height; const d=x.getImageData(0,0,w,h).data; let minY=1e9,minX=1e9,maxX=0; for(let y=0;y<h;y+=4){for(let xx=0;xx<w;xx+=4){const i=(y*w+xx)*4; if(d[i]+d[i+1]+d[i+2]>150){ if(y<minY)minY=y; if(xx<minX)minX=xx; if(xx>maxX)maxX=xx; }}} const b=window.__bb; b.minY=Math.min(b.minY,minY); b.minX=Math.min(b.minX,minX); b.maxX=Math.max(b.maxX,maxX); b.n++; b.w=w; b.h=h;},250)');
  // idle looking at camera / away
  await ev('HollyHead.force({gaze:"c",E:{}})'); await sleep(700); await shot('kiosk-idle-camera');
  await ev('HollyHead.force({gaze:"ul",E:{}, lid:"open"})'); await sleep(1500); await shot('kiosk-idle-lookaway');
  await ev('HollyHead.force({gaze:"r",E:{smile:1}})'); await sleep(900); await shot('kiosk-smile-glance');
  await ev('HollyHead.force({gaze:"c",E:{up:1}})'); await sleep(900); await shot('kiosk-brows-up');
  await ev('HollyHead.force(null)');
  // thinking: pose set like the page does while waiting for the LLM
  await ev('setAvatarState("thinking")'); await sleep(3200); await shot('kiosk-thinking');
  out.thinkState = await ev('JSON.stringify({gaze:HollyHead.state.gaze, E:HollyHead.state.E, lid:HollyHead.state.lid})');
  await ev('setAvatarState("smiling")');
  // free-running idle for 14 s: record gaze/expression variety + blink count
  const idle = await ev('(async()=>{const seen={}; let blinks=0, prev="open"; const t0=performance.now(); while(performance.now()-t0<14000){ const s=HollyHead.state; seen[s.gaze]=(seen[s.gaze]||0)+1; if(s.lid==="closed"&&prev!=="closed")blinks++; prev=s.lid; await new Promise(r=>setTimeout(r,40)); } return {gazes:seen, blinks, head:HollyHead.state.head}; })()');
  out.idle = idle;
  await shot('kiosk-idle-free');
  // speaking with a real Piper WAV
  const b64 = fs.readFileSync(require('path').join(__dirname,'lip-test.wav')).toString('base64');
  const lipP = ev('(async()=>{ primeSpeechAudioContextSync(); await unlockAudioPlayback().catch(()=>{});' +
    'const bytes=Uint8Array.from(atob("' + b64 + '"),c=>c.charCodeAt(0)).buffer;' +
    'const buf=await speechAudioContext.decodeAudioData(bytes); const src=speechAudioContext.createBufferSource(); src.buffer=buf; connectSpeechSource(src);' +
    'HollyHead.onReply("Hello! How can I help you today?"); startAvatarLipSync(); const seen={}; let maxOpen=0; const t0=performance.now(); const exprs=[];' +
    'src.start(); const dur=buf.duration*1000; setTimeout(()=>{window.__shotNow=true},2200);' +
    'await new Promise(res=>{ const iv=setInterval(()=>{ const s=HollyHead.state; seen[s.viseme]=(seen[s.viseme]||0)+1; maxOpen=Math.max(maxOpen,s.mouthOpen); if(exprs.length<60) exprs.push(JSON.stringify(s.E)); if(performance.now()-t0>dur){clearInterval(iv);res();} },100); });' +
    'finishAvatarLipSync(); await new Promise(r=>setTimeout(r,2500)); const after={viseme:HollyHead.state.viseme, mouthOpen:+HollyHead.state.mouthOpen.toFixed(3), speaking:hollyHalSpeaking, E:HollyHead.state.E};' +
    'return {durationMs:Math.round(dur), visemesSeen:seen, maxMouthOpen:+maxOpen.toFixed(2), exprSample:exprs.filter((_,i)=>i%8===0), after}; })()');
  for (let k=0;k<60;k++){ await sleep(100); if (await ev('!!window.__shotNow')) break; }
  for (const n of [0,1,2]) { await shot('kiosk-speaking-'+n); await sleep(260); }
  out.lip = await lipP;
  out.bb1280 = await ev('JSON.stringify(window.__bb)');
  // draw cost + fps
  out.fps = await ev('(async()=>{ let n=0; const t=performance.now(); const orig=HollyHead.draw; HollyHead.draw=function(...a){n++;return orig.apply(this,a)}; await new Promise(r=>setTimeout(r,3000)); HollyHead.draw=orig; return +(n/((performance.now()-t)/1000)).toFixed(1); })()');
  out.drawCostMs = await ev('(()=>{ const c=document.getElementById("holly-kiosk-canvas"); const ctx=c.getContext("2d"); const t=performance.now(); for(let i=0;i<60;i++) HollyHead.draw(ctx,c.width,c.height,performance.now(),{level:0.6,speaking:true,analyser:speechAnalyser,fake:false}); return +((performance.now()-t)/60).toFixed(2); })()');
  // fullscreen via a real click on the kiosk (first tap)
  out.fsBefore = await ev('!!HollyFS.element()');
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: 640, y: 400, button: 'left', clickCount: 1 });
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 640, y: 400, button: 'left', clickCount: 1 });
  await sleep(1200);
  out.fsAfterTap = await ev('JSON.stringify({el:!!HollyFS.element(), cls:document.body.classList.contains("holly-fs"), btn:document.getElementById("kiosk-fs").textContent})');
  await ev('document.getElementById("kiosk-fs").click()'); await sleep(900);
  out.fsAfterToggle = await ev('JSON.stringify({el:!!HollyFS.element(), btn:document.getElementById("kiosk-fs").textContent})');
  await ev('document.getElementById("kiosk-fs").click()'); await sleep(900);
  out.fsAgain = await ev('JSON.stringify({el:!!HollyFS.element(), btn:document.getElementById("kiosk-fs").textContent})');
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await sleep(900);
  out.fsAfterEsc = await ev('JSON.stringify({el:!!HollyFS.element(), kioskHidden:document.getElementById("holly-kiosk").hidden})');
  await ev('clearInterval(window.__bbIv)');
  // other viewports: margins with the free-running idle motion
  const vps = [[1024, 600, false, 'uconsole-1024x600'], [820, 1180, true, 'ipad-portrait'], [1180, 820, true, 'ipad-landscape'], [1920, 1080, false, '1920x1080']];
  out.margins = {};
  for (const [w, h, mob, name] of vps) {
    await view(w, h, mob);
    await send('Page.navigate', { url: URL_ + '?kiosk=1' }); await sleep(5500);
    await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none")');
    await ev('window.__bb={minY:1e9,minX:1e9,maxX:0,n:0}; window.__bbIv=setInterval(()=>{const c=document.getElementById("holly-kiosk-canvas"); const x=c.getContext("2d"); const cw=c.width,ch=c.height; const d=x.getImageData(0,0,cw,ch).data; let minY=1e9,minX=1e9,maxX=0; for(let y=0;y<ch;y+=4){for(let xx=0;xx<cw;xx+=4){const i=(y*cw+xx)*4; if(d[i]+d[i+1]+d[i+2]>150){ if(y<minY)minY=y; if(xx<minX)minX=xx; if(xx>maxX)maxX=xx; }}} const b=window.__bb; b.minY=Math.min(b.minY,minY); b.minX=Math.min(b.minX,minX); b.maxX=Math.max(b.maxX,maxX); b.n++; b.w=cw; b.h=ch;},250)');
    await ev('HollyHead.force({gaze:"ul",E:{}})'); await sleep(2500);
    await ev('HollyHead.force(null)'); await ev('setAvatarState("thinking")'); await sleep(6000);
    await shot('kiosk-' + name);
    out.margins[name] = await ev('JSON.stringify(window.__bb)');
    await ev('clearInterval(window.__bbIv)');
  }
  // the in-page round avatar (not kiosk)
  await view(1280, 720); await send('Page.navigate', { url: URL_ }); await sleep(6000);
  await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none")'); await sleep(800);
  await shot('page-1280x720');
  out.pageAvatar = await ev('JSON.stringify({mode:hollyAvatarMode, canvas:[hollyAvatar.width,hollyAvatar.height], fsBtn:!!document.getElementById("fs-btn"), headBtn:!!document.getElementById("head-kiosk-btn")})');
  out.logs = logs.slice(0, 15);
  console.log(JSON.stringify(out, null, 1));
  ws.close(); ch.kill('SIGKILL'); process.exit(0);
})().catch((e) => { console.error(e); ch.kill('SIGKILL'); process.exit(1); });
