import { build, context } from "esbuild";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const distDir = path.join(__dirname, "dist");
const ortDistDir = path.join(distDir, "ort");

function copyOrtAssets() {
  fs.rmSync(ortDistDir, { recursive: true, force: true });
  fs.mkdirSync(ortDistDir, { recursive: true });
  const candidateDirs = [
    path.join(__dirname, "node_modules", "onnxruntime-web", "dist"),
    path.join(__dirname, "node_modules", "@huggingface", "transformers", "dist"),
  ];
  const allowedFiles = new Set([
    "ort-wasm-simd-threaded.jsep.mjs",
    "ort-wasm-simd-threaded.jsep.wasm",
    "ort-wasm-simd-threaded.mjs",
    "ort-wasm-simd-threaded.wasm",
  ]);

  let copied = 0;
  for (const dir of candidateDirs) {
    if (!fs.existsSync(dir)) continue;
    for (const file of fs.readdirSync(dir)) {
      if (allowedFiles.has(file)) {
        fs.copyFileSync(path.join(dir, file), path.join(ortDistDir, file));
        copied += 1;
      }
    }
  }
  console.log(`[build] Copied ${copied} ONNX Runtime assets into dist/ort/`);
}

const isWatch = process.argv.includes("--watch");

const buildOptions = {
  entryPoints: [path.join(__dirname, "offscreen", "offscreen.js")],
  bundle: true,
  outfile: path.join(distDir, "offscreen.bundle.js"),
  platform: "browser",
  format: "esm",
  target: ["chrome120", "firefox121"],
  sourcemap: false,
  minify: true,
  define: {
    "process.env.NODE_ENV": '"production"',
  },
  logLevel: "info",
};

copyOrtAssets();

if (isWatch) {
  const ctx = await context(buildOptions);
  await ctx.watch();
  console.log("[build] Watching offscreen/offscreen.js...");
} else {
  await build(buildOptions);
  console.log("[build] Built dist/offscreen.bundle.js");
}
