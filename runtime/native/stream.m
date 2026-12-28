#import "host.h"
#include <poll.h>
#include <stdatomic.h>
#include <unistd.h>

@interface DMRJob : NSObject
@property(strong) NSData *token;
@property(strong) id ident;
@property(copy) NSString *name;
@property(copy) dispatch_block_t start;
@property(copy) Reply interrupt;
@property BOOL cancelled;
@end
@implementation DMRJob
@end

// One lane per tab. Only the main run loop touches command queues or WebKit.
// Keep the legacy untagged protocol in order, including validation failures.
static NSMutableArray<NSData *> *incoming;
static NSMutableArray<NSArray *> *ready;
static NSMutableDictionary<NSString *,NSMutableArray<DMRJob *> *> *lanes;
static DMRJob *current;
static dispatch_semaphore_t space;
static NSData *ticket, *requestID;
static BOOL eof, legacy;
static int stopping;
static NSUInteger outstanding;

BOOL Streaming(void) { return incoming != nil; }

id Current(void) { return current; }
BOOL Cancelled(void) { return current.cancelled; }

void Resume(id job, dispatch_block_t work) {
    DMRJob *outer = current;
    current = job;
    work();
    current = outer;
}

void OnCancel(id command, Reply finish) {
    DMRJob *job = command;
    job.interrupt = finish;
    if (job.cancelled) finish(Problem(@"cancelled",@"Cancelled"));
}

id NewJob(void) { return [DMRJob new]; }

void CallOff(id command) {
    DMRJob *job = command;
    job.cancelled = YES;
    Reply interrupt = job.interrupt;
    if (interrupt) interrupt(Problem(@"cancelled",@"Cancelled"));
}

void HandOver(Object (^operation)(void), Reply done, void (^submit)(dispatch_block_t work)) {
    if (!Streaming()) return done(operation());
    DMRJob *job = current;
    // Whoever gets here first has the work: the other thread to do it, or a cancel to drop it.
    __block atomic_bool taken = false;
    OnCancel(job, ^(Object cancelled) {
        if (!atomic_exchange(&taken,true)) Resume(job, ^{ done(cancelled); });
    });
    submit(^{
        if (atomic_exchange(&taken,true)) return;
        Object result;
        @try { result = operation(); }
        @catch (NSException *e) { result = Failure(e.reason); }
        dispatch_async(dispatch_get_main_queue(), ^{ Resume(job, ^{ done(result); }); });
    });
}

static Object Parsed(NSData *line) {
    id value = [NSJSONSerialization JSONObjectWithData:line options:0 error:nil];
    return [value isKindOfClass:NSDictionary.class] ? value : nil;
}

// 7 and "7" are two ids. A boolean is a number to Foundation and none here.
static id Ident(id value) {
    if ([value isKindOfClass:NSString.class]) return value;
    return [value isKindOfClass:NSNumber.class] && CFGetTypeID((__bridge CFTypeRef)value) != CFBooleanGetTypeID() ? value : nil;
}

// The id a cancel line names, in a session or over MCP. Nil for any other line.
static id CancelledID(NSData *line) {
    if (!memmem(line.bytes,line.length,"cancel",6)) return nil;
    Object told = Parsed(line);
    if ([told[@"v"] isEqual:@2] && !told[@"name"]) return Ident(told[@"cancel"]);
    Object params = told[@"params"];
    if (![told[@"jsonrpc"] isEqual:@"2.0"] || ![told[@"method"] isEqual:@"notifications/cancelled"] ||
        told[@"id"] || ![params isKindOfClass:NSDictionary.class]) return nil;
    return Ident(params[@"requestId"]);
}

// What a line takes of the room to read ahead: up to 1024 lines and 32 MiB.
static size_t Cost(NSData *line) { return 1 + line.length/32768; }
static void MakeRoom(NSData *line) { for (size_t n = Cost(line); n; n--) dispatch_semaphore_signal(space); }

static void AnswerUnstarted(NSData *token, NSString *name) {
    Object problem = Problem(@"cancelled",@"Cancelled");
    if ([name isEqual:@"preview_act"]) problem = Outcome(problem,@"cancelled");
    if ([name isEqual:@"preview_run"]) problem = StoppedRun(1,@[],problem);
    [ready addObject:@[token,Encoded(problem)]];
}

