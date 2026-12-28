#import "tab.h"
#import <QuartzCore/QuartzCore.h>
#import <IOSurface/IOSurface.h>

void Append(NSMutableArray *events, id entry) {
    if (events.count >= 200) [events removeObjectAtIndex:0];
    [events addObject:entry];
}

static NSMutableDictionary<NSString *,DMRTab *> *tabs;
// Reservations live on the main thread so pending opens and forks count too.
static NSMutableSet<NSString *> *sceneTabs, *pendingSceneTabs;
// The borrowed WKWebView ABI remains separate. Scene draws only when requested
// by an embedded host, from the same frame used by scene_query.
extern IOSurfaceRef dormer_scene_copy_surface(const uint8_t *key, size_t len, uint8_t *stamp) CF_RETURNS_RETAINED;
@interface DMRSceneView : NSView {
    @public uint8_t stamp[64];
}
@property(copy) NSString *tabId;
@property NSSize viewport;
@end

@implementation DMRSceneView
- (BOOL)isFlipped { return YES; }
- (void)mouseDown:(NSEvent *)event {
    if (!self.tabId || NSIsEmptyRect(self.bounds)) return;
    NSPoint p = [self convertPoint:event.locationInWindow fromView:nil];
    Object args = @{@"tabId":self.tabId, @"action":@"click",
        @"x":@(p.x * self.viewport.width / self.bounds.size.width),
        @"y":@(p.y * self.viewport.height / self.bounds.size.height)};
    DispatchScene(@"preview_act",args,^(Object result){ (void)result; });
}
@end

static NSMutableDictionary<NSString *,DMRSceneView *> *sceneViews;

static BOOL UpdateSceneView(DMRSceneView *view, NSString *key) {
    NSData *data = [key dataUsingEncoding:NSUTF8StringEncoding];
    IOSurfaceRef surface = dormer_scene_copy_surface(data.bytes,data.length,view->stamp);
    if (!surface) return NO;
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    NSSize size = NSMakeSize(IOSurfaceGetWidth(surface)/2.0,IOSurfaceGetHeight(surface)/2.0);
    if (!NSEqualSizes(view.viewport,size)) {
        view.viewport = size;
        [view setFrameSize:size];
    }
    view.layer.contentsScale = 2;
    view.layer.contents = CFBridgingRelease(surface);
    [CATransaction commit];
    return YES;
}

uint64_t dormer_host_scene_view(const void *bytes, size_t length) {
    @autoreleasepool {
        if (Streaming() || !NSThread.isMainThread) return 0;
        NSString *key = Text(bytes,length);
        if (!key || ![sceneTabs containsObject:key]) return 0;
        if (!sceneViews) sceneViews = [NSMutableDictionary dictionary];
        DMRSceneView *view = sceneViews[key];
        if (!view) {
            view = [[DMRSceneView alloc] initWithFrame:NSZeroRect];
            view.tabId = key;
            view.wantsLayer = YES;
            if (!UpdateSceneView(view,key)) return 0;
            sceneViews[key] = view;
        }
        return (uintptr_t)(__bridge void *)view;
    }
}

// The PNGs that save without output wrote, by tab. They go when the tab does.
static NSMutableDictionary<NSString *,NSMutableArray<NSString *> *> *shots;

static Object KeepShot(NSString *key, Object args) {
    NSMutableDictionary *saved = [args mutableCopy];
    saved[@"output"] = [NSTemporaryDirectory() stringByAppendingPathComponent:
        [NSUUID.UUID.UUIDString stringByAppendingPathExtension:@"png"]];
    if (!shots) shots = [NSMutableDictionary dictionary];
    if (!shots[key]) shots[key] = [NSMutableArray array];
    [shots[key] addObject:saved[@"output"]];
    return saved;
}

static void DropShots(NSString *key) {
    for (NSString *path in shots[key]) [NSFileManager.defaultManager removeItemAtPath:path error:nil];
    [shots removeObjectForKey:key];
}

