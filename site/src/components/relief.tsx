/**
 * A landscape drawn with the characters of the decision journal, in three depths: cyan where code decided, orange where a person
 * did. It rises under the pointer and glows at its peak. Decorative: the journal itself is in the page as text.
 */
import { useEffect, useRef } from "react";
import { useMotion } from "@/hooks/use-motion.ts";
import { useOnScreen } from "@/hooks/use-on-screen.ts";
import { RULES } from "@/simulation/rules.ts";
import type { JournalEntry } from "@/simulation/session.ts";
import { ACTORS } from "@/simulation/stages.ts";

/** Identifiers only, so single characters stay readable whatever the language of the page. */
const CHARSET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789·>=<:-";
const SEPARATOR = CHARSET.indexOf("·");
const TONE_COLORS = ["--color-cyan", "--color-orange", "--color-fg-soft"] as const;
const [CODE, PERSON, PAGE] = [0, 1, 2];
const BRIGHTNESS = [0.13, 0.24, 0.4, 0.64, 1];
const FRAME_MS = 33;
const REACH = 190;
const MAX_SCALE = 2;

type Layer = {
  cell: { width: number; height: number };
  fontSize: number;
  /** Resting height of the ground, as a share of the canvas. */
  base: number;
  swell: number;
  drift: number;
  stretch: number;
  /** How much of the layers behind shows through the body of this one. */
  veil: number;
  dim: number;
  /** How far this layer follows the pointer, from 0 to 1: the nearest follows most. */
  rise: number;
};

const LAYERS: readonly Layer[] = [
  { cell: { width: 7, height: 11 }, fontSize: 9, base: 0.66, swell: 0.13, drift: 0.11, stretch: 1.7, veil: 0, dim: 0.42, rise: 0.45 },
  { cell: { width: 9, height: 14 }, fontSize: 11, base: 0.5, swell: 0.17, drift: 0.17, stretch: 1.2, veil: 0.55, dim: 0.7, rise: 0.72 },
  { cell: { width: 12, height: 19 }, fontSize: 14, base: 0.33, swell: 0.2, drift: 0.25, stretch: 0.8, veil: 0.72, dim: 1, rise: 1 },
];

type Stream = { glyphs: Uint8Array; tones: Uint8Array };
type Pointer = { x: number; y: number; strength: number };
type Frame = { context: CanvasRenderingContext2D; width: number; height: number; seconds: number; pointer: Pointer; stream: Stream };

function textOf(entry: JournalEntry): string {
  if (entry.kind === "request") {
    const facts = Object.entries(RULES.find(({ id }) => id === entry.rule)?.when ?? {}).join(" ");
    return `${entry.rule} ${entry.stage}>${entry.to} ${facts} `;
  }
  switch (entry.rule) {
    case "P1": return `P1 section:${entry.section} `;
    case "P2": return `P2 project:${entry.project} `;
    case "P3": return `P3 ${entry.fault}:${entry.isOn ? "on" : "off"} `;
    default: return `${entry.rule} page `;
  }
}

/** Code decides in every stage but the two where the factory waits for a person. */
const toneOf = (entry: JournalEntry): number => (entry.kind === "page" ? PAGE : ACTORS[entry.stage] === "person" ? PERSON : CODE);

function streamOf(entries: readonly JournalEntry[]): Stream {
  const texts = entries.map(textOf);
  const length = texts.reduce((total, text) => total + text.length, 0);
  const stream = { glyphs: new Uint8Array(length), tones: new Uint8Array(length) };
  let position = 0;
  for (const [index, text] of texts.entries()) {
    for (const character of text) {
      const glyph = CHARSET.indexOf(character);
      stream.glyphs[position] = glyph < 0 ? SEPARATOR : glyph;
      stream.tones[position] = toneOf(entries[index]);
      position += 1;
    }
  }
  return stream;
}

