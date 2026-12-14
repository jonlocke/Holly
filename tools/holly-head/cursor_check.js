// node cursor_check.js URL : checks no focus/caret on head click, and kiosk pointer auto-hide.
const { spawn } = require('child_process');
const url = process.argv[2] || 'https://holly.tail967e3e.ts.net/test/';
const port = 9950 + Math.floor(Math.random() * 200);
const ch = spawn('google-chrome', ['--headless=new','--no-sandbox','--disable-gpu','--ignore-certificate-errors','--window-size=1280,720','--remote-debugging-port='+port,'--user-data-dir=/tmp/hhc-'+port,'about:blank'], {stdio:'ignore'});
const sleep = (ms)=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  let tabs; for (let i=0;i<40;i++){ try{ tabs=await (await fetch('http://127.0.0.1:'+port+'/json')).json(); break;}catch{await sleep(250);} }
  const ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r);
  let id=0; const pend={}; ws.onmessage=(m)=>{const d=JSON.parse(m.data); if(d.id&&pend[d.id]){pend[d.id](d);delete pend[d.id];}};
  const send=(method,params={})=>new Promise(r=>{const i=++id;pend[i]=r;ws.send(JSON.stringify({id:i,method,params}));});
  const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true,userGesture:true});return r.result?.result?.value ?? r.result?.exceptionDetails?.exception?.description;};
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',{width:1280,height:720,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url}); await sleep(6500);
  await ev('document.querySelectorAll("[id^=auth-gate]").forEach(e=>e.style.display="none"); document.getElementById("user-input").disabled=false');
  const click = async (x,y) => { await send('Input.dispatchMouseEvent',{type:'mousePressed',x,y,button:'left',clickCount:1}); await send('Input.dispatchMouseEvent',{type:'mouseReleased',x,y,button:'left',clickCount:1}); await sleep(400); };
  const act = () => ev('document.activeElement.tagName+"#"+document.activeElement.id');
  const res = {};
  const ui = JSON.parse(await ev('(()=>{const r=document.getElementById("user-input").getBoundingClientRect(); return JSON.stringify({x:r.x+20,y:r.y+r.height/2})})()'));
  const hd = JSON.parse(await ev('(()=>{const r=document.getElementById("holly-avatar-stage").getBoundingClientRect(); return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()'));
  res.headTabindex = await ev('document.getElementById("avatar-theme-toggle").tabIndex');
  res.headCaretColor = await ev('getComputedStyle(document.getElementById("avatar-theme-toggle")).caretColor');
  await click(ui.x, ui.y); res.inputClicked = await act();
  await click(hd.x, hd.y); res.afterHeadClick = await act();
  await ev('openHollyKiosk()'); await sleep(600);
  await send('Input.dispatchMouseEvent',{type:'mouseMoved',x:600,y:400}); await sleep(300);
  res.kioskPointerMoving = await ev('getComputedStyle(document.getElementById("holly-kiosk-canvas")).cursor');
  await sleep(2300);
  res.kioskPointerIdle2_5s = await ev('getComputedStyle(document.getElementById("holly-kiosk-canvas")).cursor');
  await send('Input.dispatchMouseEvent',{type:'mouseMoved',x:612,y:404}); await sleep(200);
  res.kioskPointerMovedAgain = await ev('getComputedStyle(document.getElementById("holly-kiosk-canvas")).cursor');
  await click(640, 360); res.afterKioskClick = await act();
  const pass = res.headTabindex === -1 && res.afterHeadClick === 'BODY#' && res.kioskPointerIdle2_5s === 'none' && res.kioskPointerMovedAgain !== 'none' && res.afterKioskClick === 'BODY#';
  console.log(JSON.stringify(res), pass ? 'PASS' : 'FAIL');
  ws.close(); ch.kill('SIGKILL'); process.exit(pass ? 0 : 1);
})().catch(e=>{console.error(e); ch.kill('SIGKILL'); process.exit(1);});