static BOOL DMRCanAddTab(NSString *key) {
    return !tabs[key] && ![sceneTabs containsObject:key] && ![pendingSceneTabs containsObject:key]
        && tabs.count + sceneTabs.count + pendingSceneTabs.count < 32;
}

static void SubmitScene(Object (^operation)(void), Reply done) {
    SceneSubmit(operation, ^(Object result) {
        // Pending opens may already be queued for the replacement worker.
        if ([result[@"code"] isEqual:@"worker_lost"]) [sceneTabs removeAllObjects];
        done(result);
    });
}

static void SubmitSceneCall(NSString *name, Object args, Reply done) {
    SubmitScene(^Object { return SceneRustCall(name,args); }, done);
}

static void WaitForScene(Object probe, double deadline, Reply done) {
    SubmitSceneCall(@"preview_wait_for",probe,^(Object result) {
        if (![result[@"code"] isEqual:@"timeout"] || ![result[@"clockMode"] isEqual:@"live"])
            return done(result);
        double left = deadline - NSProcessInfo.processInfo.systemUptime;
        if (left <= 0) return done(result);
        id job = Current();
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,MIN(0.016,left)*NSEC_PER_SEC),dispatch_get_main_queue(), ^{
            Resume(job, ^{ WaitForScene(probe,deadline,done); });
        });
    });
}

// Scene would wait for the result on the one thread that serves every tab. Look first, act once without
// expect, then wait as preview_wait_for does. The answers are the ones Scene gives.
static void ActAndWait(Object args, Reply done) {
    NSMutableDictionary *probe = [args[@"expect"] mutableCopy], *action = [args mutableCopy];
    probe[@"tabId"] = args[@"tabId"];
    probe[@"timeoutMs"] = @0;
    [action removeObjectForKey:@"expect"];
    SubmitScene(^Object {
        Object seen = SceneRustCall(@"preview_wait_for",probe);
        if (seen[@"error"] && ![seen[@"code"] isEqual:@"timeout"]) return Outcome(seen,@"rejected");
        // An idle page says nothing about this action, so that alone may hold already.
        if (!seen[@"error"] && ![probe[@"condition"] isEqual:@"network_idle"])
            return Outcome(Failure(@"The expected result is already on the page"),@"rejected");
        return Decoded(SceneRustCall(@"preview_act",action));
    }, ^(Object sent) {
        if (sent[@"error"]) return done(sent);
        double deadline = NSProcessInfo.processInfo.systemUptime + [args[@"expect"][@"timeoutMs"] ?: @15000 doubleValue]/1000;
        WaitForScene(probe,deadline,^(Object seen) {
            if (!seen[@"error"]) return done(Outcome(sent,@"verified"));
            // The event was sent, whatever kept the condition from holding.
            NSMutableDictionary *told = [Outcome(seen,[seen[@"code"] isEqual:@"cancelled"] ? sent[@"outcome"] : @"timeout") mutableCopy];
            told[@"scrolled"] = sent[@"scrolled"];
            done(told);
        });
    });
}