/** Every character in every colour and brightness, drawn once: copying from here is far cheaper than drawing text each frame. */
function atlasOf({ cell, fontSize }: Layer, colors: readonly string[], scale: number): HTMLCanvasElement {
  const atlas = document.createElement("canvas");
  const [width, height] = [Math.round(cell.width * scale), Math.round(cell.height * scale)];
  atlas.width = width * CHARSET.length;
  atlas.height = height * colors.length * BRIGHTNESS.length;
  const context = atlas.getContext("2d");
  if (!context) return atlas;
  context.font = `${fontSize * scale}px "Geist Mono", ui-monospace, monospace`;
  context.textBaseline = "middle";
  context.textAlign = "center";
  for (const [tone, color] of colors.entries()) {
    context.fillStyle = color;
    for (const [level, alpha] of BRIGHTNESS.entries()) {
      context.globalAlpha = alpha;
      const y = (tone * BRIGHTNESS.length + level + 0.5) * height;
      for (let glyph = 0; glyph < CHARSET.length; glyph++) context.fillText(CHARSET[glyph], (glyph + 0.5) * width, y);
    }
  }
  return atlas;
}

/** Height of the ground at `x`, from 0 to 1, before the pointer lifts it. */
function groundAt({ base, swell, drift, stretch }: Layer, x: number, seconds: number): number {
  const position = x * stretch;
  return base + swell * (0.55 * Math.sin(position * 0.0042 + seconds * drift) + 0.3 * Math.sin(position * 0.011 - seconds * drift * 0.7 + 1.7) + 0.15 * Math.sin(position * 0.027 + 4.1));
}

/** How close `x` is to the pointer, from 0 to 1. */
const nearness = (x: number, pointer: Pointer): number => pointer.strength * Math.exp(-(((x - pointer.x) / REACH) ** 2));

function drawLayer(layer: Layer, atlas: HTMLCanvasElement, scale: number, { context, width, height, seconds, pointer, stream }: Frame): void {
  const { cell } = layer;
  const [columns, rows] = [Math.ceil(width / cell.width), Math.ceil(height / cell.height)];
  const [spriteWidth, spriteHeight] = [atlas.width / CHARSET.length, atlas.height / (TONE_COLORS.length * BRIGHTNESS.length)];
  const summit = Math.min(Math.max(1 - pointer.y / height, 0), 0.96);
  const tops = new Int16Array(columns);
  const lifts = new Float32Array(columns);

  context.fillStyle = `rgb(5 11 12 / ${layer.veil})`;
  for (let column = 0; column < columns; column++) {
    const x = (column + 0.5) * cell.width;
    const ground = groundAt(layer, x, seconds);
    lifts[column] = nearness(x, pointer) * layer.rise;
    const lifted = ground + Math.max(summit - ground, 0.04) * lifts[column];
    tops[column] = Math.max(0, Math.floor((height * (1 - lifted)) / cell.height));
    if (layer.veil > 0) context.fillRect(column * cell.width, tops[column] * cell.height, cell.width, height);
  }

  for (let column = 0; column < columns; column++) {
    for (let row = tops[column]; row < rows; row++) {
      const depth = row - tops[column];
      const light = layer.dim * (0.2 + 0.8 * Math.exp(-depth / 3.2)) + lifts[column] * 0.5;
      const level = Math.min(BRIGHTNESS.length - 1, Math.floor(light * BRIGHTNESS.length));
      const index = (row * columns + column) % stream.glyphs.length;
      context.drawImage(
        atlas, stream.glyphs[index] * spriteWidth, (stream.tones[index] * BRIGHTNESS.length + level) * spriteHeight, spriteWidth, spriteHeight,
        column * cell.width, row * cell.height, spriteWidth / scale, spriteHeight / scale,
      );
    }
  }
}

function drawGlow({ context, height, pointer }: Frame): void {
  if (pointer.strength < 0.02) return;
  const glow = context.createRadialGradient(pointer.x, pointer.y, 0, pointer.x, pointer.y, REACH * 1.6);
  glow.addColorStop(0, `rgb(190 240 250 / ${0.2 * pointer.strength})`);
  glow.addColorStop(0.45, `rgb(111 220 240 / ${0.08 * pointer.strength})`);
  glow.addColorStop(1, "rgb(111 220 240 / 0)");
  context.globalCompositeOperation = "lighter";
  context.fillStyle = glow;
  context.fillRect(pointer.x - REACH * 1.6, 0, REACH * 3.2, height);
  context.globalCompositeOperation = "source-over";
}

