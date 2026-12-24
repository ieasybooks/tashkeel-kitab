#!/usr/bin/env node
/** Assemble static Cloudflare Workers assets directory (`build/`) from `web/`, `dist/`, and `base/`. */
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const outDir = join(root, "build");

rmSync(outDir, { recursive: true, force: true });
mkdirSync(join(outDir, "fonts"), { recursive: true });

// Copy static web files
for (const file of ["index.html", "style.css", "app.js", "_headers", "demo-poster.png"]) {
  cpSync(join(root, "web", file), join(outDir, file));
}
cpSync(join(root, "web", "fonts"), join(outDir, "fonts"), { recursive: true });
cpSync(join(root, "base", "Kitab-Regular.woff2"), join(outDir, "fonts", "Kitab-Regular.woff2"));

// Copy compiled font binaries, benchmark JSON, and demo video to clean root URLs
cpSync(join(root, "dist", "TashkeelKitab.ttf"), join(outDir, "TashkeelKitab.ttf"));
cpSync(join(root, "dist", "TashkeelKitab.woff2"), join(outDir, "TashkeelKitab.woff2"));
cpSync(join(root, "dist", "benchmark.json"), join(outDir, "benchmark.json"));
cpSync(join(root, "dist", "TashkeelKitab-demo.mp4"), join(outDir, "demo.mp4"));

// Integrity & strict-CSP verification
const required = [
  "index.html",
  "style.css",
  "app.js",
  "_headers",
  "TashkeelKitab.ttf",
  "TashkeelKitab.woff2",
  "benchmark.json",
  "demo.mp4",
  "demo-poster.png",
  "fonts/Kitab-Regular.woff2",
  "fonts/IBMPlexSansArabic-Regular.woff2",
  "fonts/IBMPlexSansArabic-Medium.woff2",
  "fonts/IBMPlexSansArabic-SemiBold.woff2",
  "fonts/IBMPlexMono-Regular.woff2",
  "fonts/IBMPlexMono-Medium.woff2",
];

let totalBytes = 0;
for (const rel of required) {
  const full = join(outDir, rel);
  if (!existsSync(full)) {
    throw new Error(`Missing built asset: ${rel}`);
  }
  const sz = statSync(full).size;
  if (sz === 0) {
    throw new Error(`Empty built asset: ${rel}`);
  }
  totalBytes += sz;
}

const html = readFileSync(join(outDir, "index.html"), "utf8");
if (/<style[\s>]/i.test(html) || /\sstyle=/i.test(html)) {
  throw new Error("Inline <style> or style= attribute violates strict CSP");
}
if (/<script(?![^>]*\bsrc=)/i.test(html)) {
  throw new Error("Inline <script> violates strict CSP");
}

console.log(`Built ${required.length} assets into build/ (${(totalBytes / 1024 / 1024).toFixed(2)} MB total)`);
