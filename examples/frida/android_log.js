// @ts-nocheck

// --- 1. Nativer Logcat Bypass ---
// Greift direkt auf die System-C-API zu. Schreibt sofort, überlebt jeden Crash.
const androidLog = new NativeFunction(
    Module.getExportByName("liblog.so", "__android_log_print"),
    "int", ["int", "pointer", "pointer"]
);
const tag = Memory.allocUtf8String("SAMPLE-FRIDA");

function logToLogcat(msgString) {
    let msg = Memory.allocUtf8String(msgString);
    androidLog(4, tag, msg); // 4 = INFO
}

logToLogcat("[*] Native RASP Hunter gestartet.");


// --- 2. Dateizugriffe (I/O) überwachen ---
const openPtr = Module.findExportByName("libc.so", "open");
const openatPtr = Module.findExportByName("libc.so", "openat");

function hookFileAccess(ptr, pathIdx) {
    if (!ptr) return;
    Interceptor.attach(ptr, {
        onEnter: function (args) {
            try {
                this.path = args[pathIdx].readUtf8String();
                if (!this.path) return;

                if (this.path.includes("/proc/") || 
                    this.path.includes("base.apk") || 
                    this.path.includes("frida") ||
                    this.path.includes("magisk") ||
                    this.path.includes("su")) {
                    
                    logToLogcat("[RASP-SCAN] Dateizugriff erkannt: " + this.path);
                }
            } catch (e) {}
        }
    });
}

hookFileAccess(openPtr, 0);   
hookFileAccess(openatPtr, 1); 


// --- 3. Das Laden der RASP-Bibliothek abfangen ---
const dlopenPtr = Module.findExportByName(null, "android_dlopen_ext") || Module.findExportByName(null, "dlopen");
if (dlopenPtr) {
    Interceptor.attach(dlopenPtr, {
        onEnter: function (args) {
            try {
                this.libName = args[0].readUtf8String();
            } catch (e) {}
        },
        onLeave: function (retval) {
            if (this.libName && this.libName.includes("libdb0c.so")) {
                logToLogcat("[!] RASP PROTEKTOR (libdb0c.so) IN DEN RAM GELADEN! Base Address: " + retval);
            }
        }
    });
}