type Drawing = { draw: (seconds: number, pointer: Pointer, stream: Stream) => void };

function createRelief(canvas: HTMLCanvasElement): Drawing {
  const colors = TONE_COLORS.map((name) => getComputedStyle(canvas).getPropertyValue(name).trim());
  let scale = 0;
  let atlases: HTMLCanvasElement[] = [];
  return {
    draw(seconds, pointer, stream) {
      const context = canvas.getContext("2d");
      const { clientWidth: width, clientHeight: height } = canvas;
      if (!context || stream.glyphs.length === 0 || width === 0) return;
      const wanted = Math.min(devicePixelRatio, MAX_SCALE);
      if (wanted !== scale) {
        scale = wanted;
        atlases = LAYERS.map((layer) => atlasOf(layer, colors, scale));
      }
      if (canvas.width !== Math.round(width * scale)) canvas.width = Math.round(width * scale);
      if (canvas.height !== Math.round(height * scale)) canvas.height = Math.round(height * scale);
      context.setTransform(scale, 0, 0, scale, 0, 0);
      context.clearRect(0, 0, width, height);
      const frame = { context, width, height, seconds, pointer, stream };
      for (const [index, layer] of LAYERS.entries()) drawLayer(layer, atlases[index], scale, frame);
      drawGlow(frame);
    },
  };
}

const EASE = { position: 0.2, strength: 0.09 };

type ReliefProps = { entries: readonly JournalEntry[]; className?: string };

export function Relief({ entries, className }: ReliefProps) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const stream = useRef<Stream>({ glyphs: new Uint8Array(), tones: new Uint8Array() });
  const isOnScreen = useOnScreen(canvas);
  const { isMoving } = useMotion();

  useEffect(() => {
    stream.current = streamOf(entries);
  }, [entries]);

  useEffect(() => {
    const element = canvas.current;
    const area = element?.parentElement;
    if (!element || !area || !isOnScreen) return;
    const relief = createRelief(element);
    const pointer = { x: element.clientWidth / 2, y: element.clientHeight, strength: 0 };
    const target = { ...pointer };
    let frame = 0;
    let lastDraw = 0;
    let isActive = true;

    const follow = () => {
      pointer.x += (target.x - pointer.x) * EASE.position;
      pointer.y += (target.y - pointer.y) * EASE.position;
      pointer.strength += (target.strength - pointer.strength) * EASE.strength;
    };
    const drawStill = () => relief.draw(0, Object.assign(pointer, target), stream.current);
    const tick = (now: number) => {
      frame = requestAnimationFrame(tick);
      if (now - lastDraw < FRAME_MS) return;
      lastDraw = now;
      follow();
      relief.draw(now / 1000, pointer, stream.current);
    };
    const move = (event: PointerEvent) => {
      const box = element.getBoundingClientRect();
      Object.assign(target, { x: event.clientX - box.left, y: Math.max(event.clientY - box.top, 0), strength: 1 });
      if (!isMoving) drawStill();
    };
    const leave = () => {
      target.strength = 0;
      if (!isMoving) drawStill();
    };

    area.addEventListener("pointermove", move);
    area.addEventListener("pointerleave", leave);
    // The first frame waits for the font, or the characters would be drawn in a fallback and stay that way.
    void document.fonts.load('14px "Geist Mono"').finally(() => {
      if (!isActive) return;
      if (isMoving) frame = requestAnimationFrame(tick);
      else drawStill();
    });
    return () => {
      isActive = false;
      cancelAnimationFrame(frame);
      area.removeEventListener("pointermove", move);
      area.removeEventListener("pointerleave", leave);
    };
  }, [isMoving, isOnScreen]);

  return <canvas ref={canvas} aria-hidden className={className} />;
}