void DispatchScene(NSString *name, Object args, Reply done) {
    if ([name isEqual:@"preview_wait_for"] && (Streaming() || getenv("DORMER_SCENE_WORKER"))) {
        // The tab lane remains reserved, while the worker can serve unrelated tabs.
        NSMutableDictionary *probe = [args mutableCopy];
        probe[@"timeoutMs"] = @0;
        double deadline = NSProcessInfo.processInfo.systemUptime + [args[@"timeoutMs"] ?: @15000 doubleValue]/1000;
        return WaitForScene(probe,deadline,done);
    }
    if (args[@"expect"] && (Streaming() || getenv("DORMER_SCENE_WORKER"))) return ActAndWait(args,done);
    NSString *key = args[@"tabId"] ?: @"default";
    NSString *newKey = [name isEqual:@"preview_open"] ? key : args[@"newTabId"];
    if (newKey) {
        if (!DMRCanAddTab(newKey)) return done(Failure(@"Duplicate tab or tab limit reached"));
        if (!pendingSceneTabs) pendingSceneTabs = [NSMutableSet set];
        [pendingSceneTabs addObject:newKey];
    }
    SubmitSceneCall(name,args,^(Object result) {
        if (newKey) {
            [pendingSceneTabs removeObject:newKey];
            if (!result[@"error"] && !result[@"fallback"]) {
                if (!sceneTabs) sceneTabs = [NSMutableSet set];
                [sceneTabs addObject:newKey];
            }
        }
        DMRSceneView *view = sceneViews[key];
        if ([name isEqual:@"preview_close"] && result[@"closed"]) {
            [sceneTabs removeObject:key];
            DropShots(key);
            view.tabId = nil;
            [view removeFromSuperview];
            view.layer.contents = nil;
            [sceneViews removeObjectForKey:key];
        } else if (view && !result[@"error"] && ![name isEqual:@"scene_diff"] &&
                   (!args[@"sceneId"] || [name isEqual:@"preview_act"])) {
            UpdateSceneView(view,key);
        }
        done(result);
    });
}

NSView *DMRView(NSString *tab) { return tabs[tab ?: @"default"].web; }
DMRTab *DMRTabForKey(NSString *key) { return tabs[key ?: @"default"]; }

// Downloads told to stop whose files are still there.
static NSUInteger stopping;

@implementation DMRTab
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
    if (!message.frameInfo.isMainFrame) return;
    id body = message.body ?: NSNull.null;
    if (![NSJSONSerialization isValidJSONObject:@[body]] ||
        [NSJSONSerialization dataWithJSONObject:@[body] options:0 error:nil].length > 65536) return;
    if ([message.name isEqual:@"diagnostics"]) Append(_console, body);
    else if (_local && Local(message.frameInfo.request.URL)) Append(_messages, body);
}
- (void)record:(Object)event {
    _dropped += _events.count >= 200;
    Append(_events,event);
}
- (void)event:(NSString *)type data:(Object)data {
    [self record:@{@"type":type,@"tabId":_key,@"data":data,@"v":@2}];
}
- (void)eventV3:(NSString *)type data:(Object)data {
    [self record:@{@"type":type,@"tabId":_key,@"data":data,@"v":@3}];
}
- (Object)status {
    return @{@"tabId":_key, @"url":_web.URL.absoluteString ?: @"", @"title":_web.title ?: @"",
        @"loading":@(_web.loading), @"viewport":@{@"width":@(_web.bounds.size.width),@"height":@(_web.bounds.size.height)},
        @"visible":@((BOOL)(_window.visible && !_offscreen && !_mediaHost)),@"offscreen":@(_offscreen),@"handoff":@(_handoff),
        @"crashed":@(_crashed), @"backend":_backend ?: @"wk", @"clockMode":_clockMode ?: @"live"};
}
- (void)dispose {
    _committed = nil;
    ForgetWKScenes(_key);
    for (NSString *path in _downloads.allKeys) {
        stopping++;
        [_downloads[path] cancel:^(NSData *data) {
            (void)data;
            [NSFileManager.defaultManager removeItemAtPath:path error:nil];
            stopping--;
        }];
    }
    [_downloads removeAllObjects];
    DMRCancelTransfers(self);
    [self answerAudio:@"Closed"];
    [_web stopLoading];
    RestProfile(_web.configuration.websiteDataStore);
    [_web.configuration.userContentController removeAllScriptMessageHandlers];
    _web.navigationDelegate = nil;
    _web.UIDelegate = nil;
    [_web removeFromSuperview];
    [_window close];
    DropShots(_key);
    [tabs removeObjectForKey:_key];
}
@end

