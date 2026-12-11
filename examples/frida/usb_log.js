// @ts-nocheck

// 1. Nativer Logcat Bypass: Wir umgehen die Python-Konsole für absolute Sicherheit!
const androidLog = new NativeFunction(
    Module.getExportByName("liblog.so", "__android_log_print"),
    "int", ["int", "pointer", "pointer"]
);
const tag = Memory.allocUtf8String("SAMPLE-FRIDA");
const msg = Memory.allocUtf8String("!!! NATIVE RASP HUNTER IST ZU 100% AKTIV UND LÄUFT !!!");
androidLog(4, tag, msg); // 4 = INFO

// 2. Dateizugriffe (I/O) überwachen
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
                    
                    // Sende an Python Konsole
                    console.log("[RASP-SCAN] " + this.path);
                    
                    // Schreibe parallel in nativen Logcat!
                    let cPath = Memory.allocUtf8String("SCAN DETECTED: " + this.path);
                    androidLog(4, tag, cPath);
                }
            } catch (e) {}
        }
    });
}

hookFileAccess(openPtr, 0);
hookFileAccess(openatPtr, 1);

// 3. Das Laden der RASP-Bibliothek abfangen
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
                let loadMsg = Memory.allocUtf8String("!!! RASP PROTEKTOR (libdb0c.so) WIRD GELADEN !!! Base: " + retval);
                androidLog(4, tag, loadMsg);
            }
        }
    });
}