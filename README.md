# refoundry - Android RE Research Framework

<p align="center"><img src="assets/logo.png" width="320" alt="refoundry logo"></p>

A Python-based automation utility designed for Android reverse engineering workflows.

This application automates the sequential execution of unpacking, binary hex patching, native library replacements, Smali modification, repackaging, cryptographic signing, ADB sideloading, and logcat tracing. It facilitates the local integration of static code analysis, dynamic instrumentation (Frida), and MITM proxying for applications, including native Java/Kotlin builds and Dart AOT-compiled (Flutter) applications. It additionally exposes an **MCP server** for controlled AI-agent operation (see §4.10).

refoundry is the public successor of a private development repository that I have worked on since August 2026; it starts with a fresh history.

⚠️ **Disclaimer:**

*This project is provided strictly for educational purposes and security research. The repository does not distribute copyrighted APK files or proprietary binaries. Users must supply legally obtained binaries. The tools are intended exclusively for local testing environments during security analysis.*

---

## 1. Software Architecture & Design Patterns

The application is written in Python and utilizes `tkinter` for its graphical user interface. To prevent the main thread from blocking during file I/O or computationally intensive operations, the architecture implements the Model-View-Controller (MVC) paradigm alongside an event-driven Service-Oriented Architecture (SOA).

* **Strict MVC Implementation:** The graphical user interfaces (Views) are decoupled from business logic. All data processing and subprocess executions are delegated to specific controllers (e.g., `WorkspaceController`, `FridaManagerController`, `DeviceFileManagerController`) and stateless service classes.
* **EventBus (Pub/Sub):** Cross-module communication is handled via a centralized event bus (`EventBus`). Background threads, such as those reading the ADB logcat output, processing RPC messages from Frida, or calculating code diffs, publish events that UI components subscribe to, preventing hard dependencies and Tkinter threading conflicts.
* **Pipeline Engine (Command Pattern):** The build and modification sequence is executed based on an iterable JSON configuration (`config.json`) rather than imperative hardcoding. The `PipelineEngine` instantiates classes implementing the `PipelineStep` interface for each configured operation (e.g., `SmartPatchStep`, `FridaInjectStep`, `LSPatchInjectStep`).

---

### 1.1 Directory Structure & Core Files

The framework is organized into a strictly modular directory structure, separating state management, business logic, background services, and graphical interfaces. Below is the comprehensive map of all application components:

