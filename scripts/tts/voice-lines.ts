/**
 * Print the phrases a GPU-recorded voice (Orpheus or Maya1) must record, with the clip id the app looks them up by, as JSON
 * (input for scripts/tts/render_voice.py).
 *   node scripts/tts/voice-lines.ts en female > data/tts/lines-en-female.json
 */
import { getLocale } from "../../src/i18n/index.ts";
import { allPhrases } from "../../src/tts/phrases.ts";
import { clipId, isRecorded, voiceKey } from "../../src/tts/hash.ts";
import type { VoiceGender } from "../../src/i18n/types.ts";

const locale = getLocale(process.argv[2] ?? "en");
const gender = (process.argv[3] ?? "female") as VoiceGender;
const v = locale.tts?.[gender];
if (!v || !isRecorded(v)) throw new Error(`${locale.id} ${gender} isn't a recorded voice (Locale.tts)`);
const voice = voiceKey(v);
const lines = allPhrases(locale).map((text) => ({ text, id: clipId(voice, text) }));
process.stdout.write(JSON.stringify({ locale: locale.id, engine: v.engine, voice, speaker: v.voice, lines }, null, 1) + "\n");