// The process is about to end. A stopped download removes its file a moment later, so wait for that.
void DisposeTabs(void) {
    NSArray<DMRTab *> *all = tabs.allValues;
    for (DMRTab *tab in all) [tab dispose];
    double end = NSProcessInfo.processInfo.systemUptime + 2;
    while (stopping && NSProcessInfo.processInfo.systemUptime < end) Pump();
    // An upload under way could stage its copy during that wait.
    for (DMRTab *tab in all) DMRCancelTransfers(tab);
    for (NSString *key in shots.allKeys) DropShots(key);
}

void CloseTabs(void) {
    for (NSString *key in sceneTabs.allObjects) DispatchScene(@"preview_close",@{@"tabId":key},^(Object closed) { (void)closed; });
    DisposeTabs();
}

Reply Deadline(double seconds, Reply done) {
    __block Reply pending = done;
    id job = Current();
    // dispatch_after may come late by a tenth of its delay, and by far more in a process the system holds back.
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER,0,DISPATCH_TIMER_STRICT,dispatch_get_main_queue());
    Reply finish = ^(Object result) {
        Reply callback = pending;
        pending = nil;
        dispatch_source_cancel(timer);
        if (callback) Resume(job, ^{ callback(result); });
    };
    dispatch_source_set_timer(timer,dispatch_time(DISPATCH_TIME_NOW,seconds*NSEC_PER_SEC),DISPATCH_TIME_FOREVER,NSEC_PER_MSEC);
    dispatch_source_set_event_handler(timer, ^{ if (pending) finish(Problem(@"timeout",@"Operation timed out")); });
    dispatch_resume(timer);
    // A cancel is a deadline that comes early.
    OnCancel(job,finish);
    return finish;
}

static DMRTab *NewTab(NSString *key) {
    DMRTab *tab = [DMRTab new];
    tab.key = key;
    tab.console = [NSMutableArray array];
    tab.messages = [NSMutableArray array];
    tab.network = [NSMutableArray array];
    tab.events = [NSMutableArray array];
    tab.downloads = [NSMutableDictionary dictionary];
    tab.uploads = [NSMutableArray array];
    return tab;
}

static void Configure(DMRTab *tab, WKWebViewConfiguration *config, NSRect rect, NSString *hook) {
    WKUserContentController *controller = config.userContentController;
    if (tab.local) [controller addScriptMessageHandler:tab name:@"native"];
    [controller addScriptMessageHandler:tab name:@"diagnostics"];
    [controller addUserScript:[[WKUserScript alloc] initWithSource:hook injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:YES]];
    DMRQuiet(tab,config);
    tab.web = [[DMRWebView alloc] initWithFrame:rect configuration:config];
    tab.web.navigationDelegate = tab;
    tab.web.UIDelegate = tab;
    tabs[tab.key] = tab;
}

void Popup(DMRTab *parent, NSURL *url) {
    if (!parent.popups || parent.local || !Permitted(url,parent.origin,NO)) return;
    DMRTab *child = NewTab(NSUUID.UUID.UUIDString);
    if (!DMRCanAddTab(child.key)) return;
    child.origin = parent.origin;
    child.persistent = parent.persistent;
    child.media = parent.media;
    WKWebViewConfiguration *config = parent.web.configuration;
    NSString *hook = config.userContentController.userScripts.firstObject.source;
    config.userContentController = [WKUserContentController new];
    Configure(child,config,parent.web.bounds,hook);
    if (!child.web.superview) {
        // Same as a default tab: keep the detached popup in a hidden window so media loads.
        Present(child,YES);
        child.offscreen = NO;
        child.mediaHost = YES;
    }
    [child navigate:@"preview_navigate" url:url timeout:15 done:^(Object status) {
        if (status[@"error"] || tabs[parent.key] != parent) [child dispose];
        [parent event:status[@"error"] ? @"popup.failed" : @"popup.opened" data:status];
    }];
}

