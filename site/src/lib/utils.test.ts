/** Proves the class merger keeps the custom sizes of the theme next to a colour. */
import assert from "node:assert/strict";
import test from "node:test";
import { cn } from "./utils.ts";

test("a custom size survives next to a colour, and a later size still replaces it", () => {
  assert.equal(cn("text-title", "text-fg"), "text-title text-fg");
  assert.equal(cn("text-display text-fg"), "text-display text-fg");
  assert.equal(cn("text-title", "text-display"), "text-display");
  assert.equal(cn("text-fg", "text-mute"), "text-mute");
});
