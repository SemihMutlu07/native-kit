#import "tab.h"
#import <objc/runtime.h>

// A page can reach past its tab: to the clipboard, the speakers and windows of its own. The person
// at this Mac did not ask for any of it, so a tab that is not shown to them gets none of it.

// An embedding app has a clipboard of its own to look after, so there only these scripts
// stand between a page and the clipboard.
static NSString *const Clipboards = @"(() => {"
    "const {defineProperty, apply} = Reflect, Refusal = DOMException, Later = Promise;"
    "const {startsWith, toLowerCase} = String.prototype, {execCommand} = Document.prototype;"
    "const pin = (owner,name,value) => defineProperty(owner.prototype,name,{value,enumerable:true,writable:false,configurable:false});"
    "for (const name of ['read','readText','write','writeText']) if (globalThis.Clipboard) pin(Clipboard,name,{[name]() {"
    "return new Later((_,refuse) => refuse(new Refusal('The clipboard is not available here','NotAllowedError')));"
    "}}[name]);"
    "pin(Document,'execCommand',{execCommand(command,ui,value) {"
    "const name = apply(toLowerCase,`${command}`,[]);"
    "for (let i=0; i<3; i++) if (apply(startsWith,name,[i ? i>1 ? 'paste' : 'cut' : 'copy'])) return false;"
    "return apply(execCommand,this,[name,ui,value]);"
    "}}.execCommand);"
    "})()";

// WebKit reads and writes the clipboard in this process, by name. A session looks up its own names
// instead, so a page copies and pastes within the session. A person who is using a handoff window has
// made the app active and gets the real one.
static void KeepClipboard(void) {
    NSString *prefix = [NSString stringWithFormat:@"dormer.%@.",NSUUID.UUID.UUIDString];
    Method named = class_getClassMethod(NSPasteboard.class,@selector(pasteboardWithName:));
    NSPasteboard *(*lookup)(id, SEL, NSString *) = (void *)method_getImplementation(named);
    NSPasteboard *(^own)(id, NSString *) = ^(id type, NSString *name) {
        return lookup(type,@selector(pasteboardWithName:),NSApp.active ? name : [prefix stringByAppendingString:name]);
    };
    method_setImplementation(named,imp_implementationWithBlock(own));
    method_setImplementation(class_getClassMethod(NSPasteboard.class,@selector(generalPasteboard)),
        imp_implementationWithBlock(^(id type) { return own(type,NSPasteboardNameGeneral); }));
    atexit_b(^{ [lookup(NSPasteboard.class,@selector(pasteboardWithName:),[prefix stringByAppendingString:NSPasteboardNameGeneral]) releaseGlobally]; });
}

void DMRQuiet(WKWebViewConfiguration *config) {
    WKUserContentController *controller = config.userContentController;
    if (!Streaming()) [controller addUserScript:[[WKUserScript alloc] initWithSource:Clipboards
        injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:NO]];
    static dispatch_once_t once;
    if (Streaming()) dispatch_once(&once, ^{ KeepClipboard(); });
}