```text
├── main.py                             # Entry point, dependency injection, and PATH resolution
├── gui.py                              # Main Tkinter application class and tab initialization
├── requirements.txt                    # Python dependencies (mitmproxy, frida-tools, etc.)
│
├── core/                               # Application core and data processing logic
│   ├── data_extractor.py               # Data extraction via JSONPath, Regex, or Byte-Offsets
│   ├── fuzzing_engine.py               # Opcode normalization and heuristic diffing search
│   ├── column_config_manager.py        # Logic and rules for custom API table columns
│   ├── column_display_manager.py       # Visibility management for custom UI columns
│   │
│   ├── application/                    # Global state and communication
│   │   ├── event_bus.py                # Central Pub/Sub event bus for decoupled messaging
│   │   ├── ki_exchange_model.py        # Shared Human<->AI tab sync coordinator (⬆ An KI / ⬇ Von KI / ⇅ Abgleich)
│   │   └── session_state.py            # Holds active patches (Hex, Smali, LibCarve, Libs)
│   │
│   ├── java/                           # Transparent Dalvik/ART Glass Debugger & Fusion VFS 2.0
│   │   ├── fusion_loader.py            # Unified Java<->Native loader (Prio-1 VFS overlays & self_cache)
│   │   └── glass_runner.py             # GlassAppRunner: lifecycle execution, View/Net recorders & Forks/Snapshots
│   │
│   ├── domain/                         # Domain models and custom exceptions
│   │   ├── exceptions.py               # PatchConflictException for build interruption
│   │   └── frida_models.py             # Dataclasses for Frida scripts, configs, and collections
│   │
│   ├── infrastructure/                 # Low-level system interactions
│   │   ├── command_runner.py           # Subprocess wrapper for blocking and live-stream execution
│   │   ├── config_manager.py           # Loads JSON configs and builds dynamic workspace paths
│   │   └── tool_manager.py             # Auto-downloader for Apktool, Node.js, Graphviz, Frida, etc.
│   │
│   ├── pipeline/                       # Build process orchestration
│       ├── engine.py                   # Translates JSON pipelines into sequential step execution
│       ├── step_interface.py           # Abstract base class (ABC) for all pipeline steps
│       └── steps/                      # Modular pipeline step implementations
│           ├── apk_steps.py            # Decompilation, Split-merging, and Manifest patching
│           ├── basic_steps.py          # Generic CLI commands and workspace mirroring
│           ├── hook_steps.py           # Injectors for Frida Gadget and LSPosed/TrustMeAlready
│           ├── patch_steps.py          # Appliers for Smali, Hex offsets, and custom native libs
│           └── trace_steps.py          # Background starters for ADB logcat tracing
│   │
│   └── native/                         # Native AArch64 static analysis + emulation (Native Studio)
│       ├── loader.py                   # ELF parser (segments, dynsyms, relocs, AArch64 detection)
│       ├── nindex.py                   # NativeIndex: XREF/CallGraph index (capstone, SHA-gated cache)
│       ├── unpack.py                   # UnpackRegistry: discover/decrypt packed libs via plugins
│       ├── engine_arm64.py             # Arm64Engine/Decoder: in-process AArch64 emulation
│       └── arm64mini.py                # Frozen CPU/Mem contract (shared with lipy 'ale_pure')
│
├── services/                           # Stateless background services
│   ├── active_session_service.py       # Konfliktsichere Persistenz aller aktiven Session-Patches (inkl. LibCarve)
│   ├── adb_network_service.py          # ADB proxy routing and mitmproxy certificate pushing
│   ├── api_db_service.py               # SQLite database operations for intercepted HTTP traffic
│   ├── callgraph_service.py            # RAM-based Callgraph edge/node relationship mapping
│   ├── device_file_service.py          # Sandbox navigation (run-as) and base64 file transfers
│   ├── exploration_service.py          # Recursive Callgraph traversal and deep-explore logic
│   ├── favorite_service.py             # Persistent storage and loading of favorite patch sets
│   ├── frida_compiler_service.py       # Node.js workspace setup and JS/TS compilation via frida-compile
│   ├── frida_server_service.py         # Reverse TCP-Tunneling and PortalService daemon handling
│   ├── frida_service.py                # Manager for persistent Frida scripts and snippets
│   ├── frida_sync_service.py           # Device sync (Push/Delete) to Scoped Storage via run-as
│   ├── ghost_log_service.py            # Native file-streaming tail listener for Logcat bypass
│   ├── graphviz_service.py             # DOT-format generation and SVG exporting for Callgraphs
│   ├── history_service.py              # Test session recording and Markdown report generation
│   ├── logcat_service.py               # Asynchronous ADB logcat trace capturing & Frida log routing
│   ├── mitm_addon.py                   # mitmdump Addon script injecting intercept logic into the proxy
│   ├── patch_service.py                # Evaluates original Smali against RAM cache for exact/structural matches
│   ├── profile_manager_service.py      # Manages ADB command templates (Intents & Logcat filters)
│   ├── proxy_service.py                # Subprocess controller for starting/stopping mitmdump
│   ├── smali_fs_service.py             # Cross-platform Dalvik path resolution and method extraction
│   ├── smali_parser.py                 # Regex-based extraction of methods, fields, and data flows
│   ├── smali_search_service.py         # Threaded RAM caching, pickling, and text indexing
│   ├── smali_struct_service.py         # Physical creation and injection of predefined Smali templates
│   ├── xref_service.py                 # Cross-Reference resolution for incoming method calls
│   ├── ghidra_service.py               # Ghidra headless decompile (Java scripts, stream+cancel+cache)
│   ├── flutter_api_extractor_service.py # Optional static Cognito/GraphQL/REST extractor (flutter_assets + libapp.so)
│   ├── ki_workspace_sync_service.py    # Mensch<->KI Sync fuer Workspace & API Inspector (seq + is_dirty Clobber-Schutz)
│   ├── libcarve_compiler_service.py    # ARM64 ASM + NDK clang C-Cave Recompiler + 16-KB ELF64 Segment Injection
│   ├── libcarve_pattern_service.py     # Relocation-masked Wildcard-AOB signature generator & multi-stage matcher
│   ├── native_emu_service.py           # Emulation service wrapping core/native (events, run/snapshot)
│   ├── workspace_overlay_service.py    # Zero-Build RAM/VFS 2.0 overlay collector for Smali/LibForge/LibCarve/Hex
│   ├── native_bridge/                  # On-device native helper bridge (README_native_bridge.md)
│   └── ghidra_scripts/                 # GhidraScripts: DecompileOne.java, SpeedAnalysis.java
│
├── mcp_server/                         # Model Context Protocol server (stdio + streamable HTTP, Groups A–N)
│
├── ui/                                 # Graphical User Interface (MVC Implementation)
│   ├── utils.py                        # Global UI utilities (e.g., Treeview copy-to-clipboard formatting)
│   │
│   ├── controllers/                    # Logic handlers receiving UI events
│   │   ├── debugger_controller.py          # Glass Dalvik+ARM64 debugger & Zero-Build live overlay controller
│   │   ├── device_file_manager_controller.py # File transfer and directory navigation coordinator
│   │   ├── favorite_patches_controller.py    # Patch loading and conflict handling via FuzzyMatcher
│   │   ├── frida_manager_controller.py       # Frida mode switching and device synchronization
│   │   ├── fuzzy_match_controller.py         # Fuzzy search execution and side-by-side diffing
│   │   ├── lib_carve_controller.py           # LibCarve controller (Outline/XREF/Graphs/Decompile/Patch/Compile)
│   │   ├── smali_cg_controller.py            # Treeview manipulation and live-filtering for Callgraphs
│   │   ├── smali_studio_controller.py        # Central hub for static analysis and XREF delegation
│   │   ├── workspace_controller.py           # Main pipeline executor (Build, Flash, Uninstall)
│   │   └── native_studio_controller.py       # Native Studio: disasm/emulation/Ghidra-decompile coordinator
│   │
│   ├── dialogs/                        # Popup windows and configuration dialogs
│   │   ├── column_dialogs.py           # Customization dialogs for API columns and visibility
│   │   ├── favorite_patches_dialog.py  # Manager UI for saved patch sets and live previews
│   │   ├── flutter_api_extract_dialog.py # Optional preview/import dialog for static Flutter/Dart API templates
│   │   ├── frida_manager_dialog.py     # IDE-like editor with Drawer-Pattern for Frida scripts
│   │   ├── fuzzy_matcher_dialog.py     # Conflict resolution UI for structural Smali deviations
│   │   ├── global_search_dialog.py     # Standalone real-time search window for the RAM index
│   │   ├── struct_dialog.py            # Generator UI for creating new Smali classes from templates
│   │   ├── native_fuzzy_match_dialog.py # Conflict resolution UI for relocated native Wildcard-AOB matches
│   │   └── native_search_dialog.py     # Global search window over NativeIndex (Symbol/String/Addr/ASM/AOB)
│   │
│   ├── tabs/                           # Main notebook sections
│   │   ├── api_inspector_tab.py        # HTTP traffic table, proxy controls, and ADB network routing
│   │   ├── app_manager_tab.py          # Lists installed packages and handles ADB pull operations
│   │   ├── debugger_tab.py             # Glass Debugger UI (Zone, Overlays, Disasm/Smali, Screen/Net/Timeline)
│   │   ├── device_file_manager_tab.py  # Treeview file explorer with asynchronous download progress
│   │   ├── history_tab.py              # Visualizes past patching sessions and test results
│   │   ├── launcher_logger_tab.py      # App launch intent controls and live color-coded console
│   │   ├── lib_carve_tab.py            # Workspace subtab 🔪 LibCarve (C / ASM / ELF Patch Studio)
│   │   ├── settings_tab.py             # Form for base paths and JSON-based pipeline customization
│   │   ├── smali_studio_tab.py         # Static analyzer interface (Editor, Outline, Callgraph, Data flows)
│   │   ├── workspace_tab.py            # Pipeline controls, Hex/Lib/LibForge/LibCarve/Smali Studio
│   │   ├── analyse_tab.py              # "Analyse" container hosting API Inspector + Native Studio
│   │   └── native_studio_tab.py        # Native Studio UI: Outline, Disasm table, Run-Panel, C-tabs
│   │
│   └── widgets/                        # Reusable custom UI components
│       ├── libcarve_editor_widget.py   # Split editor (Original ASM/C/Hex + Edit ASM/C-Cave/Hex) with lazy highlighting
│       └── smali_editor_widget.py      # Editor with viewport-based (debounced) regex syntax highlighting
│
├── data/                               # Persistent JSON data, snippets, profiles, and SQLite databases
├── tools/                              # External dependencies (auto-downloaded by ToolManager)
├── source/                             # Original target APK files (and local splits)
├── destination/                        # Output directory for patched, aligned, and signed APKs
└── archives/                           # Auto-generated backup directories containing build artifacts and trace logs

```