static void OpenWK(NSString *key, Object args, NSString *hook, double timeout, Object fallback, Reply done);

static void Open(NSString *key, Object args, NSString *hook, double timeout, Reply done) {
    if (!DMRCanAddTab(key)) return done(Failure(@"Duplicate tab or tab limit reached"));
    NSURL *url = [NSURL URLWithString:args[@"url"]];
    NSString *root = args[@"root"];
    if (!Permitted(url,nil,root != nil)) return done(Failure(@"Expected HTTP(S), about:blank or kit://app/ with root"));
    if ([args[@"lockOrigin"] boolValue] && [url.absoluteString isEqual:@"about:blank"])
        return done(Failure(@"An origin lock requires a concrete origin"));
    if (root && (!root.isAbsolutePath || args[@"profile"])) return done(Failure(@"Local tabs need an absolute root and ephemeral profile"));
    NSString *requestedBackend = args[@"backend"] ?: @"wk";
    if ([requestedBackend isEqual:@"wk"]) return OpenWK(key,args,hook,timeout,nil,done);
    // This capability check is stateless. Only the owner thread loads a document.
    Object check = SceneRustCall(@"scene_can_open", args);
    if (check[@"error"]) return done(check);
    // Scene plays no media, so asking for it is asking for WebKit.
    if ([check[@"ok"] boolValue] && [args[@"media"] boolValue])
        check = @{@"ok":@NO, @"reason":@"unsupported_feature", @"detail":@"wk_host_feature_requested"};
    if (![check[@"ok"] boolValue]) {
        if (![requestedBackend isEqual:@"auto"])
            return done(Problem(@"unsupported_backend", check[@"detail"] ?: @"Unsupported Scene option"));
        return OpenWK(key,args,hook,timeout,check,done);
    }
    DispatchScene(@"preview_open",args,^(Object result) {
        if (![result[@"fallback"] boolValue]) return done(result);
        @try { OpenWK(key,args,hook,timeout,result,done); }
        @catch (NSException *e) { done(Failure(e.reason)); }
    });
}

