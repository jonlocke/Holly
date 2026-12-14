// node tools/holly-head/wake_match_test.js  -- checks the Hey Holly matcher and the non-speech cleaning in templates/index.html
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.join(__dirname, '../../templates/index.html'), 'utf8');
const body = src.slice(src.indexOf('const WAKE_RE'), src.indexOf('function stripWake'));
const matchWake = new Function(body + '; return matchWake;')();
const cleanSrc = src.slice(src.indexOf('const NONSPEECH_RE'), src.indexOf('const HollyWake = (() => {'));
const { cleanTranscript, realWordCount, isBlankTranscript } = new Function(cleanSrc + '; return { cleanTranscript, realWordCount, isBlankTranscript };')();
const cases = [
  ['Hey Holly.', ''], ['Hey, Holly, what\'s the weather?', 'what\'s the weather?'], ['Hay Holly set a timer for 10 minutes.', 'set a timer for 10 minutes.'],
  ['A holly.', ''], ['Hey Hollis', ''], ['Hi, Golly.', ''], ['Holly, are you there?', 'are you there?'], ['Holly.', ''],
  ['Um, hey Holly, tell me a joke', 'tell me a joke'],
  ['Holly Bush looks lovely today.', null], ['The Hollybush looks lovely today.', null], ['Holy cow that was close', null], ['Thank you.', null],
];
let fail = 0, pass = 0;
function check(name, ok) { if (ok) pass++; else fail++; console.log((ok ? 'ok  ' : 'FAIL') + ' ' + name); }
for (const [t, want] of cases) {
  const m = matchWake(t);
  const got = m ? m.rest : null;
  check(JSON.stringify(t) + ' -> ' + JSON.stringify(got), got === want);
}
// non-speech tokens are removed before matching or submitting
const blanks = ['[BLANK_AUDIO]', '[ Silence ]', '(silence)', '[MUSIC]', '[NOISE]', '(inaudible)', '*...*', '[ Silence ] [BLANK_AUDIO]', '(wind blowing)', '...', '♪♪'];
for (const b of blanks) {
  check('blank ' + JSON.stringify(b) + ' cleans to empty', isBlankTranscript(b));
  check('blank ' + JSON.stringify(b) + ' does not match the wake phrase', matchWake(cleanTranscript(b)) === null);
}
check('wake phrase survives alongside a noise token', (() => { const m = matchWake(cleanTranscript('[NOISE] Hey Holly, what is the weather?')); return m && m.rest === 'what is the weather?'; })());
check('noise token after the wake phrase leaves no question', (() => { const m = matchWake(cleanTranscript('Hey Holly. [BLANK_AUDIO]')); return m && realWordCount(m.rest) === 0; })());
check('a follow-up of one real word is too short', realWordCount('Yes.') < 2);
check('a follow-up of two real words is enough', realWordCount('What time?') >= 2);
check('ordinary text is unchanged', cleanTranscript('What is the weather like today?') === 'What is the weather like today?');
check('brackets inside a sentence are dropped, words kept', cleanTranscript('Turn on [MUSIC] the lights') === 'Turn on the lights');
console.log(pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