> **Also at the top level:** `config.example.json` (config template - copy to `config.json`), `.githooks/` (commit guard), `templates/` (Frida script templates), `config/` (UI layouts), and `examples/` (generic, target-neutral Frida helpers). The `data/`, `tools/`, `source/`, `destination/` and `archives/` directories are generated at runtime and are **git-ignored**.

## 2. Core Algorithms & Data Processing

### 2.1 Fuzzing Engine & Heuristic Matching

To maintain the applicability of Smali patches across different application versions, the software utilizes a two-stage heuristic search algorithm when static offsets fail.

* **Opcode Normalization:** Prior to code comparison, volatile metadata is stripped using regular expressions (e.g., `.line` directives, comments, and Dalvik registers are genericized).
* **Search Phases & Conflict Resolution:** The engine performs a fast signature-based search, followed by a global sequence-matching (`difflib`) across the RAM cache. If the pipeline encounters a `PatchConflictException` during a build, the build is paused, and an interactive Fuzzy Matcher UI is launched to let the user visually resolve the discrepancy.

### 2.2 Text Rendering & Threading (Smali Studio)

Decompiled Smali files can be excessively large. To prevent UI freezing:

* **Viewport Lazy-Highlighting:** The regex-based syntax highlighting engine evaluates only the currently visible viewport rather than the entire text buffer, debounced via scroll events.
* **Asynchronous Diffing:** For side-by-side code comparisons, the `SequenceMatcher.get_opcodes()` calculation is dispatched to a background daemon thread.