static void OpenWK(NSString *key, Object args, NSString *hook, double timeout, Object fallback, Reply done) {
    NSURL *url = [NSURL URLWithString:args[@"url"]];
    NSString *root = args[@"root"];
    if ([args[@"clock"] isEqual:@"manual"])
        return done(Problem(@"unsupported_backend", @"Manual deterministic clock requires backend='scene'"));
    WKWebsiteDataStore *store;
    if (args[@"profile"]) {
        NSUUID *uuid = [[NSUUID alloc] initWithUUIDString:args[@"profile"]];
        if (!uuid) return done(Failure(@"Expected UUID profile"));
        if (@available(macOS 14, *)) store = ProfileStore(uuid);
        else return done(Failure(@"Persistent profiles require macOS 14"));
        if (!store) return ClaimProfile(uuid,done,^{ OpenWK(key,args,hook,timeout,fallback,done); });
    } else {
        store = WKWebsiteDataStore.nonPersistentDataStore;
        // Start WebKit networking in parallel with AppKit on a new, empty store.
        [store.httpCookieStore getAllCookies:^(NSArray *cookies) { (void)cookies; }];
    }
    [NSApplication sharedApplication];
    if (Streaming()) [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    config.preferences.javaScriptCanOpenWindowsAutomatically = NO;
    config.websiteDataStore = store;
    DMRTab *tab = NewTab(key);
    tab.backend = @"wk";
    tab.clockMode = @"live";
    if (fallback) {
        NSString *port = url.port ? [@":" stringByAppendingString:url.port.stringValue] : @"";
        NSString *origin = url.host.length ? [NSString stringWithFormat:@"%@://%@%@", url.scheme, url.host, port] : @"about:blank";
        [tab eventV3:@"backend.fallback" data:@{@"reason":fallback[@"reason"] ?: @"unsupported_feature",
            @"detail":fallback[@"detail"] ?: @"routed_to_wk", @"origin":origin}];
    }
    tab.persistent = args[@"profile"] != nil;
    tab.popups = [args[@"popups"] boolValue];
    tab.media = [args[@"media"] boolValue];
    tab.uploadRoot = args[@"uploadRoot"];
    tab.downloadDirectory = args[@"downloadDirectory"];
    for (NSString *field in @[@"uploadRoot",@"downloadDirectory"]) {
        NSString *path = args[field];
        BOOL directory = NO;
        if (path && (!path.isAbsolutePath || ![NSFileManager.defaultManager fileExistsAtPath:path isDirectory:&directory] || !directory))
            return done(Failure(@"Expected an absolute directory"));
    }
    if ([args[@"open"] boolValue] && [args[@"offscreen"] boolValue]) return done(Failure(@"Choose open or offscreen"));
    tab.origin = [args[@"lockOrigin"] boolValue] ? url : nil;
    tab.local = root != nil;
    if (root) {
        id<WKURLSchemeHandler> assets = Assets(root,NO);
        if (!assets) return done(Failure(@"Cannot open asset directory"));
        [config setURLSchemeHandler:assets forURLScheme:@"kit"];
    }
    if (tab.uploadRoot && !(tab.origin || tab.local)) return done(Problem(@"policy",@"Uploads require an origin lock or local root"));
    tabs[key] = tab;
    Reply start = ^(Object result) {
        if (result[@"error"]) { [tab dispose]; return done(result); }
        NSRect rect = NSMakeRect(0,0,[args[@"width"] ?: @1024 doubleValue],[args[@"height"] ?: @768 doubleValue]);
        Configure(tab,config,rect,hook);
        if ([args[@"safari"] boolValue]) tab.web.customUserAgent = @"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
        BOOL offscreen = [args[@"offscreen"] boolValue];
        if (offscreen || [args[@"open"] boolValue]) Present(tab,offscreen);
        else if (!tab.web.superview) {
            // A detached view never loads media. Keep it in a hidden offscreen window,
            // but leave the tab marked detached so input and status stay the same.
            Present(tab,YES);
            tab.offscreen = NO;
            tab.mediaHost = YES;
        }
        [tab navigate:@"preview_open" url:url timeout:timeout done:^(Object status) {
            if (status[@"error"]) [tab dispose];
            done(status);
        }];
    };
    if (![args[@"blockAssets"] boolValue]) return start(@{});
    Reply compiled = Deadline(timeout,start);
    NSMutableArray *rules = [NSMutableArray array];
    Object block = @{@"type":@"block"};
    [rules addObject:@{@"trigger":@{@"url-filter":@".*",@"resource-type":@[@"media",@"font",@"image"]},@"action":block}];
    for (NSString *filter in @[@"doubleclick",@"google-analytics",@"/ads/",@"/tracker/"]) {
        [rules addObject:@{@"trigger":@{@"url-filter":filter},@"action":block}];
    }
    NSString *json = [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:rules options:0 error:nil] encoding:NSUTF8StringEncoding];
    [WKContentRuleListStore.defaultStore compileContentRuleListForIdentifier:@"dormer.assets.v2" encodedContentRuleList:json completionHandler:^(WKContentRuleList *list, NSError *error) {
        if (!list) return compiled(Failure(error.localizedDescription));
        [config.userContentController addContentRuleList:list];
        compiled(@{});
    }];
}

