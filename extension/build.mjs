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
  const dir = path.join(__dirname, "node_modules", "onnxruntime-web", "dist");
  // The selected loader varies with browser capabilities (e.g. asyncify or JSPI).
  const loaders = fs.readdirSync(dir).filter(name => /^ort-wasm-simd-threaded(\.\w+)?\.mjs$/.test(name));
  if (!loaders.length) throw new Error("No ONNX Runtime loaders found.");
  for (const loader of loaders) {
    for (const file of [loader, loader.replace(/\.mjs$/, ".wasm")]) {
      fs.copyFileSync(path.join(dir, file), path.join(ortDistDir, file));
    }
  }
  console.log(`[build] Copied ${loaders.length} ONNX Runtime loader/WASM pairs`);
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