### 2.3 Call Graph & Data Flow Analysis

The framework creates a complete RAM-indexed representation of the disassembled Smali code.

* **XREF Resolution:** Cross-references (incoming/outgoing method calls) and class fields/string data flows are extracted via regex parsing (`SmaliStudioParser`).
* **Visual Exploration:** A `CallGraphExplorationService` maps the entire execution path recursively. This graph can be exported as a vector-based `.svg` file using the embedded Graphviz engine for external analysis.

---

## 3. System Requirements & Bootstrapping

The framework requires **Python 3.12** (or any supported 3.x) and a Java Development Kit (JDK).

### Local setup

```bash
# Create a virtual environment (Python 3.12 recommended)
python -m venv .venv

# Install dependencies
pip install -r requirements.txt
pip install -r requirements-dev.txt      # tests / dev tooling

# Create your local, per-machine config (git-ignored):
# copy config.example.json -> config.json and set BASE_DIR to this repo's path

# Enable the commit guard (versioned pre-commit secret/path scanner)
git config core.hooksPath .githooks

# Run
python main.py
```

**Automated Bootstrapping (`ToolManager` & `main.py`):**
Upon execution (`main.py`), the application initiates a `bootstrap_environment()` routine. It dynamically resolves Android SDK paths (like `zipalign`) and downloads missing third-party binaries:

* **Java Utilities:** `apktool`, `APKEditor.jar`, `uber-apk-signer.jar`, `lspatch.jar`, `TrustMeAlready.apk`.
* **Dynamic Instrumentation:** `libfrida-gadget.so` (v17+).
* **Web/Render Engines (Windows):** A portable Node.js runtime (for `frida-compile`) and a portable Graphviz environment (for Callgraph SVG rendering) are automatically downloaded to handle operations seamlessly without requiring system-wide installations.

Absolute paths to these executables are dynamically injected into the runtime `os.environ["PATH"]`.

---

## 4. Module Specifications

### 4.1 App Manager

Integrates ADB commands to extract APK files directly from a connected Android device (`pm list packages -3` -> `pm path` -> `adb pull`). Alternatively, users can import local APKs (including base and split configurations). It automatically detects the target CPU architecture and configures the workspace dynamically.

### 4.2 Smali Studio (Static Analyzer)

An integrated text editor for Dalvik bytecode manipulation.

* **RAM Indexing:** Caches entire application sources in memory (serialized via `pickle`) for instant global searches.
* **Structural Generation:** Allows users to inject predefined Smali templates (`snippets.json`) or create entirely new valid `.smali` class files on the disk via the `SmaliStructManager`.

### 4.3 Patch Management & Build Pipeline

Coordinates source code modifications and dynamically reconstructs the application. Supported modifications include **Smali Patches**, **Hex Patches**, **LibCarve Patches** (`ARM64 ASM` / `C-Cave` / `Hex` mit Wildcard-AOB via `libcarve_patch`), **Native Library Replacements** (`.so` exchange), and **LibForge Additive Libraries** (`inject_added_libs`).

* **Manifest & Build Strategies:** The pipeline supports diverse decompilation/build strategies (`apktool`, `apkeditor`, `aapt2`). It handles Split-APK merging automatically and manipulates the `AndroidManifest.xml` on the fly to inject the Network Security Config (NSC) or the `android:debuggable` flag.
* **LSPatch Injection:** Automates the integration of Non-Root Xposed modules (like `TrustMeAlready`) into the target application by dynamically invoking the `lspatch.jar` during the build sequence.
* **RASP Evasion & SELinux Compliance:** The Frida Gadget is disguised (e.g., renamed to `libmetrics.so`) to bypass static string-based RASP memory scans. Additionally, `inotify` hooks are disabled (`"on_change": "ignore"`) to prevent SELinux-induced crashes.
* **Native Lib Alignment:** The workspace UI includes a dynamic toggle for `extractNativeLibs`. Disabling this enforces uncompressed native libraries with proper `zipalign -p -f 4`.

### 4.4 API Inspector (DAST / MITM Proxy)

Integrates `mitmdump` as a subprocess to monitor and manipulate HTTP/S traffic.

* **Live Traffic DB:** Writes all network packets into a local SQLite backing store (`api_traffic.db`).
* **Custom Extraction Logic:** Features a `ColumnConfigManager` allowing users to define custom table columns populated by extracting data dynamically from HTTP payloads via JSONPath, Regex, or specific Byte-Offsets.
* **Network Routing:** Configures Android Global Proxy settings over USB or WLAN dynamically and pushes CA-Certificates directly to the device.

