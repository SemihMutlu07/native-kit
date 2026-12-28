#import "tab.h"
#import <objc/runtime.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>

// One process per profile. The kernel drops the lock with the process, however that ends.
@interface DMRClaim : NSObject {
    @public int fd;
    NSString *path;
}
@end
@implementation DMRClaim
- (void)dealloc {
    // Only a holder removes the file. A process that ends with the profile open leaves it, empty, for the next one.
    unlink(path.fileSystemRepresentation);
    close(fd);
}
@end

static DMRClaim *Claim(NSUUID *uuid, Object *problem) {
    // WebKit keeps the stores of each program apart by this name, so the locks are too.
    NSString *program = NSBundle.mainBundle.bundleIdentifier ?: NSProcessInfo.processInfo.processName;
    NSString *folder = [NSSearchPathForDirectoriesInDomains(NSApplicationSupportDirectory,NSUserDomainMask,YES).firstObject
        stringByAppendingPathComponent:@"Dormer/locks"];
    [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:YES
        attributes:@{NSFilePosixPermissions:@0700} error:nil];
    NSString *path = [folder stringByAppendingPathComponent:[NSString stringWithFormat:@"%@.%@",program,uuid.UUIDString]];
    for (;;) {
        int fd = open(path.fileSystemRepresentation,O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW,0600);
        struct stat st;
        BOOL locked = fd >= 0 && !flock(fd,LOCK_EX | LOCK_NB);
        if (!locked) {
            *problem = fd >= 0 && errno == EWOULDBLOCK ? Problem(@"profile_in_use",@"Another tab or process has this profile")
                : Failure(@"Cannot lock the profile");
            if (fd >= 0) close(fd);
            return nil;
        }
        // The last holder may have removed the file between the two calls. Lock the one that has its name now.
        if (fstat(fd,&st) || !st.st_nlink) { close(fd); continue; }
        DMRClaim *claim = [DMRClaim new];
        claim->fd = fd;
        claim->path = path;
        return claim;
    }
}

// The claims this process holds for its tabs. Each belongs to its store and goes with it.
static NSMapTable<NSUUID *,DMRClaim *> *claims;

// A store outlives its closed tab by three seconds and a moment. Ask again for five before calling a profile taken.
static void Wait(NSUUID *uuid, BOOL share, double until, void (^then)(DMRClaim *, Object)) {
    Object problem = nil;
    DMRClaim *claim = (share ? [claims objectForKey:uuid] : nil) ?: Claim(uuid,&problem);
    if (claim || NSProcessInfo.processInfo.systemUptime >= until) return then(claim,problem);
    id job = Current();
    __block BOOL over = NO;
    void (^once)(dispatch_block_t) = ^(dispatch_block_t work) {
        if (over) return;
        over = YES;
        Resume(job,work);
    };
    OnCancel(job, ^(Object cancelled) { once(^{ then(nil,cancelled); }); });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,20*NSEC_PER_MSEC),dispatch_get_main_queue(), ^{
        once(^{ Wait(uuid,share,until,then); });
    });
}

// WebKit writes a cookie to disk two seconds after it changes, and a store opened before that reads the old file.
// A closed tab's store stays for three seconds, and its claim with it, so that nobody reads the profile too early.
static NSMutableDictionary<NSUUID *,NSArray *> *resting;

void RestProfile(WKWebsiteDataStore *store) {
    if (@available(macOS 14, *)) {
        NSUUID *uuid = store.identifier;
        if (!uuid) return;
        if (!resting) resting = [NSMutableDictionary dictionary];
        NSObject *turn = [NSObject new];
        resting[uuid] = @[store,turn];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,3*NSEC_PER_SEC),dispatch_get_main_queue(), ^{
            if (resting[uuid].lastObject == turn) resting[uuid] = nil;
        });
    }
}

WKWebsiteDataStore *ProfileStore(NSUUID *uuid) {
    DMRClaim *claim = [claims objectForKey:uuid];
    if (!claim) return nil;
    WKWebsiteDataStore *store = [WKWebsiteDataStore dataStoreForIdentifier:uuid];
    objc_setAssociatedObject(store,&claims,claim,OBJC_ASSOCIATION_RETAIN);
    return store;
}

void ClaimProfile(NSUUID *uuid, Reply done, dispatch_block_t work) {
    if (!claims) claims = [NSMapTable strongToWeakObjectsMapTable];
    Wait(uuid,YES,NSProcessInfo.processInfo.systemUptime + 5, ^(DMRClaim *claim, Object problem) {
        if (!claim) return done(problem);
        [claims setObject:claim forKey:uuid];
        work();
    });
}

API_AVAILABLE(macos(14))
static void Remove(NSUUID *uuid, DMRClaim *claim, double until, Reply done) {
    [WKWebsiteDataStore removeDataStoreForIdentifier:uuid completionHandler:^(NSError *error) {
        if (!error) return done(@{@"removed":uuid.UUIDString.lowercaseString});
        // Nobody else has it. WebKit's network process can be a little behind.
        if (NSProcessInfo.processInfo.systemUptime >= until) return done(Failure(error.localizedDescription));
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,20*NSEC_PER_MSEC),dispatch_get_main_queue(), ^{ Remove(uuid,claim,until,done); });
    }];
}

void Profiles(Object args, Reply done) {
    if (@available(macOS 14, *)) {
        // WebKit crashes on either call when nothing has started it yet.
        (void)WKWebsiteDataStore.nonPersistentDataStore;
        if (!args[@"remove"]) return [WKWebsiteDataStore fetchAllDataStoreIdentifiers:^(NSArray<NSUUID *> *found) {
            done(@{@"profiles":[[found valueForKey:@"UUIDString"] valueForKey:@"lowercaseString"] ?: @[]});
        }];
        NSUUID *uuid = [[NSUUID alloc] initWithUUIDString:args[@"remove"]];
        if (!uuid) return done(Problem(@"invalid_arguments",@"Expected UUID profile"));
        double now = NSProcessInfo.processInfo.systemUptime;
        // What is about to be deleted need not reach the disk first.
        resting[uuid] = nil;
        return Wait(uuid,NO,now + 5, ^(DMRClaim *claim, Object problem) {
            if (!claim) return done(problem);
            // From here the data goes, so a cancel comes too late.
            OnCancel(Current(), ^(Object cancelled) { (void)cancelled; });
            Remove(uuid,claim,NSProcessInfo.processInfo.systemUptime + 5,done);
        });
    }
    done(Failure(@"Persistent profiles require macOS 14"));
}
