// @ts-nocheck
try {
    send("[*] Native RASP Hunter & PHANTOM-BLOCKER gestartet...");

    var libdl = Process.findModuleByName("libdl.so") || Process.findModuleByName("libc.so");
    var dlopenPtr = libdl.findExportByName("android_dlopen_ext") || libdl.findExportByName("dlopen");
    var dlsymPtr = libdl.findExportByName("dlsym");
    
    var rawDlopen = new NativeFunction(libdl.findExportByName("dlopen"), 'pointer', ['pointer', 'int']);
    
    // Trick 17: Wir laden 'liblog.so' (die Android-Logging-Bibliothek). 
    // Sie ist 100% harmlos, hat keine RASP-Logik und liefert einen perfekten Handle zurück.
    var dummyPath = Memory.allocUtf8String("liblog.so");
    var validDummyHandle = rawDlopen(dummyPath, 1); 

    // 1. Der Phantom-Load-Blocker
    if (dlopenPtr) {
        Interceptor.attach(dlopenPtr, {
            onEnter: function (args) {
                try { this.libPath = args[0].readUtf8String(); } catch (e) {}
            },
            onLeave: function (retval) {
                if (!this.libPath) return;
                
                // Wenn die App den echten RASP laden will...
                if (this.libPath.indexOf("libdb0c.so") !== -1 || this.libPath.indexOf("dexguard") !== -1) {
                    send("[🔥 LOAD-BLOCKER] RASP Lade-Versuch blockiert!");
                    // ... jubeln wir ihr den Handle der harmlosen liblog.so unter!
                    retval.replace(validDummyHandle);
                    send("[🔥 LOAD-BLOCKER] Harmlose Phantom-Bibliothek geladen!");
                }
            }
        });
    }

    // 2. Die universelle Dummy-Funktion für Java
    // Gibt eine neutrale 0 zurück.
    var fakeJniMethod = new NativeCallback(function(env, clazz, arg1, arg2) {
        send("[🔥 JNI-SPOOFER] Native RASP-Prüfung aus Java neutralisiert!");
        return 0; 
    }, 'int64', ['pointer', 'pointer', 'pointer', 'pointer']);

    // 3. Der Universal-DLSYM Spoofer
    if (dlsymPtr) {
        Interceptor.attach(dlsymPtr, {
            onEnter: function(args) {
                try { this.symName = args[1].readUtf8String(); } catch(e) {}
            },
            onLeave: function(retval) {
                // Wenn Java in unserer Phantom-Lib nach RASP-Funktionen sucht...
                if (this.symName && (this.symName.indexOf("stackFrames") !== -1 || this.symName.indexOf("Java_o_") !== -1 || this.symName.indexOf("read") !== -1)) {
                    send("[🔥 DLSYM] Gebe Universal-Dummy für '" + this.symName + "' zurück!");
                    // ... geben wir unsere leere Dummy-Funktion zurück! Kein Absturz!
                    retval.replace(fakeJniMethod);
                }
            }
        });
    }

    send("[+] Phantom-Spoofer scharfgestellt. Bereit für alles!");

} catch (e) {
    send("[FATAL SCRIPT ERROR] " + e.message);
}