### 4.5 Frida Advanced Manager (V8 & QuickJS)

A comprehensive IDE-like interface for managing and injecting dynamic instrumentation scripts written in modern JavaScript/TypeScript. It natively supports four distinct operational modes:

1. **Listen Mode:** The gadget opens a port. The framework establishes a TCP-over-USB tunnel and injects scripts on demand.
2. **Connect Mode (Reverse Connection):** The framework spawns a local `frida.PortalService` daemon. The app acts as a client, allowing hot-reloading.
3. **Script Mode (Build-Integrated):** A selected script is compiled via Node.js during the build phase and physically embedded into the APK.
4. **ScriptDirectory Mode:** The gadget monitors a specific directory on the device for on-the-fly execution (synchronization handled via `run-as`).

**The Ghost Protocol (Native File Trace):**
To bypass strict Android Zygote `stdout` restrictions, Logcat truncation, and UI-blocking timeouts during time-critical loops, the framework provides a "Ghost Log" fallback. By utilizing Frida's C-level File API (`frida_file_comm_extensive.js`) to write logs directly to `/data/data/{APP_PACKAGE}/ghost.log` and establishing a synchronous `adb shell run-as tail -f` background listener, the framework captures analysis data in real-time, completely bypassing the standard Android log buffers.

**MCP control:** Operating modes, app start behaviour (`pause_on_load`), network/ScriptDirectory, the build switch (`INJECT_FRIDA`) as well as scripts and collections can be controlled entirely through the MCP server (§4.10); scripts and collections carry `version` + `description` like the other artefacts, and the device sync (collection → device) is gated.

### 4.6 Device File Explorer

An integrated graphical file manager leveraging the `run-as` binary wrapper via ADB to bypass Android's Scoped Storage limitations, allowing direct navigation of the application's isolated sandbox (`/data/data/{APP_PACKAGE}/`) on non-rooted devices. Features include threaded downloads/uploads with progress tracking and direct file manipulation.

### 4.7 Test Management & History Tracker

Automatically records test sessions, including the deployed configurations, applied patches, and environmental observations. Data is retained persistently in `RE_History.json` and a SQLite Database. The framework also generates aggregated Markdown reports (`Sample_RE_Log.md`) compiling injected codes and testing results suitable for vulnerability disclosures and documentation.

### 4.8 LibForge (Native Lib Builder)

Extends the "Native Lib Replacer" with **creating, compiling, importing and additively
injecting your own native libraries**. It is a tab in the workspace next to the Replacer.

* **Editor & compile:** C code with syntax highlighting; compiled with the NDK `clang` to `lib<name>.so`
  (`NativeCompilerService`). Build errors appear live in the console (`CommandRunner.run_live` → EventBus).
* **Import:** A prebuilt `.so` can be imported through a file dialog (no source or build needed).
* **Management:** Persisted in `data/native_libs.json` + `data/native_libs/<id>/` (`NativeLibManager`).
  Libs can be switched **active/inactive** (without deleting them) and **deleted** by button or the Delete key;
  a **recompile overwrites** the `.so`. Description and code are stored alongside the lib. Each lib also carries a `version` (mirrored into the description as `[vX]`); persistence is **conflict-safe** (atomic + three-way merge, see §4.10), so GUI and MCP changes do not overwrite each other.
* **Toolchain:** The `ToolManager` detects an installed NDK, downloads it if needed
  (pinned `NDK_FALLBACK_VERSION`), verifies `clang` and injects the toolchain `bin` into the `PATH`
  dynamically. The pipeline step `inject_added_libs` (in `BUILD_NATIVE`) adds all **active**
  libs to `lib/<abi>/` (clobber guard: it never overwrites real app libs).
* **Loading:** stays manual via a Smali patch. LibForge shows and copies the `System.loadLibrary` snippet;
  **Smali Studio** additionally offers a **loadLibrary helper** with a dropdown of the active libs
  (typo-free, inserts the Smali block at the cursor).
* **Config keys** (`config_manager.py` / `config.json`): `NDK_DIR`, `DEFAULT_ABI`, `DEFAULT_API_LEVEL`,
  `NDK_FALLBACK_VERSION`.

### 4.9 ExeDeploy (Executable Runner + Sync)

Extends LibForge with **deploying, running, synchronising and cleaning up** your own native
**executables** (PIE binaries such as `skb_oracle`), without root, strictly through `adb` + `run-as`.
A target with `OUTPUT_KIND = executable` is not injected via `loadLibrary` but controlled through a
**"Deploy & Run" panel**.

