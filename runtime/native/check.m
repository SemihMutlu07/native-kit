#import "tab.h"
#import <CommonCrypto/CommonDigest.h>

// Only the isolated driver can request a screenshot. Page scripts cannot
// supply a filename or ask the host to write outside the new report folder.
@interface DMRCheckEvidence : NSObject <WKScriptMessageHandlerWithReply>
@property(copy) NSString *folder;
@property(weak) DMRTab *tab;
@property NSUInteger count, examples;
@property(strong) NSMutableSet *written;
@property BOOL over;
- (NSError *)save:(NSData *)data as:(NSString *)name;
- (void)discard;
@end

@implementation DMRCheckEvidence
- (NSError *)save:(NSData *)data as:(NSString *)name {
    NSError *error = nil;
    if (![data writeToFile:[self.folder stringByAppendingPathComponent:name] options:NSDataWritingWithoutOverwriting error:&error])
        return error ?: [NSError errorWithDomain:NSCocoaErrorDomain code:NSFileWriteUnknownError userInfo:nil];
    [self.written addObject:name];
    return nil;
}
// Without a report the rest is of no use and only holds the name. Keep a folder that anyone else wrote in.
- (void)discard {
    self.over = YES;
    NSFileManager *fs = NSFileManager.defaultManager;
    NSArray *held = [fs contentsOfDirectoryAtPath:self.folder error:nil];
    if (![[NSSet setWithArray:held ?: @[]] isSubsetOfSet:self.written]) return;
    for (NSString *name in held) unlink([self.folder stringByAppendingPathComponent:name].fileSystemRepresentation);
    rmdir(self.folder.fileSystemRepresentation);
}
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message
                replyHandler:(void (^)(id, NSString *))reply {
    if (self.over) return reply(nil, @"The check is over");
    if (message.frameInfo.isMainFrame && self.tab && [message.body isKindOfClass:NSString.class]) {
        NSData *html = [message.body dataUsingEncoding:NSUTF8StringEncoding];
        if (html.length > 131072 || self.examples >= 8) return reply(nil, @"Example limit reached");
        NSString *file = [NSString stringWithFormat:@"repro-%lu.html", (unsigned long)++self.examples];
        NSError *error = [self save:html as:file];
        return reply(error ? nil : file,error.localizedDescription);
    }
    NSArray *size = message.body;
    if (!message.frameInfo.isMainFrame || !self.tab || self.count >= 8 ||
        ![size isKindOfClass:NSArray.class] || size.count != 2 ||
        ![size[0] isKindOfClass:NSNumber.class] || ![size[1] isKindOfClass:NSNumber.class] ||
        [size[0] integerValue] < 320 || [size[0] integerValue] > 1440 ||
        [size[1] integerValue] < 320 || [size[1] integerValue] > 1024)
        return reply(nil, @"Invalid check screenshot");
    NSString *name = [NSString stringWithFormat:@"failure-%lu.png", (unsigned long)++self.count];
    Capture(self.tab, [self.folder stringByAppendingPathComponent:name], nil,
        NSMakeRect(0,0,[size[0] integerValue],[size[1] integerValue]), ^(Object result) {
            if (!result[@"error"]) [self.written addObject:name];
            if (self.over) [self discard]; // It was still being written when the check ended.
            reply(result[@"error"] ? nil : name, result[@"error"]);
        });
}
@end

static BOOL IsPage(NSString *path) {
    NSString *ext = path.pathExtension.lowercaseString;
    return [ext isEqual:@"html"] || [ext isEqual:@"htm"];
}

static NSString *Digest(NSData *data) {
    unsigned char bytes[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, bytes);
    NSMutableString *hex = [NSMutableString string];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) [hex appendFormat:@"%02x", bytes[i]];
    return hex;
}

// What makes a finding the same one in another run or build. The page chose some of these
// strings, so JSON keeps the fields apart. A report on disk can hold any type here.
static NSData *Identity(Object issue) {
    id (^plain)(id) = ^id(id value) {
        if ([value isKindOfClass:NSNumber.class]) return @([value longLongValue]);
        return [value isKindOfClass:NSString.class] ? value : NSNull.null;
    };
    NSMutableArray *parts = [NSMutableArray array];
    for (NSString *key in @[@"page",@"check",@"selector",@"variant",@"height",@"startWidth"]) [parts addObject:plain(issue[key])];
    NSArray *steps = [issue[@"steps"] isKindOfClass:NSArray.class] ? issue[@"steps"] : @[];
    for (Object step in steps) {
        if (![step isKindOfClass:NSDictionary.class]) continue;
        NSMutableArray *action = [NSMutableArray array];
        for (NSString *key in @[@"action",@"selector",@"key",@"text",@"index"]) [action addObject:plain(step[key])];
        [parts addObject:action];
    }
    return [NSJSONSerialization dataWithJSONObject:parts options:0 error:nil];
}

