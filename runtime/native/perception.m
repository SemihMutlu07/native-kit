#import "tab.h"

void PageScript(DMRTab *tab, NSString *body, Object args, BOOL isolated, Reply done) {
    WKContentWorld *world = isolated ? WKContentWorld.defaultClientWorld : WKContentWorld.pageWorld;
    [tab.web callAsyncJavaScript:body arguments:@{@"options":args} inFrame:nil inContentWorld:world
        completionHandler:^(id value, NSError *error) {
            if (error) return done(Problem(@"javascript",error.userInfo[@"WKJavaScriptExceptionMessage"] ?: error.localizedDescription));
            Object result = @{@"value":value ?: NSNull.null};
            if (![NSJSONSerialization isValidJSONObject:result] || Encoded(result).length > 1048576)
                return done(Failure(@"Expected a JSON result up to 1 MiB"));
            done(result);
        }];
}

// A patient wait has had its condition checked. An error then is a page on its way out, not an answer.
void WaitFor(DMRTab *tab, Object args, NSString *script, double expiry, BOOL patient, Reply done) {
    if (NSProcessInfo.processInfo.systemUptime >= expiry) return done(Problem(@"timeout",@"Condition timed out"));
    __block BOOL asked = YES;
    __block __weak dispatch_block_t mine;
    // Whoever waits clears committed when the wait is over, and a later wait sets its own.
    dispatch_block_t again = ^{
        if (asked && tab.committed == mine) WaitFor(tab,args,script,expiry,patient,done);
        asked = NO;
    };
    mine = again;
    // WebKit can drop the answer of a document that another replaces. Ask the new one.
    tab.committed = again;
    PageScript(tab,script,args,![args[@"condition"] isEqual:@"network_idle"],^(Object result) {
        if (!asked || tab.committed != again) return;
        if (result[@"error"] ? patient : ![result[@"value"] boolValue])
            return dispatch_after(dispatch_time(DISPATCH_TIME_NOW,40*NSEC_PER_MSEC),dispatch_get_main_queue(),again);
        asked = NO;
        done(result);
    });
}

// Draw in view coordinates on the returned image. The live document never changes.
static void Mark(NSImage *image, NSArray *nodes) {
    [image lockFocus];
    NSDictionary *style = @{NSFontAttributeName:[NSFont boldSystemFontOfSize:12],NSForegroundColorAttributeName:NSColor.whiteColor};
    for (Object node in nodes) {
        Object box = node[@"box"];
        CGFloat x = [box[@"x"] doubleValue], y = image.size.height-[box[@"y"] doubleValue];
        NSRect rect = NSMakeRect(x,y-[box[@"height"] doubleValue],[box[@"width"] doubleValue],[box[@"height"] doubleValue]);
        if (!NSIntersectsRect(rect,NSMakeRect(0,0,image.size.width,image.size.height))) continue;
        [NSColor.systemRedColor set];
        [NSBezierPath strokeRect:rect];
        NSString *label = [node[@"mark"] stringValue];
        CGFloat width = [label sizeWithAttributes:style].width+8;
        x = MAX(0,MIN(image.size.width-width,x));
        y = MAX(0,MIN(image.size.height-18,y-18));
        NSRectFill(NSMakeRect(x,y,width,18));
        [label drawAtPoint:NSMakePoint(x+4,y+1) withAttributes:style];
    }
    [image unlockFocus];
}

void Capture(DMRTab *tab, NSString *output, NSArray *nodes, NSRect rect, Reply done) {
    WKSnapshotConfiguration *config = [WKSnapshotConfiguration new];
    if (!NSIsEmptyRect(rect)) config.rect = rect;
    config.afterScreenUpdates = tab.web.window != nil && !tab.offscreen;
    [tab.web takeSnapshotWithConfiguration:config completionHandler:^(NSImage *shot, NSError *error){
        if (!shot) return done(Failure(error.localizedDescription));
        if (nodes.count) Mark(shot,nodes);
        CGImageRef image = [shot CGImageForProposedRect:NULL context:nil hints:nil];
        if (!image) return done(Failure(@"Missing pixels"));
        NSString *caption = tab.web.title ?: @"Viewport";
        if (!Streaming()) return done(Snapshot(image,output,caption));
        CGImageRetain(image);
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{ @autoreleasepool {
            Object result = Snapshot(image,output,caption);
            CGImageRelease(image);
            dispatch_async(dispatch_get_main_queue(),^{ done(result); });
        }});
    }];
}

void Perceive(DMRTab *tab, NSString *name, Object args, NSString *script, Reply done) {
    if ([name isEqual:@"preview_capture"]) return Capture(tab,args[@"output"],nil,NSZeroRect,done);
    if ([name isEqual:@"preview_wait_for"]) {
        double expiry = NSProcessInfo.processInfo.systemUptime + [args[@"timeoutMs"] ?: @15000 doubleValue]/1000;
        return WaitFor(tab,args,script,expiry,NO,done);
    }
    if (![name isEqual:@"preview_trace"] && ![name isEqual:@"preview_snapshot"]) return done(Failure(@"Unsupported operation"));
    PageScript(tab,script,args,YES,^(Object js) {
        if (js[@"error"]) return done(js);
        if ([name isEqual:@"preview_trace"]) {
            NSArray *events = [tab.network arrayByAddingObjectsFromArray:js[@"value"]];
            Object trace = @{@"consoleEntries":tab.console.copy, @"networkEntries":events};
            if ([args[@"clear"] boolValue]) { [tab.console removeAllObjects]; [tab.network removeAllObjects]; }
            return done(trace);
        }
        NSMutableDictionary *snapshot = [tab.status mutableCopy];
        [snapshot addEntriesFromDictionary:js[@"value"]];
        snapshot[@"consoleEntries"] = tab.console.copy;
        snapshot[@"networkEntries"] = tab.network.copy;
        NSString *output = args[@"output"];
        if (!output && [args[@"save"] boolValue]) output = [NSTemporaryDirectory() stringByAppendingPathComponent:
            [NSUUID.UUID.UUIDString stringByAppendingPathExtension:@"png"]];
        BOOL marks = [args[@"marks"] boolValue];
        if (!output && ![args[@"includeImage"] boolValue] && !marks) return done(snapshot);
        Capture(tab,output,marks ? snapshot[@"interactiveElements"] : nil,NSZeroRect,^(Object image) {
            [snapshot addEntriesFromDictionary:image];
            done(snapshot);
        });
    });
}