* **Runner (`DeviceExecService`):** Pushes the binary and selectable runtime dependencies into a
  directory that allows execution (default `/data/local/tmp`), `chmod 755`; on-device **input staging** of
  app-home files (`run-as <pkg> cat … > <run_dir>/…`, no PC round trip); **non-blocking**
  execution (in parallel to the app) with a live stream; `Stop` ends the local process **and** the remote one
  (`pkill`); `Cleanup`; optional result `pull`.
* **Coloured, tagged console:** stdout/stderr are written as `[<exe>] …` to the colour-coded console
  of the "🚀 App Start & Live-Log" tab (EventBus event `EXEC_OUTPUT`); green = stdout, red = stderr,
  optionally one colour per executable (`EXEC_COLOR_PER_EXE`).
* **Two places, one controller:** the same `ExecRunPanel` appears in the LibForge tab **and**
  in the "App Start & Live-Log" tab; both use the shared `ExecRunController`
  (`app.exec_run_controller`). The target dropdown lists all executable targets
  (`NativeLibManager.get_executables()`).
* **File manager integration:** The buttons **"📂 Executable-Ordner"** (run dir, shell domain via
  `adb shell ls`) and **"📁 App-Ordner"** (app home, `run-as`) jump straight into the file explorer.
  The file manager also supports **multi-file and recursive folder upload**
  (`push_files`/`push_dir`) and a **shell-domain mode** (`/data/local/tmp`).
* **Local↔remote sync (`DeviceSyncService`):** Push/pull between the local target folder and the run dir
  with a **local versioned backup** before every overwrite (`data/exec_backups/<tag>/<ts>/`,
  retention `EXEC_BACKUP_KEEP`).
* **Config keys** (`config_manager.py` / `config.json`): `EXEC_RUN_DIR_DEFAULT`, `EXEC_BACKUP_KEEP`,
  `EXEC_COLOR_PER_EXE`.
* **Non-rooted / privacy:** only `adb` + `run-as`, never `su`; capture files
  stay on the device thanks to on-device staging (results are pulled only on explicit request).

### 4.10 MCP Server (AI Agent Control & Human-AI Sync)

Exposes the framework through the **Model Context Protocol** (`mcp_server/`), so that an AI client (e.g. Claude Desktop) can drive analysis and preparation remotely, in a **prepare-and-observe operating model**: the agent prepares and observes, the user builds, flashes and starts in the GUI (or checks patches directly through `native.glass_run` with `zone="live"`).

* **Two transports:** a **stdio server** (spawned by the desktop client) and an optional **HTTP server** (`127.0.0.1`, managed on the GUI page "🔌 MCP"). Both share `config.json`.
* **Gating in three levels (`registry.py` + `gating.py`):** **P** (prepare) and **O** (observe) are free; **G** (gated: build/flash/start, file manager, delete, device sync, session write) requires a per-tool switch **+** a category approval (`caps`) **+** `confirm=true`. Every call goes through `runtime.run` (gating → execution under an EventBus collector → audit log `data/mcp_audit.jsonl`); GUI permissions are re-read on every call.
* **Tool catalogue (groups A–N):** workspace/config, Smali analysis, LibForge, patch favourites (incl. `type="libcarve"`), build/flash, file manager, executables (ExeDeploy), capture/logs, DAST/API (incl. `api.extract_flutter_static` and `api.import_templates`), history, self-description, **Frida** (14 tools), **group M (native)** and **group N (LibCarve)**.
* **Group M, native (`native.*`, 23+ tools):** static analysis and in-process emulation of native AArch64 `.so` files: `targets`/`unpack` (P, decrypts via plugin)/`status`, then `load`/`index` (XREF/call graph, SHA-gated cache)/`search`/`xref`/`disasm`/`read_bytes`/`callgraph`/`decompile` (Ghidra C, cached)/`functions`/`strings`; **emulation:** `run` + `run_break`; **lifter:** `lift`; **debug/verify/glass:** `step`/`resume`/`verify`/`coverage`/`snapshot`/`resolveptr`/`rebase` as well as `native.glass_run` (`zone="original|live|destination"`), `native.glass_state`, `native.glass_control`, `native.glass_fork`, `native.net_log` and `native.ui_*`. This group covers static analysis and emulation/simulation (runtime hooking on the device → `frida.*`); target-specific decryption lives in the git-ignored `native_plugins/` + `data/native/`.
* **Group N, LibCarve (`libcarve.*`, 20 tools):** full MCP parity with the LibCarve studio: `libcarve.libs`, `libcarve.outline`, `libcarve.search` (`func|str|asm|aob|addr`), `libcarve.inspect_func`, `libcarve.decompile`, `libcarve.xrefs`, `libcarve.callgraph`, `libcarve.datagraph`, `libcarve.match_pattern`, `libcarve.assemble_preview` (dry run + budget check), `libcarve.patch_list`/`patch_add`/`patch_update`/`patch_remove`, `libcarve.cave_save`, `libcarve.annotate`, `libcarve.gui_focus`, `libcarve.session_get`, plus the gated `libcarve.session_set` (`session_write`) and `libcarve.compile` (`build`).
* **`🤖 KI-Sync` (`KiExchangeModel` & `KiWorkspaceSyncService`):** The top window bar offers **⬆ An KI** (to AI), **⬇ Von KI** (from AI), **⇅ Abgleich** (reconcile) and **Reiter ▾** (tabs). Besides *Native Studio* and *Debugger*, **🔧 Workspace** (incl. LibCarve focus and editor drafts in `data/ki_exchange/workspace_sync.json` with `seq` conflict detection and `is_dirty` overwrite protection) and **🌐 API Inspector** (`api_sync.json`) are fully wired.
* **Versioning discipline (mandatory):** Libs, patch favourites **and** Frida scripts/collections carry `version` + `description` (mirrored into the description as `[vX]`). A bug fix on the same path → `*.update` with a version bump; a new approach → `*.create`/`*.add` (the original stays untouched). Without a bump the framework warns but still saves (warn-but-allow).
* **Conflict-safe persistence (`core/infrastructure/json_store.py`):** GUI and MCP run as separate processes. All JSON stores (`native_libs.json`, `favorite_patches.json`, `active_session.json`, `frida_scripts.json`) and `config.json` are written **atomically** (temp file + `os.replace`) and merged with a **three-way merge** (key = `id`/`name`) or synchronised by an mtime-driven reload (`reload_if_changed`), so parallel changes are not lost.
* **Non-rooted / privacy:** the same `adb`/`run-as` limits as the GUI; personal values and keys stay local (tools return labels, lengths and booleans instead of plain text).

