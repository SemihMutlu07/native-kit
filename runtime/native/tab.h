#pragma once
#import "host.h"
#import <WebKit/WebKit.h>

extern id<WKURLSchemeHandler> Assets(NSString *path, BOOL offline);
void CheckPages(Object args, NSString *script, Reply done);
void Run(Object args, NSString *script, Reply done);

// Holds playback while nobody is shown the view, unless the tab was opened with media.
@interface DMRWebView : WKWebView
@property(readonly) BOOL plays;
@end

// Shows nothing a page asks AppKit for while the tab is hidden.
@interface DMRTabWindow : NSWindow
@end

@interface DMRTab : NSObject <WKScriptMessageHandler>
@property(strong) WKWebView *web;
@property(strong) NSWindow *window;
@property(strong) NSString *key;
@property(strong) NSURL *origin;
@property BOOL local;
@property(strong) NSMutableArray *console, *messages, *network;
@property(strong) WKNavigation *pending;
@property BOOL persistent, offscreen, handoff, popups, media;
// The window only keeps a detached tab rendering and loading media; it is not shown or owned as offscreen.
@property BOOL mediaHost;
@property(strong) NSMutableArray *events;
// Events the cap threw away since the caller last read them.
@property NSUInteger dropped;
@property(copy) NSString *backend, *clockMode;
@property(copy) Reply navigation, uploadReply;
@property(copy) dispatch_block_t committed;
// Set from the end of the page's process until a load gives the tab another.
@property BOOL crashed;
// Answers what is running on the page now. Once it has answered, it does nothing.
@property(copy) Reply running;
@property(strong) NSURL *upload;
@property(copy) NSString *uploadRoot, *downloadDirectory;
@property(strong) NSMutableDictionary *downloads;
@property(strong) NSMutableArray *uploads;
// Pages that wait to be shown before they make a sound.
@property(strong) NSMutableArray *audio;
- (Object)status;
- (void)dispose;
- (void)event:(NSString *)type data:(Object)data;
- (void)eventV3:(NSString *)type data:(Object)data;
@end
@interface DMRTab (Network) <WKNavigationDelegate>
- (void)cookies:(id)values done:(Reply)done;
- (void)navigate:(NSString *)name url:(NSURL *)url timeout:(double)timeout done:(Reply)done;
@end
@interface DMRTab (Files) <WKUIDelegate,WKDownloadDelegate>
- (void)cancelTransfers;
- (void)acceptDownload:(WKDownload *)download;
- (Object)prepareUpload:(NSString *)name;
@end
@interface DMRTab (Windows) <NSWindowDelegate>
@end
@interface DMRTab (Quiet) <WKScriptMessageHandlerWithReply>
- (void)answerAudio:(NSString *)error;
@end
void DMRQuiet(DMRTab *tab, WKWebViewConfiguration *config);
extern NSString *const WKSceneState;
void ForgetWKScenes(NSString *key);
Object WKObservedTarget(DMRTab *tab, Object args);
Object SceneRustCall(NSString *name, Object args);
void DispatchScene(NSString *name, Object args, Reply done);
DMRTab *DMRTabForKey(NSString *key);
BOOL Local(NSURL *url);
BOOL Permitted(NSURL *url, NSURL *origin, BOOL local);
NSString *Clip(NSString *text);
void Append(NSMutableArray *list, id value);
Reply Deadline(double seconds, Reply done);
void DMRCancelTransfers(DMRTab *tab);
void Present(DMRTab *tab, BOOL offscreen);
// The store of a profile this process has claimed, or nil. ClaimProfile does the work once it has.
WKWebsiteDataStore *ProfileStore(NSUUID *uuid) API_AVAILABLE(macos(14));
void ClaimProfile(NSUUID *uuid, Reply done, dispatch_block_t work);
// Keep the store of a tab that has closed until what its pages saved is on disk.
void RestProfile(WKWebsiteDataStore *store);
void Profiles(Object args, Reply done);
Object Handoff(DMRTab *tab, BOOL show);
void PageScript(DMRTab *tab, NSString *body, Object args, BOOL isolated, Reply done);
void Capture(DMRTab *tab, NSString *output, NSArray *nodes, NSRect rect, Reply done);
void Perceive(DMRTab *tab, NSString *name, Object args, NSString *script, Reply done);
void WaitFor(DMRTab *tab, Object args, NSString *script, double expiry, BOOL patient, Reply done);
void Input(DMRTab *tab, Object args, NSString *script, Reply done);
void Popup(DMRTab *tab, NSURL *url);
// How a request answers that needs the page, or nil when the page has gone and the answer was that.
Reply OnPage(DMRTab *tab, Reply done);
