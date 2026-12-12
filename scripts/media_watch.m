// The plugin is MIT licensed. The per-client read path follows
// mediaremote-adapter (Copyright (c) 2025 Jonas van den Berg, BSD 3-Clause).
// Link this file into MediaRemoteAdapter.framework; load it with system Perl.

#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>
#import <dispatch/dispatch.h>
#include <errno.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
extern void qqmusic_hover_start(void);
extern void qqmusic_hover_stop(void);

#import "adapter/globals.h"

static NSString *const QQBundleIdentifier = @"com.tencent.QQMusicMac";
static const uint64_t QQQueryTimeout = 1500 * NSEC_PER_MSEC;
static const uint64_t QQEventDelay = 10 * NSEC_PER_MSEC;

@interface QQMusicMediaWatch : NSObject {
    dispatch_queue_t _queue;
    dispatch_source_t _eventTimer;
    dispatch_source_t _pollTimer;
    dispatch_source_t _timeoutTimer;
    NSMutableArray *_observers;
    NSMutableArray *_workspaceObservers;
    NSDictionary *_previous;
    NSString *_pendingReason;
    NSUInteger _generation;
    BOOL _inFlight;
    BOOL _dirty;
    BOOL _debug;
    int _qqPID;
    uint64_t _pollInterval;
    CFAbsoluteTime _lastError;
    CFAbsoluteTime _queryStarted;
    BOOL _transportActive;
}
- (void)start;
- (void)stop;
- (void)request:(NSString *)reason;
- (void)query;
- (void)finish:(NSDictionary *)data generation:(NSUInteger)generation;
- (void)setTransportActive:(BOOL)active;
@end

// Only copy the fields used by the lyric clock. In particular, the player
// request sets includeArtwork=false and never asks for supported commands.
static NSDictionary *QQPayload(NSDictionary *information,
                               unsigned int playbackState) {
    if (![information isKindOfClass:[NSDictionary class]]) {
        return @{};
    }
    id title = information[kMRMediaRemoteNowPlayingInfoTitle];
    if (![title isKindOfClass:[NSString class]] || [title length] == 0) {
        return @{};
    }
    NSMutableDictionary *data = [NSMutableDictionary dictionary];
    data[@"bundleIdentifier"] = QQBundleIdentifier;
    NSArray *strings = @[
        @[ @"title", kMRMediaRemoteNowPlayingInfoTitle ],
        @[ @"artist", kMRMediaRemoteNowPlayingInfoArtist ],
        @[ @"album", kMRMediaRemoteNowPlayingInfoAlbum ],
        @[ @"contentItemIdentifier",
           kMRMediaRemoteNowPlayingInfoContentItemIdentifier ],
    ];
    for (NSArray *pair in strings) {
        id value = information[pair[1]];
        if ([value isKindOfClass:[NSString class]]) {
            data[pair[0]] = value;
        } else if ([pair[0] isEqualToString:@"contentItemIdentifier"] &&
                   [value isKindOfClass:[NSNumber class]]) {
            data[pair[0]] = [value stringValue];
        }
    }
    for (NSArray *pair in @[
             @[ @"elapsedTimeMicros", kMRMediaRemoteNowPlayingInfoElapsedTime ],
             @[ @"durationMicros", kMRMediaRemoteNowPlayingInfoDuration ],
         ]) {
        id value = information[pair[1]];
        if ([value isKindOfClass:[NSNumber class]] &&
            isfinite([value doubleValue])) {
            data[pair[0]] = @(floor([value doubleValue] * 1000000.0));
        }
    }
    id timestamp = information[kMRMediaRemoteNowPlayingInfoTimestamp];
    if ([timestamp isKindOfClass:[NSDate class]] &&
        isfinite([timestamp timeIntervalSince1970])) {
        data[@"timestampEpochMicros"] =
            @(floor([timestamp timeIntervalSince1970] * 1000000.0));
    }
    id rate = information[kMRMediaRemoteNowPlayingInfoPlaybackRate];
    if ([rate isKindOfClass:[NSNumber class]] &&
        isfinite([rate doubleValue])) {
        data[@"playbackRate"] = rate;
    }
    // MRPlaybackStatePlaying == 1. QQ's metadata rate alone can remain 1
    // while paused; use the playback state of this particular QQ player.
    data[@"playing"] = playbackState == 1 ? @YES : @NO;
    return data;
}

@implementation QQMusicMediaWatch