static void Cancel(id ident) {
    for (NSMutableArray<DMRJob *> *lane in lanes.allValues) {
        NSUInteger at = [lane indexOfObjectPassingTest:^(DMRJob *job, NSUInteger i, BOOL *stop) {
            (void)i; (void)stop;
            return [job.ident isEqual:ident];
        }];
        if (at == NSNotFound) continue;
        DMRJob *job = lane[at];
        if (at) {
            [lane removeObjectAtIndex:at];
            return AnswerUnstarted(job.token,job.name);
        }
        return CallOff(job);
    }
    // Read, but held back by an untagged request or by 32 others.
    for (NSUInteger i = 0; i < incoming.count; i++) {
        NSData *line = incoming[i];
        Object asked = Parsed(line), params = asked[@"params"];
        if (![Ident(asked[@"id"]) isEqual:ident]) continue;
        NSString *name = asked[@"name"] ?: [params isKindOfClass:NSDictionary.class] ? params[@"name"] : nil;
        NSData *token = [NSJSONSerialization dataWithJSONObject:ident
            options:NSJSONWritingFragmentsAllowed | NSJSONWritingWithoutEscapingSlashes error:nil];
        if (!name || !token) return;
        [incoming removeObjectAtIndex:i];
        MakeRoom(line);
        outstanding++;
        return AnswerUnstarted(token,name);
    }
}

static void SubmitLine(NSData *line) {
    for (size_t n = Cost(line); n; n--) dispatch_semaphore_wait(space, DISPATCH_TIME_FOREVER);
    // A cancel is acted on here, ahead of the lines before it.
    id ident = CancelledID(line);
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!ident) return [incoming addObject:line];
        Cancel(ident);
        MakeRoom(line);
    });
}

static void Reader(void) {
    unsigned char bytes[16384];
    NSMutableData *line = [NSMutableData data];
    BOOL overflow = NO;
    for (;;) {
        ssize_t count = read(STDIN_FILENO,bytes,sizeof bytes);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) break;
        @autoreleasepool {
            for (ssize_t offset = 0; offset < count;) {
                unsigned char *start = bytes + offset;
                unsigned char *end = memchr(start,'\n',count-offset);
                size_t size = end ? (size_t)(end-start) : (size_t)(count-offset);
                if (line.length + size > 1048576) overflow = YES;
                if (!overflow) [line appendBytes:start length:size];
                offset += size;
                if (end) {
                    SubmitLine(overflow || !line.length ? [NSData dataWithBytes:"!" length:1] : line);
                    overflow = NO;
                    line = [NSMutableData data];
                    offset++;
                }
            }
        }
    }
    if (overflow || line.length) SubmitLine(overflow ? [NSData dataWithBytes:"!" length:1] : line);
    dispatch_async(dispatch_get_main_queue(), ^{ eof = YES; });
}

static void Die(int number) {
    signal(number,SIG_DFL);
    kill(getpid(),number);
}

// Clean up between two turns of the main loop. A main thread stuck on a client that does not read
// gets three seconds.
static void Catch(int number) {
    static NSMutableArray *sources;
    if (!sources) sources = [NSMutableArray array];
    signal(number,SIG_IGN);
    dispatch_queue_t queue = dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0);
    dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL,(uintptr_t)number,0,queue);
    dispatch_source_set_event_handler(source, ^{
        dispatch_async(dispatch_get_main_queue(), ^{ stopping = number; });
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,3*NSEC_PER_SEC),queue, ^{ Die(number); });
    });
    dispatch_resume(source);
    [sources addObject:source];
}

static void Start(void) {
    Catch(SIGTERM);
    Catch(SIGINT);
    if (!getenv("DORMER_SYSTEM_DRAWING")) {
        [NSUserDefaults.standardUserDefaults registerDefaults:@{@"WebKitDebugAcceleratedDrawingEnabled":@NO}];
    }
    incoming = [NSMutableArray array];
    ready = [NSMutableArray array];
    lanes = [NSMutableDictionary dictionary];
    space = dispatch_semaphore_create(1024);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{ @autoreleasepool { Reader(); } });
}

