import os, re, shutil

# 1. Patch standalone cronus_boot.js if it exists on disk
if os.path.exists("cronus_boot.js"):
    shutil.copy2("cronus_boot.js", "cronus_boot.js.bak")
    js = open("cronus_boot.js", "r", encoding="utf-8", errors="ignore").read()
    # Replace memory page counts (20480 -> 4096, 65536 -> 16384) and byte sizes (1342177280 -> 268435456)
    js = re.sub(r"\b20480\b", "4096", js)
    js = re.sub(r"\b65536\b", "16384", js)
    js = re.sub(r"\b1342177280\b", "268435456", js)
    # Force shared: false
    js = re.sub(r"shared\s*:\s*!0|shared\s*:\s*true", "shared:false", js)
    # Point to the patched single-threaded wasm file
    js = js.replace("cronus_boot.wasm", "cronus_boot_nothreads.wasm")
    open("cronus_boot.js", "w", encoding="utf-8").write(js)
    print("Patched standalone cronus_boot.js (backup: cronus_boot.js.bak)")

# 2. Patch index.html (handles both standalone and packed archive modes via early DOM/JS hooks)
if os.path.exists("index.html"):
    shutil.copy2("index.html", "index.html.bak")
    html = open("index.html", "r", encoding="utf-8", errors="ignore").read()

    shim = """<script>
(() => {
  // 1. Force WebAssembly.Memory to match cronus_boot_nothreads.wasm (4096..16384 pages, non-shared)
  const OrigMemory = WebAssembly.Memory;
  WebAssembly.Memory = function(desc) {
    if (desc && (desc.initial === 20480 || desc.shared)) {
      desc = Object.assign({}, desc, { initial: 4096, maximum: 16384, shared: false });
    }
    return new OrigMemory(desc);
  };
  WebAssembly.Memory.prototype = OrigMemory.prototype;

  // 2. Disable pthread worker spawning while allowing the compiler worker
  const OrigWorker = window.Worker;
  window.Worker = function(url, opts) {
    const s = String(url || "");
    if (opts && opts.name === "cronus-compiler") {
      return new OrigWorker(url, opts);
    }
    if (s.includes("cronus_boot") || s.startsWith("blob:")) {
      console.warn("[nothreads] Blocked pthread Worker spawn:", s);
      return {
        postMessage() {},
        terminate() {},
        addEventListener() {},
        removeEventListener() {},
        onmessage: null,
        onerror: null
      };
    }
    return new OrigWorker(url, opts);
  };

  // 3. Redirect any fetch/XHR for cronus_boot.wasm -> cronus_boot_nothreads.wasm
  const origFetch = window.fetch;
  window.fetch = function(input, init) {
    if (typeof input === "string" && input.includes("cronus_boot.wasm")) {
      input = input.replace("cronus_boot.wasm", "cronus_boot_nothreads.wasm");
    }
    return origFetch.call(this, input, init);
  };
})();
</script>
"""

    if "<head>" in html:
        html = html.replace("<head>", "<head>\n" + shim, 1)
    else:
        html = shim + html

    open("index.html", "w", encoding="utf-8").write(html)
    print("Patched index.html (backup: index.html.bak)")