- (instancetype)init {
    self = [super init];
    if (self) {
        _queue = dispatch_queue_create("tmux-qqmusic.media-clock",
                                      DISPATCH_QUEUE_SERIAL);
        _observers = [NSMutableArray array];
        _workspaceObservers = [NSMutableArray array];
        _debug = getenv("QQMUSIC_WATCH_DEBUG") != NULL;
    }
    return self;
}

- (void)reportError:(NSString *)message {
    CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
    if (now - _lastError >= 30.0 || _debug) {
        fprintf(stderr, "tmux-qqmusic media: %s\n", message.UTF8String);
        fflush(stderr);
        _lastError = now;
    }
}

- (void)setPollingInterval:(uint64_t)interval {
    if (_pollInterval != interval) {
        _pollInterval = interval;
        dispatch_source_set_timer(
            _pollTimer, dispatch_time(DISPATCH_TIME_NOW, interval), interval,
            100 * NSEC_PER_MSEC);
    }
}

- (void)emit:(NSDictionary *)data {
    if (_previous && [_previous isEqualToDictionary:data]) {
        return;
    }
    NSError *error = nil;
    NSData *json = [NSJSONSerialization dataWithJSONObject:data
                                                 options:0
                                                   error:&error];
    if (!json) {
        [self reportError:error.localizedDescription];
        return;
    }
    flockfile(stdout);
    if (fwrite(json.bytes, 1, json.length, stdout) != json.length ||
        fputc('\n', stdout) == EOF || fflush(stdout) == EOF) {
        // The owner has closed its pipe. Stop instead of spinning on EPIPE.
        exit(0);
    }
    funlockfile(stdout);
    _previous = [data copy];
    if (_debug) {
        fprintf(stderr, "tmux-qqmusic media: emit %s after %.2f ms\n",
                _pendingReason.UTF8String,
                (CFAbsoluteTimeGetCurrent() - _queryStarted) * 1000.0);
        fflush(stderr);
    }
}

- (void)request:(NSString *)reason {
    if (_transportActive) return;
    _pendingReason = reason;
    if (_inFlight) {
        _dirty = YES;
        return;
    }
    // A reusable timer coalesces a burst without queueing one delayed block
    // per event. The initial query bypasses this delay.
    dispatch_source_set_timer(
        _eventTimer, dispatch_time(DISPATCH_TIME_NOW, QQEventDelay),
        DISPATCH_TIME_FOREVER, NSEC_PER_MSEC);
}

- (void)finish:(NSDictionary *)data generation:(NSUInteger)generation {
    if (!_inFlight || generation != _generation) {
        return;
    }
    _inFlight = NO;
    dispatch_source_set_timer(_timeoutTimer, DISPATCH_TIME_FOREVER,
                              DISPATCH_TIME_FOREVER, 0);
    if (_debug) {
        fprintf(stderr, "tmux-qqmusic media: query %s finished %.2f ms (%s)\n",
                _pendingReason.UTF8String,
                (CFAbsoluteTimeGetCurrent() - _queryStarted) * 1000.0,
                data.count ? "QQ" : "empty");
        fflush(stderr);
    }
    [self setPollingInterval:(data.count ? 2 : 5) * NSEC_PER_SEC];
    [self emit:data];
    if (_dirty) {
        _dirty = NO;
        [self request:@"coalesced-event"];
    }
}