// Name each finding. A replayed one keeps the name its report gave it. Forty-eight bits are few
// enough for a page to look for two findings with one id, so the caller is told when that happens.
static NSArray *Named(NSArray *issues, NSDictionary *recorded, BOOL *shared) {
    NSMutableArray *all = [NSMutableArray array];
    NSMutableDictionary *owners = [NSMutableDictionary dictionary];
    for (Object issue in issues) {
        NSData *identity = Identity(issue);
        NSString *name = issue[@"id"] ?: recorded[identity] ?: [Digest(identity) substringToIndex:12];
        if (owners[name] && ![owners[name] isEqual:identity]) *shared = YES;
        owners[name] = identity;
        NSMutableDictionary *named = [issue mutableCopy];
        named[@"id"] = name;
        [all addObject:named];
    }
    return all;
}

static Object Finished(Object result, NSDictionary *recorded, NSString *warning, BOOL allowed) {
    NSMutableDictionary *report = [result mutableCopy];
    BOOL shared = NO;
    NSArray *issues = report[@"issues"] = Named(report[@"issues"],recorded,&shared);
    if (shared) {
        report[@"incomplete"] = [report[@"incomplete"] arrayByAddingObject:@"Two findings share an id"];
        report[@"status"] = @"incomplete";
    }
    if (warning) {
        report[@"warnings"] = [report[@"warnings"] arrayByAddingObject:warning];
        // The recorded states never ran. Neither a pass nor a failure answers for them.
        if (!allowed) {
            report[@"incomplete"] = [report[@"incomplete"] arrayByAddingObject:@"The replay used other network fixtures than the report"];
            report[@"status"] = @"incomplete";
        }
    }
    if (report[@"minimized"]) {
        NSMutableArray *cases = [NSMutableArray array];
        for (Object example in report[@"minimized"]) {
            NSMutableDictionary *named = [example mutableCopy];
            named[@"id"] = issues[[example[@"of"] unsignedIntegerValue]][@"id"];
            [named removeObjectForKey:@"of"];
            [cases addObject:named];
        }
        report[@"minimized"] = cases;
    }
    return report;
}

static BOOL IsHex(id value, NSUInteger length) {
    return [value isKindOfClass:NSString.class] && [value length] == length &&
        [value rangeOfCharacterFromSet:[NSCharacterSet characterSetWithCharactersInString:@"0123456789abcdef"].invertedSet].location == NSNotFound;
}