### 4.11 Native Studio (AArch64 Analysis & Emulation)

Static analysis **and** in-process emulation of native AArch64 libraries (`.so`). The goal is to understand white-box cryptography and reproduce it in pure Python (interoperability without the native lib). Part of the **Analyse** tab (next to the API Inspector).

* **Core (`core/native/`):** `loader.py` parses ELF (segments, dynsyms, relocs); `nindex.py` builds an **XREF/call-graph index** (capstone, SHA-gated cache under `data/native/<plugin>/index/`); `engine_arm64.py` + `arm64mini.py` emulate AArch64 in-process (frozen CPU/memory contract, **backwards compatible with lipy `ale_pure`**; `run()` is byte-identical, with the additive sibling methods `run_from`/`step_block` for resume and single-step); `unpack.py` decrypts packed libs through target-specific plugins (git-ignored).
* **GUI (`native_studio_tab.py` + `native_studio_controller.py`):** four-column layout (plus a collapsible **C decompilation column** with chip tabs and drag & drop): **Outline** (named dynsym functions + `sub_<addr>` functions discovered by the index + grey data symbols; short-name toggle, column sorting + checkbox filter) · **Disassembly** as a table (▶/address/raw bytes/mnemonic/operands, branch and data tags, Ctrl+A/C) · **Run panel** (entry/args/SP/maxins/stubs/snapshot; run favourites as a "working view" via a top-bar popup) → registers/flags/memory/coverage via emulation (breakpoints/step/resume in `native_emu_service`; GUI wiring to follow). Data and code symbols are separated by `st_info`; data symbols show a hex dump instead of code.
* **Ghidra decompile (`services/ghidra_service.py` + `ghidra_scripts/*.java`):** Headless decompilation of single functions as **native Java GhidraScripts** (Jython was removed in Ghidra 12.x), with live streaming, **⏹ Abbrechen** (cancel) and a per-function cache (`func_<vaddr>.c`). The C code opens in **tabs** (one per function) with clickable `FUN_`/`LAB_`/`DAT_` jumps, C syntax highlighting and a mouse-over tooltip (fully qualified signature).
* **MCP:** the same static **and emulation** capabilities can be driven remotely through **group M (`native.*`, incl. `run`/`run_break`)** (see §4.10).
* **IP separation:** target-specific decryption and data stay in the git-ignored `native_plugins/` + `data/native/`; the framework itself stays generic.

### 4.12 LibCarve (Native C / ASM / ELF Decompiler & Patch Studio)

The counterpart to Smali Studio and LibForge for **existing native `.so` libraries**, integrated as its own tab **`🔪 LibCarve (C / ASM)`** in the workspace right next to **`🛠 LibForge`** (the existing **Hex Patcher (Flutter / C++)** remains unchanged).

