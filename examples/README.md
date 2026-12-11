# Examples

Generic, target-neutral helper scripts that demonstrate how to use the
framework's dynamic-instrumentation layer. They are reusable templates,
not tied to any specific application.

## frida/
Small Frida snippets as starting points:

- `simple_template.js` - minimal hook skeleton
- `simple_return_patch.js` - override a method's return value
- `function_call_tracer.js` - log method invocations and arguments
- `trycatch_wrapper.js` - wrap hooks defensively in try/catch
- `android_log.js` - route output through the Android log
- `usb_log.js` - route output over a USB channel
- `debug_trace.js` - verbose tracing helper
- `rasp_hunter.js` - enumerate common RASP / environment checks
- `jni_mirror.js` - mirror and log JNI method calls
- `init_array_hook.js` - hook native `.init_array` entries
- `init_array_explorer.js` - explore `.init_array` initializers

Load them via the Frida Manager in the app, or adapt them for the MCP Frida tooling.