void WebCall(NSString *name, Object args, NSString *script, Reply done) {
    if ([name isEqual:@"preview_check"] || [name isEqual:@"preview_compare"]) return CheckPages(args,script,done);
    if ([name isEqual:@"preview_run"]) return Run(args,script,done);
    if (!tabs) tabs = [NSMutableDictionary dictionary];
    NSString *key = args[@"tabId"] ?: @"default";
    if (!key.length || key.length > 128) return done(Failure(@"Invalid tab ID"));
    DMRTab *tab = tabs[key];
    if ([name isEqual:@"preview_snapshot"] && [args[@"save"] boolValue] && !args[@"output"] && (tab || [sceneTabs containsObject:key]))
        args = KeepShot(key,args);
    double timeout = [args[@"timeoutMs"] ?: @15000 doubleValue] / 1000;
    if ([name isEqual:@"preview_profiles"]) return Profiles(args,Deadline(timeout,done));
    if ([name isEqual:@"preview_open"]) return Open(key,args,script,timeout,done);
    BOOL act = [name isEqual:@"preview_act"];
    if (!tab && act && ![sceneTabs containsObject:key]) return done(Problem(@"unknown_tab",@"Unknown tab"));
    if (!tab) return DispatchScene(name,args,done);
    // While the handoff window is shown, a person has the tab. Reads, handoff and close still work.
    if (tab.handoff && [@[@"preview_act",@"preview_navigate",@"preview_evaluate",@"preview_send",@"preview_set_cookies",
        @"preview_back",@"preview_forward",@"preview_reload",@"preview_resize"] containsObject:name])
        return done(Problem(@"human_control",@"A person has this tab. Pass show:false to preview_handoff to take it back"));
    if ([name isEqual:@"preview_status"]) return done(tab.status);
    if ([name isEqual:@"preview_close"]) { [tab dispose]; return done(@{@"closed":key}); }
    if ([name isEqual:@"preview_handoff"]) return done(Handoff(tab,[args[@"show"] boolValue]));
    if ([name isEqual:@"preview_events"]) {
        NSArray *events = tab.events.copy;
        NSUInteger dropped = tab.dropped;
        [tab.events removeAllObjects];
        tab.dropped = 0;
        return done(dropped ? @{@"events":events,@"dropped":@(dropped)} : @{@"events":events});
    }
    // A load gives a tab whose page has gone another. Whatever else is asked needs the page.
    if (![@[@"preview_navigate",@"preview_reload"] containsObject:name] && !(done = OnPage(tab,done))) return;
    if ([@[@"preview_navigate",@"preview_back",@"preview_forward",@"preview_reload"] containsObject:name]) {
        NSURL *url = args[@"url"] ? [NSURL URLWithString:args[@"url"]] : nil;
        return [tab navigate:name url:url timeout:timeout done:done];
    }
    if ([name isEqual:@"preview_resize"]) {
        NSSize size = NSMakeSize([args[@"width"] doubleValue],[args[@"height"] doubleValue]);
        // Resize the window only while it still holds the view; an embedded view is sized directly.
        if (tab.window && tab.web.window == tab.window) [tab.window setContentSize:size];
        else [tab.web setFrameSize:size];
        return done(tab.status);
    }
    if (act) return Input(tab,args,script,done);
    Reply answer = done;
    done = Deadline(timeout, ^(Object result) {
        tab.committed = nil;
        answer(result);
    });
    tab.running = done;
    if ([name isEqual:@"preview_evaluate"]) {
        NSString *body = [NSString stringWithFormat:@"return await (\n%@\n);",args[@"expression"]];
        return PageScript(tab,body,@{},NO,done);
    }
    if ([name isEqual:@"preview_cookies"] || [name isEqual:@"preview_set_cookies"]) return [tab cookies:args[@"cookies"] done:done];
    if ([name isEqual:@"preview_send"] || [name isEqual:@"preview_receive"]) {
        if (!tab.local || !Local(tab.web.URL)) return done(Failure(@"IPC requires a local page"));
        if ([name isEqual:@"preview_send"]) return PageScript(tab,script,args,NO,done);
        NSArray *messages = tab.messages.copy;
        [tab.messages removeAllObjects];
        return done(@{@"messages":messages});
    }
    Perceive(tab,name,args,script,done);
}
