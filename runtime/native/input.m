#import "tab.h"

static Object Key(DMRTab *tab, Object args) {
    NSDictionary *keys = @{@"Enter":@[@36,@"\r"], @"Tab":@[@48,@"\t"], @"Escape":@[@53,@"\033"],
        @"ArrowLeft":@[@123,@"\uf702"], @"ArrowRight":@[@124,@"\uf703"],
        @"ArrowUp":@[@126,@"\uf700"], @"ArrowDown":@[@125,@"\uf701"], @"Space":@[@49,@" "]};
    NSArray *key = keys[args[@"key"]];
    if (!key) return Failure(@"Unknown key");
    NSDictionary *masks = @{@"Shift":@(NSEventModifierFlagShift), @"Control":@(NSEventModifierFlagControl),
        @"Option":@(NSEventModifierFlagOption), @"Command":@(NSEventModifierFlagCommand)};
    NSEventModifierFlags flags = 0;
    for (NSString *name in [args[@"modifiers"] componentsSeparatedByString:@"+"]) {
        if (!masks[name]) return Failure(@"Unknown modifier");
        flags |= [masks[name] unsignedLongLongValue];
    }
    [tab.window makeFirstResponder:tab.web];
    for (NSUInteger i=0; i<2; i++) {
        NSEvent *event = [NSEvent keyEventWithType:i ? NSEventTypeKeyUp : NSEventTypeKeyDown location:NSZeroPoint
            modifierFlags:flags timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:tab.window.windowNumber
            context:nil characters:key[1] charactersIgnoringModifiers:key[1] isARepeat:NO keyCode:[key[0] unsignedShortValue]];
        if (i) [tab.web keyUp:event];
        else [tab.web keyDown:event];
    }
    return @{@"value":@YES,@"dispatch":@"responder"};
}

static Object Pointer(DMRTab *tab, Object args, Object point) {
    NSString *action = args[@"action"];
    NSPoint p = NSMakePoint([point[@"x"] doubleValue],[point[@"y"] doubleValue]);
    if (!tab.web.isFlipped) p.y = NSHeight(tab.web.bounds)-p.y;
    if (!NSPointInRect(p,tab.web.bounds)) return Failure(@"Target outside viewport");
    NSPoint location = [tab.web convertPoint:p toView:nil];
    if ([action isEqual:@"scroll"]) {
        CGEventRef wheel = CGEventCreateScrollWheelEvent(NULL,kCGScrollEventUnitPixel,2,
            -[args[@"deltaY"] intValue],-[args[@"deltaX"] intValue]);
        if (!wheel) return Failure(@"Cannot create wheel event");
        NSPoint screen = [tab.window convertPointToScreen:location];
        CGEventSetLocation(wheel,CGPointMake(screen.x,NSMaxY(NSScreen.screens.firstObject.frame)-screen.y));
        CGEventSetIntegerValueField(wheel,kCGMouseEventWindowUnderMousePointer,tab.window.windowNumber);
        CGEventSetIntegerValueField(wheel,kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent,tab.window.windowNumber);
        CGEventSetIntegerValueField(wheel,kCGScrollWheelEventIsContinuous,1);
        CGEventSetIntegerValueField(wheel,kCGScrollWheelEventPointDeltaAxis1,-[args[@"deltaY"] intValue]);
        CGEventSetIntegerValueField(wheel,kCGScrollWheelEventPointDeltaAxis2,-[args[@"deltaX"] intValue]);
        CGEventSetTimestamp(wheel,(CGEventTimestamp)(NSProcessInfo.processInfo.systemUptime * NSEC_PER_SEC));
        [tab.web scrollWheel:[NSEvent eventWithCGEvent:wheel]];
        CFRelease(wheel);
    } else {
        BOOL hover = [action isEqual:@"hover"];
        NSInteger count = [action isEqual:@"double_click"] ? 2 : 1;
        for (NSInteger i=1; i<=count; i++) {
            for (int up=0; up<2; up++) {
                NSEventType type = hover ? NSEventTypeMouseMoved : up ? NSEventTypeLeftMouseUp : NSEventTypeLeftMouseDown;
                NSEvent *event = [NSEvent mouseEventWithType:type location:location modifierFlags:0
                    timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:tab.window.windowNumber
                    context:nil eventNumber:0 clickCount:i pressure:up ? 0 : 1];
                if (hover) { [tab.web mouseMoved:event]; break; }
                if (up) [tab.web mouseUp:event];
                else [tab.web mouseDown:event];
            }
        }
    }
    return @{@"value":@YES,@"dispatch":@"responder"};
}

void Input(DMRTab *tab, Object args, NSString *script, Reply done) {
    double timeoutMs = [args[@"timeoutMs"] ?: @15000 doubleValue];
    double expiry = NSProcessInfo.processInfo.systemUptime + timeoutMs/1000;
    NSMutableDictionary *options = args.mutableCopy;
    if (args[@"sceneId"]) {
        Object observed = WKObservedTarget(tab,args);
        if (observed[@"error"]) return done(observed);
        options[@"observed"] = observed;
    }
    options[@"deadlineMs"] = @(NSDate.date.timeIntervalSince1970 * 1000 + timeoutMs);
    NSString *action = args[@"action"];
    BOOL upload = [action isEqual:@"upload_file"];
    BOOL key = [action isEqual:@"press_key"];
    BOOL native = key || upload || [args[@"native"] boolValue] || (tab.offscreen && !args[@"native"]);
    if ([@[@"right_click",@"select_option",@"type"] containsObject:action]) native = NO;
    if ([action isEqual:@"hover"] && !args[@"native"]) native = NO;
    // A default tab now sits in a hidden window that is ordered out. Native input still
    // needs the visible offscreen window it used to create on first use.
    if (native && (!tab.window || tab.mediaHost || (!tab.offscreen && !tab.handoff && !tab.window.visible))) {
        if ((!tab.window || tab.mediaHost) && tab.web.superview && tab.web.window != tab.window) return done(Failure(@"Use host input for an embedded view"));
        Present(tab,YES);
    }
    options[@"native"] = @(native);
    PageScript(tab,script,options,YES,^(Object result) {
        Object value = result[@"value"];
        // The script returns an expected refusal, with its code, as the value.
        if ([value isKindOfClass:NSDictionary.class] && value[@"error"]) return done(value);
        if (!native || result[@"error"]) return done(result);
        if (NSProcessInfo.processInfo.systemUptime >= expiry) return done(Problem(@"timeout",@"Input timed out"));
        if (key) return done(Key(tab,args));
        if (upload) {
            Object issue = [tab prepareUpload:args[@"path"]];
            if (issue) return done(issue);
            double remaining = expiry - NSProcessInfo.processInfo.systemUptime;
            if (remaining <= 0) {
                tab.upload = nil;
                return done(Problem(@"timeout",@"Upload timed out"));
            }
            tab.uploadReply = Deadline(MIN(remaining,2), ^(Object status) {
                tab.uploadReply = nil;
                tab.upload = nil;
                done(status);
            });
            Object status = Pointer(tab,args,value);
            if (status[@"error"]) tab.uploadReply(status);
            return;
        }
        Object status = Pointer(tab,args,value);
        if (status[@"error"] || ![value[@"waitForMouseUp"] boolValue]) return done(status);
        // WebKit can queue mouseUp behind a round trip to the renderer. A
        // navigation can also replace the isolated world during the click.
        PageScript(tab,@"return await globalThis.dormerMouseUp",@{},YES,^(Object acknowledgement) {
            (void)acknowledgement;
            done(status);
        });
    });
}