static void RunCheck(Object args, NSString *script, Object mode, Reply done) {
    NSFileManager *fs = NSFileManager.defaultManager;
    NSString *path = args[@"path"];
    if (!path.length) {
        for (NSString *candidate in @[@"dist", @"out", @"build", @"."]) {
            if ([fs isReadableFileAtPath:[candidate stringByAppendingPathComponent:@"index.html"]]) {
                path = [candidate isEqual:@"."] ? @"index.html" : candidate;
                break;
            }
        }
        if (!path.length) return done(Problem(@"invalid_arguments", @"No index.html found. Try dormer check ./dist"));
    }
    path = [NSURL fileURLWithPath:path].URLByStandardizingPath.path;
    NSString *type = [fs attributesOfItemAtPath:path error:nil].fileType;
    BOOL directory = [type isEqual:NSFileTypeDirectory];
    NSString *root = directory ? path : path.stringByDeletingLastPathComponent;
    NSMutableArray *pages = [NSMutableArray array];
    if (directory) {
        NSDirectoryEnumerator *files = [fs enumeratorAtPath:root];
        NSUInteger visited = 0;
        for (NSString *file in files) {
            NSString *leaf = file.lastPathComponent;
            if (++visited > 20000) return done(Failure(@"Too many files. Choose a smaller build folder"));
            if ([leaf hasPrefix:@"."] || [leaf isEqual:@"node_modules"]) {
                [files skipDescendants];
                continue;
            }
            if (IsPage(file) && [files.fileAttributes.fileType isEqual:NSFileTypeRegular]) [pages addObject:file];
            if (pages.count > 24) return done(Failure(@"More than 24 pages. Choose a file or smaller folder"));
        }
        [pages sortUsingSelector:@selector(compare:)];
    } else if ([type isEqual:NSFileTypeRegular] && IsPage(path) && [fs isReadableFileAtPath:path]) {
        [pages addObject:path.lastPathComponent];
    }
    if (!pages.count) return done(Problem(@"invalid_arguments", @"Expected a local HTML file or folder containing HTML pages"));
    NSMutableDictionary *options = [@{@"pages":pages, @"deep":args[@"deep"] ?: @NO} mutableCopy];
    [options addEntriesFromDictionary:mode];
    options[@"single"] = @((BOOL)!directory);
    options[@"networkMocked"] = @((BOOL)(args[@"network"] != nil));
    options[@"minimize"] = args[@"minimize"] ?: @NO;
    // Of the parsed fixtures, so a file and a tool call that say the same agree.
    if (args[@"network"]) options[@"networkFingerprint"] =
        Digest([NSJSONSerialization dataWithJSONObject:args[@"network"] options:NSJSONWritingSortedKeys error:nil]);
    NSString *changed;
    NSMutableDictionary *recorded = [NSMutableDictionary dictionary];
    if (args[@"replay"]) {
        NSDictionary *attr = [fs attributesOfItemAtPath:args[@"replay"] error:nil];
        if (![attr.fileType isEqual:NSFileTypeRegular] || attr.fileSize > 1048576)
            return done(Problem(@"invalid_arguments", @"Expected a saved JSON report up to 1 MiB"));
        NSData *data = [NSData dataWithContentsOfFile:args[@"replay"]];
        id saved = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
        if (![saved isKindOfClass:NSDictionary.class] || ![saved[@"version"] isEqual:@1] ||
            ![saved[@"issues"] isKindOfClass:NSArray.class] || ![saved[@"issues"] count] || [saved[@"issues"] count] > 64)
            return done(Problem(@"invalid_arguments", @"Expected a Dormer check report containing failures"));
        if ([saved[@"comparison"] isEqual:@YES]) return done(Problem(@"invalid_arguments",@"Run dormer compare with both builds to repeat a comparison"));
        if ([saved[@"networkMocked"] isEqual:@YES] && !args[@"network"])
            return done(Problem(@"invalid_arguments", @"Replay needs the original network fixtures"));
        for (Object issue in saved[@"issues"])
            if (![issue isKindOfClass:NSDictionary.class] || (issue[@"id"] && !IsHex(issue[@"id"],12)))
                return done(Problem(@"invalid_arguments", @"Expected findings from a Dormer check report"));
        // Older reports name neither their Dormer nor their fixtures.
        id before = saved[@"networkFingerprint"], now = options[@"networkFingerprint"];
        if (before ? ![before isEqual:now] : (saved[@"dormerVersion"] && now)) {
            NSString *(^brief)(id) = ^(id value) {
                return !value ? @"none" : IsHex(value,64) ? [value substringToIndex:12] : @"not a fingerprint";
            };
            changed = [NSString stringWithFormat:@"The network fixtures differ from the recorded ones (recorded %@, now %@)",
                brief(before), brief(now)];
        }
        BOOL shared = NO;
        NSArray *issues = Named(saved[@"issues"],nil,&shared);
        if (shared) return done(Problem(@"invalid_arguments", @"Two findings in the report share an id"));
        for (Object issue in issues) if (!recorded[Identity(issue)]) recorded[Identity(issue)] = issue[@"id"];
        options[@"replay"] = issues;
    }
    id<WKURLSchemeHandler> assets = Assets(root, YES);
    if (!assets) return done(Failure(@"Cannot open build folder"));

    [NSApplication sharedApplication];
    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
    config.preferences.inactiveSchedulingPolicy = WKInactiveSchedulingPolicyNone;
    config.mediaTypesRequiringUserActionForPlayback = WKAudiovisualMediaTypeAll;
    [config setURLSchemeHandler:assets forURLScheme:@"kit"];
    // Observe startup failures before any app script runs. Never export page
    // messages, rejected values or URLs that could contain sensitive data.
    NSString *watch = @"if (self !== top) {"
        "const errors = globalThis.dormerFailures = [];"
        "globalThis.pendingFixtures = 0;"
        "addEventListener('dormer-fetch-start',()=>pendingFixtures++);"
        "for (const phase of ['complete','aborted','offline','unmatched'])"
        "addEventListener('dormer-fetch-'+phase,()=>{pendingFixtures--;if(phase==='unmatched')add('unmatched')});"
        "function add(kind,target,line) { if (errors.length < 64) errors.push({kind,target,line,trigger:globalThis.dormerTrigger}); }"
        "addEventListener('error', e => {"
        "if (e.target !== window) add('resource',e.target);"
        "else if (!e.error && e.message === 'ResizeObserver loop completed with undelivered notifications.') add('resize');"
        "else add('script_error',null,e.lineno);"
        "}, true);"
        "addEventListener('unhandledrejection', () => add('rejection'));"
        "addEventListener('securitypolicyviolation', () => add('policy'));"
        "}";
    [config.userContentController addUserScript:[[WKUserScript alloc] initWithSource:watch
        injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:NO
        inContentWorld:WKContentWorld.defaultClientWorld]];
    if (args[@"network"]) {
        Object fixture = SceneRustCall(@"scene_fixture_script", @{@"network":args[@"network"]});
        if (fixture[@"error"]) return done(fixture);
        NSString *source = [NSString stringWithFormat:@"if(self!==top){%@}",fixture[@"script"]];
        [config.userContentController addUserScript:[[WKUserScript alloc] initWithSource:source
            injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:NO]];
    }
    DMRCheckEvidence *evidence;
    if (args[@"directory"]) {
        NSString *folder = [NSURL fileURLWithPath:args[@"directory"]].URLByStandardizingPath.path;
        NSError *error = nil;
        if (![fs createDirectoryAtPath:folder withIntermediateDirectories:NO attributes:@{NSFilePosixPermissions:@0700} error:&error])
            return done(Failure(error.localizedDescription ?: @"Choose a new report folder"));
        evidence = [DMRCheckEvidence new];
        evidence.folder = folder;
        evidence.written = [NSMutableSet set];
        options[@"save"] = @YES;
        [config.userContentController addScriptMessageHandlerWithReply:evidence
            contentWorld:WKContentWorld.defaultClientWorld name:@"evidence"];
    }
    DMRTab *tab = [DMRTab new];
    evidence.tab = tab;
    tab.local = YES;
    tab.key = NSUUID.UUID.UUIDString;
    tab.web = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, 1440, 1024) configuration:config];
    tab.web.navigationDelegate = tab;
    tab.web.UIDelegate = tab;
    double timeout = args[@"timeoutMs"] ? [args[@"timeoutMs"] doubleValue]/1000 : ([args[@"deep"] boolValue] ? 90 : 45);
    Reply finish = Deadline(timeout, ^(Object result) {
        tab.navigation = nil;
        [tab dispose];
        if (result[@"error"]) [evidence discard];
        done(result);
    });
    __weak DMRTab *target = tab;
    tab.navigation = ^(Object status) {
        if (status[@"error"]) return finish(status);
        PageScript(target, script, options, YES, ^(Object reply) {
            if (!target.navigation) return; // The deadline already released this check.
            if (reply[@"error"]) return finish(reply);
            Object report = reply[@"value"];
            if (![report isKindOfClass:NSDictionary.class]) return finish(Failure(@"No check result"));
            if (report[@"issues"]) report = Finished(report,recorded,changed,[args[@"allowChangedNetwork"] boolValue]);
            if (evidence) {
                NSError *error = nil;
                if ([report[@"minimized"] count]) {
                    NSMutableDictionary *minimal = [@{@"issues":report[@"minimized"]} mutableCopy];
                    for (NSString *key in @[@"version",@"dormerVersion",@"networkMocked",@"networkFingerprint"]) minimal[key] = report[key];
                    error = [evidence save:Encoded(minimal) as:@"repro.json"];
                }
                error = error ?: [evidence save:Encoded(report) as:@"report.json"];
                if (error) return finish(Failure(error.localizedDescription));
            }
            finish(report);
        });
    };
    tab.pending = [tab.web loadHTMLString:@"<!doctype html><body style='margin:0'>" baseURL:[NSURL URLWithString:@"kit://app/"]];
}

void CheckPages(Object args, NSString *script, Reply done) {
    if (!args[@"baseline"]) return RunCheck(args,script,@{},done);
    if (![args[@"baseline"] length] || ![args[@"path"] length])
        return done(Problem(@"invalid_arguments", @"Choose both builds to compare"));
    NSMutableDictionary *old = [args mutableCopy];
    old[@"path"] = args[@"baseline"];
    [old removeObjectForKey:@"directory"];
    RunCheck(old,script,@{@"collect":@YES},^(Object reference){
        if (reference[@"error"]) return done(reference);
        RunCheck(args,script,@{@"reference":reference},done);
    });
}