- (void)query {
    if (_transportActive) return;
    if (_inFlight) {
        _dirty = YES;
        return;
    }
    _inFlight = YES;
    _queryStarted = CFAbsoluteTimeGetCurrent();
    NSUInteger generation = ++_generation;
    dispatch_source_set_timer(
        _timeoutTimer, dispatch_time(DISPATCH_TIME_NOW, QQQueryTimeout),
        DISPATCH_TIME_FOREVER, 10 * NSEC_PER_MSEC);
    MediaRemote *mr = g_mediaRemote;
    mr.getNowPlayingClients(_queue, ^(NSArray *clients) {
        @autoreleasepool {
            if (!self->_inFlight || generation != self->_generation) {
                return;
            }
            NSMutableArray *paths = [NSMutableArray array];
            self->_qqPID = 0;
            for (id client in clients) {
                NSString *bundle = (__bridge NSString *)
                    mr.nowPlayingClientGetBundleIdentifier(client);
                if (![bundle isEqualToString:QQBundleIdentifier]) {
                    continue;
                }
                int pid = mr.nowPlayingClientGetProcessIdentifier(client);
                if (pid > 0 && kill(pid, 0) != 0 && errno == ESRCH) {
                    continue;
                }
                id path = (__bridge_transfer id)mr.nowPlayingPlayerPathCreate(
                    mr.getLocalOrigin(), client, nil);
                if (path) {
                    [paths addObject:path];
                    self->_qqPID = pid;
                }
            }
            if (paths.count == 0) {
                [self finish:@{} generation:generation];
                return;
            }
            // More than one QQ client can exist during a restart. Prefer the
            // playing candidate, then one with a title; never use another app.
            NSMutableArray *results = [NSMutableArray array];
            __block NSUInteger pending = paths.count;
            for (id path in paths) {
                __block NSDictionary *information = nil;
                __block unsigned int playbackState = 0;
                __block NSUInteger pendingFields = 2;
                void (^fieldReady)(void) = ^{
                    if (!self->_inFlight || generation != self->_generation) {
                        return;
                    }
                    if (--pendingFields != 0) {
                        return;
                    }
                    NSDictionary *payload = QQPayload(information, playbackState);
                    if (payload.count) {
                        [results addObject:payload];
                    }
                    if (--pending == 0) {
                        NSDictionary *selected = results.firstObject ?: @{};
                        for (NSDictionary *candidate in results) {
                            if ([candidate[@"playing"] boolValue]) {
                                selected = candidate;
                                break;
                            }
                        }
                        [self finish:selected generation:generation];
                    }
                };
                mr.getNowPlayingInfoForPlayer(
                    path, false, self->_queue,
                    ^(NSDictionary *result, id artwork) {
                        @autoreleasepool {
                            (void)artwork;
                            information = [result copy];
                            fieldReady();
                        }
                    });
                mr.getPlaybackStateForPlayer(path, self->_queue,
                    ^(unsigned int state) {
                        @autoreleasepool {
                            playbackState = state;
                            fieldReady();
                        }
                    });
            }
        }
    });
}

- (BOOL)isRelevant:(NSNotification *)notification {
    if ([notification.name isEqualToString:
            kMRMediaRemoteNowPlayingApplicationDidChangeNotification]) {
        return YES;
    }
    id client = notification.userInfo[kMRNowPlayingClientUserInfoKey];
    if (client) {
        NSString *bundle = (__bridge NSString *)
            g_mediaRemote.nowPlayingClientGetBundleIdentifier(client);
        if (bundle) {
            return [bundle isEqualToString:QQBundleIdentifier];
        }
    }
    NSNumber *pid = notification.userInfo[
        kMRMediaRemoteNowPlayingApplicationPIDUserInfoKey];
    // Unknown notifications may describe a newly registered QQ client.
    return !pid || _qqPID == 0 || pid.intValue == _qqPID;
}

- (void)start {
    _eventTimer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, _queue);
    _pollTimer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, _queue);
    _timeoutTimer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, _queue);
    __weak QQMusicMediaWatch *weakSelf = self;
    dispatch_source_set_event_handler(_eventTimer, ^{
        @autoreleasepool { [weakSelf query]; }
    });
    dispatch_source_set_event_handler(_pollTimer, ^{
        @autoreleasepool { [weakSelf request:@"poll"]; }
    });
    dispatch_source_set_event_handler(_timeoutTimer, ^{
        @autoreleasepool {
            QQMusicMediaWatch *watch = weakSelf;
            if (!watch || !watch->_inFlight) {
                return;
            }
            watch->_inFlight = NO;
            ++watch->_generation; // Ignore late callbacks from this request.
            watch->_dirty = NO;
            [watch reportError:@"QQ media query timed out; will retry"];
            if (!watch->_previous) {
                [watch emit:@{}];
            }
            [watch setPollingInterval:2 * NSEC_PER_SEC];
        }
    });
    dispatch_resume(_eventTimer);
    dispatch_resume(_pollTimer);
    dispatch_resume(_timeoutTimer);

    NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
    for (NSString *name in @[
             kMRMediaRemoteNowPlayingInfoDidChangeNotification,
             kMRMediaRemoteNowPlayingApplicationIsPlayingDidChangeNotification,
             kMRMediaRemoteNowPlayingApplicationDidChangeNotification,
             kMRMediaRemoteNowPlayingPlaybackQueueDidChangeNotification,
         ]) {
        id token = [center addObserverForName:name object:nil queue:nil
            usingBlock:^(NSNotification *notification) {
                dispatch_async(self->_queue, ^{
                    @autoreleasepool {
                        if ([self isRelevant:notification]) {
                            if (self->_debug) {
                                fprintf(stderr, "tmux-qqmusic media: event %s\n",
                                        notification.name.UTF8String);
                                fflush(stderr);
                            }
                            [self request:notification.name];
                        }
                    }
                });
            }];
        [_observers addObject:token];
    }
    NSNotificationCenter *workspace = NSWorkspace.sharedWorkspace.notificationCenter;
    for (NSString *name in @[ NSWorkspaceDidLaunchApplicationNotification,
                             NSWorkspaceDidTerminateApplicationNotification ]) {
        id token = [workspace addObserverForName:name object:nil queue:nil
            usingBlock:^(NSNotification *notification) {
                NSRunningApplication *app = notification.userInfo[NSWorkspaceApplicationKey];
                if ([app.bundleIdentifier isEqualToString:QQBundleIdentifier]) {
                    dispatch_async(self->_queue, ^{
                        @autoreleasepool { [self request:notification.name]; }
                    });
                }
            }];
        [_workspaceObservers addObject:token];
    }
    g_mediaRemote.registerForNowPlayingNotifications(_queue);
    dispatch_async(_queue, ^{
        @autoreleasepool {
            [self setPollingInterval:2 * NSEC_PER_SEC];
            self->_pendingReason = @"initial";
            [self query];
        }
    });
}

