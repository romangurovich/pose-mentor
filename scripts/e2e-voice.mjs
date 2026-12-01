/**
 * Headless check of the coach's voice on a real exercise video, in English: with the female voice every line should
 * play one of tara's clips (Orpheus), with the male voice one of warm-30s's (Maya1), and the device voice should never be used.
 *
 *   npm run voices && npm run dev   # in another terminal
 *   node scripts/e2e-voice.mjs [--video /test-videos/squat-side.webm] [--seconds 35]
 */
import { chromium } from "playwright";

const arg = (name, dflt) => {
  const i = process.argv.indexOf(`--${name}`);
  return i > 0 ? process.argv[i + 1] : dflt;
};
const BASE = arg("base", "http://localhost:5173");
const VIDEO = arg("video", "/test-videos/squat-side.webm");
const SECONDS = Number(arg("seconds", "35"));

const browser = await chromium.launch({
  args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"],
});

async function session(gender) {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const clipRequests = [];
  page.on("request", (r) => r.url().includes("/voice/") && clipRequests.push(r.url()));
  // record what actually reaches the speakers: clip starts (with duration) and Web Speech utterances
  await page.addInitScript(() => {
    const log = (window.__voiceLog = { clips: [], speech: [] });
    const start = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...a) {
      if (this.buffer && this.buffer.duration > 0.3) log.clips.push(+this.buffer.duration.toFixed(2));
      return start.apply(this, a);
    };
    if (window.speechSynthesis) {
      const speak = speechSynthesis.speak.bind(speechSynthesis);
      speechSynthesis.speak = (u) => (log.speech.push(u.text), speak(u));
    }
  });
  await page.goto(`${BASE}/?lang=en&voice=${gender}&exercise=squat&video=${encodeURIComponent(VIDEO)}&goal=0.8&reps=5&delegate=CPU`, { waitUntil: "load" });
  await page.waitForFunction(() => window.__poseMentor !== undefined, null, { timeout: 60000 });
  const t0 = Date.now();
  let status = "";
  while (Date.now() - t0 < SECONDS * 1000 && status !== "done") {
    await page.waitForTimeout(1000);
    status = await page.evaluate(() => window.__poseMentor?.state.status ?? "");
  }
  await page.waitForTimeout(3000); // let the last line finish
  const result = await page.evaluate(() => ({ ...window.__voiceLog, reps: window.__poseMentor?.state.reps.length ?? 0 }));
  await page.close();
  const mp3 = clipRequests.filter((u) => u.endsWith(".mp3")).map((u) => u.split("/voice/")[1].split("/")[0]);
  return { ...result, status, folders: [...new Set(mp3)], fetched: mp3.length, manifest: clipRequests.some((u) => u.endsWith("manifest.json")), errors };
}

const fail = [];
for (const [gender, folder] of [["female", "orpheus-tara"], ["male", "maya-warm-30s"]]) {
  const s = await session(gender);
  console.log(`${gender}:`, JSON.stringify({ ...s, clips: `${s.clips.length} played [${s.clips.join(", ")}]` }, null, 1));
  if (!s.manifest) fail.push(`${gender}: manifest not loaded`);
  if (s.clips.length === 0) fail.push(`${gender}: no clips played`);
  if (s.folders.some((f) => f !== folder)) fail.push(`${gender}: fetched clips from ${s.folders} (expected only ${folder})`);
  if (s.speech.length) fail.push(`${gender}: device voice used for ${JSON.stringify(s.speech)}`);
  if (s.errors.length) fail.push(`${gender}: page errors: ${s.errors.join("; ")}`);
}
await browser.close();
console.log(fail.length ? `FAIL\n- ${fail.join("\n- ")}` : "PASS");
process.exit(fail.length ? 1 : 0);