* **Analysis & RAM index (`core/native/loader.py`, `core/native/nindex.py` `_FMT=5`):** Discovers libraries automatically from the unpacked APK and from `data/vfs_selfcache/` (self-unpacked `.so` files). Builds a cached RAM index with exports, JNI functions, imports, synthetic stripped `sub_<hex>` functions, the outgoing call graph, a data graph (string/reloc accesses via `ADRP`/`ADD`/`LDR`) and a 16 KB alignment and W^X segment check (`elf_summary()`).
* **Smali Studio parity in the GUI (`lib_carve_tab.py`, `lib_carve_controller.py`, `libcarve_editor_widget.py`):**
  * **Left notebook:** `Outline` (incl. filter), `Call Graph`, `Data Graph`, `Eigene Caves` (reusable cave templates), branch `Historie` (`◀`/`▶`).
  * **Right notebook:** `Bibliothek` (ELF64 segments and a jump to the Java JNI counterpart in Smali Studio), `XREF (Incoming)`, `Calls (Outgoing)` and `🔍 Globale Suche` (symbol, string, address, `ASM/Kante`, `Wildcard-AOB`).
  * **Split editor:** a read-only view on top (`Split ASM+C`, `ASM`, `Decompiled C` via `GhidraService`, `Hex`); below it an editable patch field (`ARM64 ASM`, `C-Cave`, `Hex`) with debounced lazy viewport highlighting and a live byte-budget display.
* **Three-stage recompiler (`LibCarveCompilerService`):**
  1. Short `ARM64 ASM` patches (`<= original size`): overwritten in place with automatic `NOP` padding.
  2. Longer `ASM` blocks: an automatic 16 KB aligned `PF_R|PF_X` cave segment at the end of the ELF64 file plus a branch trampoline.
  3. **`C-Cave`:** compiles C code with the NDK `clang` (`-fPIC -nostdlib`), links a new `PT_LOAD` segment (16 KB aligned for Android 15/16) and redirects the hook cleanly.
* **Favourites & wildcard AOB matching (`LibCarvePatternService`, `NativeFuzzyMatchDialog`):** Stores a relocation-tolerant wildcard signature for every patch (`??` over PC-relative offsets in `ADRP`/`BL`/`ADD`/`LDR`) plus anchor strings. When a patch is loaded onto a new app version, a three-stage resolution applies (symbol → AOB → anchor fuzzy match), including a candidate dialog.
* **Build and studio bridges:** direct shortcuts to the debugger (`🐞 Debugger`, `🔴 BP`, `▶️ Live testen`) and physical integration into `BUILD_NATIVE` & `BUILD_FLUTTER` through `ApplyLibCarvePatchesStep` (`"libcarve_patch"`).

### 4.13 Glass Debugger, Sandbox Management & Zero-Build Live Overlays

Runs Dalvik Smali and native AArch64 libraries together under a transparent VFS 2.0 (`GlassAppRunner`, `NativeFusionLoader`, `DebuggerController`):

* **Three execution states (`Stand` in the top bar / `Zone` in the debugger):**
  * **`Original` (`zone="original"`):** Unmodified code from `source/` without active workspace patches.
  * **`Live-Patches` (`zone="live"`, zero-build):** Overlays the clean `source/` with all active changes from **Smali Studio**, **LibForge**, **LibCarve**, **Hex Patcher** and **Native Lib Replacer** directly in RAM / VFS 2.0 (`WorkspaceOverlayResolver`). **No APK build** is required; `source/` and the clean `self_cache` files on disk stay untouched. `NativeFusionLoader._find_vfs_overlay` loads patched `.so` overlays with **priority 1**, ahead of `self_cache`.
  * **`Build-Stand` (`zone="destination"`):** Runs the APK state physically built into `destination/`, without duplicate RAM overlays.
  * Under `⚙ Optionen ▾`, *Smali Studio*, *LibCarve* and *LibForge/Hex* can be switched on and off individually for `Zone = live`; the manual input field `Wurzel:` (root) overrides any automatic zone resolution if needed.
* **Sandbox management vs. `🤖 KI-Sync`:**
  * **Left (`Fork` / `Merge` / `Projekt`):** Isolated local parallel instances in the VFS (`main` vs. forks under `data/projects/`) for the user's own app-data and patch experiments.
  * **Right (`🤖 KI-Sync`):** Exchange between GUI tabs and AI/MCP through `data/ki_exchange/` (`⬆ An KI`, `⬇ Von KI`, `⇅ Abgleich`, `Reiter ▾`).

### 4.14 Static Flutter/Dart API Extractor (Optional)

An optional analysis tool in the debugger (`⚙ Optionen ▾ → 🔍 Statische Flutter/Engine-APIs extrahieren…`, the `Netz` toolbar button `🔍 Engine-APIs…`, and MCP `api.extract_flutter_static` / `api.import_templates`):

* Scans `assets/flutter_assets/.env*`, JSON configs, `strings.xml` and strings from `libapp.so` purely statically, without booting the 27 MB Flutter engine.
* Detects **AWS Cognito Auth**, **AppSync / GraphQL** queries/mutations/API keys and **REST** endpoints and presents them as editable checkbox templates in the `FlutterApiExtractDialog` before import. Only after explicit confirmation are the selected templates written to `api_traffic.db` (API Inspector).