- (void)setTransportActive:(BOOL)active {
    dispatch_async(_queue, ^{
        if (self->_transportActive == active) return;
        self->_transportActive = active;
        self->_dirty = NO;
        self->_inFlight = NO;
        ++self->_generation;
        dispatch_source_set_timer(self->_eventTimer, DISPATCH_TIME_FOREVER, DISPATCH_TIME_FOREVER, 0);
        dispatch_source_set_timer(self->_timeoutTimer, DISPATCH_TIME_FOREVER, DISPATCH_TIME_FOREVER, 0);
        if (active) {
            dispatch_source_set_timer(self->_pollTimer, DISPATCH_TIME_FOREVER, DISPATCH_TIME_FOREVER, 0);
        } else {
            self->_previous = nil; // A fresh empty reply must hide lyrics after QQ exits.
            self->_pollInterval = 0;
            [self setPollingInterval:2*NSEC_PER_SEC];
            self->_pendingReason = @"transport-fallback";
            [self query];
        }
    });
}

- (void)stop {
    g_mediaRemote.unregisterForNowPlayingNotifications();
    for (id token in _observers) {
        [NSNotificationCenter.defaultCenter removeObserver:token];
    }
    for (id token in _workspaceObservers) {
        [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:token];
    }
    [_observers removeAllObjects];
    [_workspaceObservers removeAllObjects];
    dispatch_sync(_queue, ^{
        self->_inFlight = NO;
        ++self->_generation;
        dispatch_source_cancel(self->_eventTimer);
        dispatch_source_cancel(self->_pollTimer);
        dispatch_source_cancel(self->_timeoutTimer);
    });
}
@end
static QQMusicMediaWatch *QQMediaWatch;
void qqmusic_media_transport(BOOL active) { [QQMediaWatch setTransportActive:active]; }

// This no-argument ABI matches the adapter's DynaLoader entry points. The
// existing framework SIGINT/SIGTERM handler stops this thread's CFRunLoop.
__attribute__((visibility("default"))) void qqmusic_watch(void) {
    @autoreleasepool {
        MediaRemote *mr = g_mediaRemote;
        if (!mr.registerForNowPlayingNotifications ||
            !mr.unregisterForNowPlayingNotifications ||
            !mr.getNowPlayingClients || !mr.nowPlayingClientGetBundleIdentifier ||
            !mr.nowPlayingClientGetProcessIdentifier || !mr.getLocalOrigin ||
            !mr.nowPlayingPlayerPathCreate || !mr.getNowPlayingInfoForPlayer ||
            !mr.getPlaybackStateForPlayer) {
            fprintf(stderr, "tmux-qqmusic media: per-client MediaRemote API unavailable\n");
            exit(1);
        }
        signal(SIGPIPE, SIG_IGN);
        QQMusicMediaWatch *watch = [[QQMusicMediaWatch alloc] init];
        QQMediaWatch = watch;
        qqmusic_hover_start();
        [watch start];
        CFRunLoopRun();
        [watch stop];
        QQMediaWatch = nil;
        qqmusic_hover_stop();
    }
}
