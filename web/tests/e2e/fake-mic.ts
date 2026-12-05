import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

const RATE = 48_000;
const TONE_S = 0.8;
const SILENCE_S = 2.2;
const TONE_HZ = 440;
const AMPLITUDE = 32767 * 10 ** (-12 / 20);

/** Chrome's fake microphone: 48 kHz mono 16-bit WAV, 0.8 s of 440 Hz at −12 dBFS then 2.2 s of silence (Chrome loops it). */
export function writeFakeMic(path: string): void {
  const toneSamples = Math.round(RATE * TONE_S);
  const samples = toneSamples + Math.round(RATE * SILENCE_S);
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0, "ascii");
  wav.writeUInt32LE(36 + samples * 2, 4);
  wav.write("WAVE", 8, "ascii");
  wav.write("fmt ", 12, "ascii");
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(RATE, 24);
  wav.writeUInt32LE(RATE * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36, "ascii");
  wav.writeUInt32LE(samples * 2, 40);
  for (let i = 0; i < toneSamples; i++) wav.writeInt16LE(Math.round(AMPLITUDE * Math.sin((2 * Math.PI * TONE_HZ * i) / RATE)), 44 + i * 2);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, wav);
}
