// @ts-nocheck
try {
    send("[*] Native RASP Hunter & SW-FLUSS TRACER gestartet...");

    var libdl = Process.findModuleByName("libdl.so") || Process.findModuleByName("libc.so");
    var dlopenPtr = libdl.findExportByName("android_dlopen_ext") || libdl.findExportByName("dlopen");
    var dlsymPtr = libdl.findExportByName("dlsym");
    
    var rawDlopen = new NativeFunction(libdl.findExportByName("dlopen"), 'pointer', ['pointer', 'int']);
    var dummyPath = Memory.allocUtf8String("liblog.so");
    var validDummyHandle = rawDlopen(dummyPath, 1); 

    var oomHooked = false;

    // 1. Der Java-OOM-Tracker (Zeigt uns den exakten SW-Fluss der Bombe)
    function hookJavaOOM() {
        if (oomHooked) return;
        try {
            Java.perform(function() {
                var OOM = Java.use("java.lang.OutOfMemoryError");
                OOM.$init.overload('java.lang.String').implementation = function(msg) {
                    send("[💣 OOM BOMBE AUSGELÖST] " + msg);
                    var Log = Java.use("android.util.Log");
                    var Exception = Java.use("java.lang.Exception");
                    send("[🕵️ SW-FLUSS DER BOMBE]\n" + Log.getStackTraceString(Exception.$new()));
                    return this.$init(msg);
                };
                oomHooked = true;
                send("[+] Java OOM-Bomben Detektor aktiv!");
            });
        } catch (e) {}
    }

    if (dlopenPtr) {
        Interceptor.attach(dlopenPtr, {
            onEnter: function (args) {
                try { this.libPath = args[0].readUtf8String(); } catch (e) {}
            },
            onLeave: function (retval) {
                if (!this.libPath) return;
                if (this.libPath.indexOf("libdb0c.so") !== -1 || this.libPath.indexOf("dexguard") !== -1) {
                    send("[🔥 LOAD-BLOCKER] RASP blockiert -> Phantom geladen!");
                    retval.replace(validDummyHandle);
                    
                    // Sobald JNI geladen wird, ist die VM wach. Wir setzen den Tracker!
                    hookJavaOOM();
                }
            }
        });
    }

    // 2. Dummy für stackFrames mit SW-Fluss Trace
    var fakeStackFrames = new NativeCallback(function(env, clazz, intA, intB) {
        send("[🔥 JNI] stackFrames() aufgerufen!");
        try {
            Java.perform(function() {
                var Log = Java.use("android.util.Log");
                send("[🕵️ SW-FLUSS stackFrames]\n" + Log.getStackTraceString(Java.use("java.lang.Exception").$new()));
            });
        } catch(e) {}
    }, 'void', ['pointer', 'pointer', 'int', 'int']);

    // 3. Dummy für read() mit SW-Fluss Trace & Defuse-Versuch
    var fakeRead = new NativeCallback(function(env, clazz) {
        send("[🔥 JNI] read() aufgerufen!");
        try {
            Java.perform(function() {
                var Log = Java.use("android.util.Log");
                send("[🕵️ SW-FLUSS read]\n" + Log.getStackTraceString(Java.use("java.lang.Exception").$new()));
            });
        } catch(e) {}
        
        // DER ENTSCHÄRFUNGS-VERSUCH: Wir geben 0 statt 1 zurück!
        return 0; 
    }, 'int64', ['pointer', 'pointer']);

    var fakeUniversal = new NativeCallback(function(env, clazz) {
        return 0; 
    }, 'int64', ['pointer', 'pointer']);

    if (dlsymPtr) {
        Interceptor.attach(dlsymPtr, {
            onEnter: function(args) {
                try { this.symName = args[1].readUtf8String(); } catch(e) {}
            },
            onLeave: function(retval) {
                if (this.symName) {
                    if (this.symName.indexOf("stackFrames") !== -1) {
                        retval.replace(fakeStackFrames);
                    } 
                    else if (this.symName.indexOf("Java_o_onResult_read") !== -1 || this.symName.indexOf("Java_o_onResult_read__") !== -1) {
                        retval.replace(fakeRead);
                    }
                    else if (this.symName.indexOf("Java_o_") !== -1) {
                        retval.replace(fakeUniversal);
                    }
                }
            }
        });
    }

    send("[+] SW-Fluss Tracer & Anti-OOM scharfgestellt.");

} catch (e) {
    send("[FATAL SCRIPT ERROR] " + e.message);
}