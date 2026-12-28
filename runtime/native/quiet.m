#import "tab.h"
#import <objc/runtime.h>

// A page can reach past its tab: to the clipboard, the speakers and windows of its own. The person
// at this Mac did not ask for any of it, so a tab that is not shown to them gets none of it.

// These run in every frame before its page can, and a page cannot redefine them. The page may replace
// any built-in later, so only what is kept here is called. A frame still waiting for its first document
// has no script yet: a hostile page can speak or start an AudioContext there. Media elements are held anyway.
static NSString *const Sound = @"(() => {"
    "const {defineProperty, apply, construct} = Reflect, {then} = Promise.prototype;"
    "const Later = Promise, audio = globalThis.webkit?.messageHandlers?.audio, post = audio?.postMessage;"
    "const pin = (owner,name,value) => defineProperty(owner,name,{value,enumerable:true,writable:false,configurable:false});"
    "if (globalThis.SpeechSynthesis) pin(SpeechSynthesis.prototype,'speak',{speak() {}}.speak);"
    // The host answers once a person is shown the tab. A context waits for that, suspended.
    "const shown = run => apply(then,post ? apply(post,audio,[0]) : new Later(() => {}),[run]);"
    "const Native = globalThis.AudioContext;"
    "if (!Native) return;"
    "const {resume, suspend} = Native.prototype;"
    "const Held = new Proxy(Native,{__proto__:null,construct(target,values,derived) {"
    "const context = construct(target,values,derived);"
    "apply(suspend,context,[]);"
    "apply(then,shown(() => apply(resume,context,[])),[null,() => {}]);"
    "return context;"
    "}});"
    "pin(Native.prototype,'resume',{resume() { return shown(() => apply(resume,this,[])); }}.resume);"
    "pin(Native.prototype,'constructor',Held);"
    "for (const name of ['AudioContext','webkitAudioContext']) if (name in globalThis) pin(globalThis,name,Held);"
    "})()";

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

// A select or a paste request opens a menu over whatever app is in front, and waits for a person.
// Without items it shows nothing. It can only be cancelled once it tracks.
static void KeepMenus(void) {
    [NSNotificationCenter.defaultCenter addObserverForName:NSMenuDidBeginTrackingNotification object:nil queue:nil
        usingBlock:^(NSNotification *note) {
            NSMenu *menu = note.object;
            if (NSApp.active) return;
            [menu removeAllItems];
            [NSRunLoop.mainRunLoop performInModes:@[NSEventTrackingRunLoopMode,NSDefaultRunLoopMode] block:^{ [menu cancelTrackingWithoutAnimation]; }];
        }];
}

void DMRQuiet(DMRTab *tab, WKWebViewConfiguration *config) {
    WKUserContentController *controller = config.userContentController;
    [controller addScriptMessageHandlerWithReply:tab contentWorld:WKContentWorld.pageWorld name:@"audio"];
    NSMutableArray *sources = [NSMutableArray array];
    if (!tab.media) [sources addObject:Sound];
    if (!Streaming()) [sources addObject:Clipboards];
    for (NSString *source in sources) {
        [controller addUserScript:[[WKUserScript alloc] initWithSource:source
            injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:NO]];
    }
    static dispatch_once_t once;
    if (Streaming()) dispatch_once(&once, ^{ KeepClipboard(); KeepMenus(); });
}

@implementation DMRTabWindow
// AppKit says that a window under the owner's windows cannot be seen, and WebKit then stops drawing. A hidden
// window is never seen and still has a tab at work. A shown one is like any other window.
- (NSWindowOcclusionState)occlusionState {
    return self.alphaValue > 0 ? super.occlusionState : NSWindowOcclusionStateVisible;
}
// Date and colour pickers, suggestions and validation messages arrive as child windows.
- (void)addChildWindow:(NSWindow *)child ordered:(NSWindowOrderingMode)place {
    if (self.alphaValue > 0) [super addChildWindow:child ordered:place];
}
@end

@implementation DMRWebView {
    BOOL _held;
}
- (BOOL)plays {
    DMRTab *tab = (id)self.UIDelegate;
    // An embedding app that has the view in its own window shows it to a person.
    return tab.media || (self.window && !(self.window == tab.window && (tab.offscreen || tab.mediaHost)));
}
- (void)viewDidMoveToWindow {
    [super viewDidMoveToWindow];
    BOOL plays = self.plays;
    // WebKit wants each hold ended once, and a view moves through several hidden windows.
    if (_held == plays) [self setAllMediaPlaybackSuspended:_held = !plays completionHandler:nil];
    if (plays) [(DMRTab *)self.UIDelegate answerAudio:nil];
}
@end

@implementation DMRTab (Quiet)
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message
        replyHandler:(void (^)(id, NSString *))reply {
    if (((DMRWebView *)self.web).plays) return reply(@YES,nil);
    if (!self.audio) self.audio = [NSMutableArray array];
    [self.audio addObject:reply];
    // Every reply has to be used. A page that keeps asking loses its oldest question.
    if (self.audio.count > 64) {
        reply = self.audio.firstObject;
        [self.audio removeObjectAtIndex:0];
        reply(nil,@"Not shown");
    }
}
- (void)answerAudio:(NSString *)error {
    NSArray *waiting = self.audio.copy;
    [self.audio removeAllObjects];
    for (void (^reply)(id, NSString *) in waiting) reply(error ? nil : @YES,error);
}
@end