uint64_t dormer_host_begin(const void *bytes, size_t size) {
    if (Streaming()) requestID = size ? [NSData dataWithBytes:bytes length:size] : [NSData dataWithBytes:"-" length:1];
    return 1;
}

static void RunLane(NSString *key) {
    DMRJob *job = lanes[key].firstObject;
    if (!job) { [lanes removeObjectForKey:key]; return; }
    Resume(job,job.start);
}

void DMREnqueue(NSString *domain, NSString *name, Object args, NSString *script) {
    NSString *key;
    if ([name isEqual:@"preview_check"] || [name isEqual:@"preview_compare"]) {
        key = @"web:check";
    } else if ([name isEqual:@"preview_profiles"]) {
        key = @"web:profiles";
    } else if (args[@"sceneTabId"]) {
        key = [@"tab:" stringByAppendingString:args[@"sceneTabId"]];
    } else if ([domain isEqual:@"web"] || ([domain isEqual:@"scene"] && ![name isEqual:@"scene_diff"])) {
        key = [@"tab:" stringByAppendingString:args[@"tabId"] ?: @"default"];
    } else if ([domain isEqual:@"scene"]) {
        key = @"scene:diff";
    } else {
        key = domain;
    }
    DMRJob *job = [DMRJob new];
    job.token = requestID;
    job.name = name;
    job.ident = [NSJSONSerialization JSONObjectWithData:requestID options:NSJSONReadingFragmentsAllowed error:nil];
    legacy = [requestID isEqualToData:[NSData dataWithBytes:"-" length:1]];
    outstanding++;
    if (!lanes[key]) lanes[key] = [NSMutableArray array];
    __weak DMRJob *running = job;
    job.start = ^{
        Invoke(domain,name,args,script,^(Object result) {
            [ready addObject:@[running.token,Encoded(result)]];
            running.interrupt = nil;
            [lanes[key] removeObjectAtIndex:0];
            RunLane(key);
        });
    };
    [lanes[key] addObject:job];
    if (lanes[key].count == 1) RunLane(key);
}

uint64_t dormer_host_ticket(void) { return ticket ? Store(ticket) : 0; }

uint64_t dormer_host_line(void) {
    @autoreleasepool {
        if (!incoming) Start();
        ticket = nil;
        while (true) {
            // A client that died with a request open has nobody to read the answer. Writing it would end this process.
            struct pollfd out = {.fd = STDOUT_FILENO, .events = POLLHUP};
            if (ready.count && poll(&out,1,0) > 0 && (out.revents & (POLLHUP | POLLERR))) stopping = SIGPIPE;
            if (stopping) { DisposeTabs(); Die(stopping); }
            if (ready.count) {
                NSArray *reply = ready.firstObject;
                [ready removeObjectAtIndex:0];
                ticket = reply[0];
                if ([ticket isEqualToData:[NSData dataWithBytes:"-" length:1]]) legacy = NO;
                outstanding--;
                return Store(reply[1]);
            }
            if (incoming.count && !legacy && outstanding < 32) {
                NSData *line = incoming.firstObject;
                [incoming removeObjectAtIndex:0];
                MakeRoom(line);
                return Store(line);
            }
            if (eof && !incoming.count && !outstanding) { DisposeTabs(); SceneShutdown(); return 0; }
            if (outstanding) { Pump(); continue; }
            @autoreleasepool {
                // Drain already queued events before sleeping. The AppKit peek can
                // itself run Reader's main-queue blocks, so recheck input and EOF.
                if ([NSApp nextEventMatchingMask:NSEventMaskAny untilDate:NSDate.distantPast
                                          inMode:NSDefaultRunLoopMode dequeue:NO]) {
                    Pump();
                } else if (!incoming.count && !eof) {
                    // Input, EOF and WebKit sources wake the idle loop early.
                    CFRunLoopRunInMode(kCFRunLoopDefaultMode, 1.0, true);
                }
            }
        }
    }
}
