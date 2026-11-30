import { existsSync, readdirSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { LOCALES } from "../i18n/index.ts";
import { allPhrases } from "./phrases.ts";
import { clipId, voiceKey } from "./hash.ts";

/**
 * Orpheus voices aren't synthesized by the build (they need a GPU): their clips are recorded once and committed in
 * voice-recordings/. If coaching text changes, the new phrases have no recording until someone runs
 * `npm run voices:tara`, and the app would quietly use the device voice for them, so fail here instead.
 */
const RECORDED = new URL("../../voice-recordings/", import.meta.url);

describe.each(LOCALES.flatMap((l) => Object.values(l.tts ?? {}).flatMap((v) => (v.engine === "orpheus" ? [[voiceKey(v), l] as const] : []))))("recorded voice %s", (voice, l) => {
  const dir = new URL(`${voice}/`, RECORDED);
  const wanted = new Map(allPhrases(l).map((p) => [`${clipId(voice, p)}.mp3`, p]));

  it("has a recording for every phrase (record missing ones with `npm run voices:tara`)", () => {
    expect([...wanted].filter(([f]) => !existsSync(new URL(f, dir))).map(([, p]) => p)).toEqual([]);
  });

  it("has no recordings for phrases the coach no longer says", () => {
    expect(readdirSync(dir).filter((f) => f.endsWith(".mp3") && !wanted.has(f))).toEqual([]);
  });
});
