// node tools/holly-head/wake_match_test.js  -- checks the Hey Holly matcher in templates/index.html
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.join(__dirname, '../../templates/index.html'), 'utf8');
const body = src.slice(src.indexOf('const WAKE_RE'), src.indexOf('function stripWake'));
const matchWake = new Function(body + '; return matchWake;')();
const cases = [
  ['Hey Holly.', ''], ['Hey, Holly, what\'s the weather?', 'what\'s the weather?'], ['Hay Holly set a timer for 10 minutes.', 'set a timer for 10 minutes.'],
  ['A holly.', ''], ['Hey Hollis', ''], ['Hi, Golly.', ''], ['Holly, are you there?', 'are you there?'], ['Holly.', ''],
  ['Um, hey Holly, tell me a joke', 'tell me a joke'],
  ['Holly Bush looks lovely today.', null], ['The Hollybush looks lovely today.', null], ['Holy cow that was close', null], ['Thank you.', null],
];
let fail = 0;
for (const [t, want] of cases) {
  const m = matchWake(t);
  const got = m ? m.rest : null;
  const ok = got === want;
  if (!ok) fail++;
  console.log((ok ? 'ok  ' : 'FAIL') + ' ' + JSON.stringify(t) + ' -> ' + JSON.stringify(got));
}
process.exit(fail ? 1 : 0);
