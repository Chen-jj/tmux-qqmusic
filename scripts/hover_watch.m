// MIT licensed. Public AppKit/Accessibility geometry; observes only mouse motion.
#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#include <libproc.h>
#include <sys/proc_info.h>
#include <unistd.h>
#include <errno.h>
extern NSDictionary *qqmusic_system_metrics(void);
extern void qqmusic_media_transport(BOOL active);

static void QQHoverEmit(NSDictionary *value) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:value options:0 error:nil];
    if (!data) return;
    flockfile(stdout);
    fwrite(data.bytes,1,data.length,stdout);fputc('\n',stdout);fflush(stdout);
    funlockfile(stdout);
}
static id QQAX(AXUIElementRef element, NSString *key) {
    CFTypeRef result = NULL;
    AXUIElementCopyAttributeValue(element,(__bridge CFStringRef)key,&result);
    return CFBridgingRelease(result);
}
static CGRect QQFrame(AXUIElementRef element) {
    id value=QQAX(element,@"AXFrame");CGRect frame=CGRectZero;
    if (value && CFGetTypeID((__bridge CFTypeRef)value)==AXValueGetTypeID())
        AXValueGetValue((__bridge AXValueRef)value,kAXValueCGRectType,&frame);
    return frame;
}
static BOOL QQAncestor(pid_t child,pid_t terminal) {
    for (int n=0;child>1 && n<16;n++) {
        if(child==terminal)return YES;
        struct proc_bsdinfo info;
        if(proc_pidinfo(child,PROC_PIDTBSDINFO,0,&info,sizeof(info))!=sizeof(info))break;
        child=info.pbi_ppid;
    }
    return NO;
}
static NSString *QQTitle(NSString *value) {
    value=[value stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    NSRange badge=[value rangeOfString:@"Action Required | "];
    if(badge.location!=NSNotFound && badge.location<32)value=[value substringFromIndex:NSMaxRange(badge)];
    while(value.length && [value characterAtIndex:0]>=0x2800 && [value characterAtIndex:0]<=0x28ff)
        value=[[value substringFromIndex:1] stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
    return value?:@"";
}
static pid_t QQTerminal(pid_t child) {
    for(int n=0;child>1 && n<16;n++) {
        NSRunningApplication *app=[NSRunningApplication runningApplicationWithProcessIdentifier:child];
        if(app.bundleIdentifier.length)return child;
        struct proc_bsdinfo info;
        if(proc_pidinfo(child,PROC_PIDTBSDINFO,0,&info,sizeof(info))!=sizeof(info))break;
        child=info.pbi_ppid;
    }
    return 0;
}
static id QQAreaElement(AXUIElementRef root,int depth) {
    if(depth>8)return nil;
    if([QQAX(root,@"AXRole") isEqual:@"AXTextArea"])return (__bridge id)root;
    for(id child in (NSArray*)QQAX(root,@"AXChildren")) {
        if(CFEqual((__bridge CFTypeRef)child,root))continue;
        id area=QQAreaElement((__bridge AXUIElementRef)child,depth+1);
        if(area)return area;
    }
    return nil;
}
static NSUInteger QQCells(NSString *text) {
    __block NSUInteger count=0;
    [text enumerateSubstringsInRange:NSMakeRange(0,text.length) options:NSStringEnumerationByComposedCharacterSequences
        usingBlock:^(NSString *part,NSRange a,NSRange b,BOOL *stop){
        unichar first=[part characterAtIndex:0];uint32_t scalar=first;
        if(CFStringIsSurrogateHighCharacter(first) && part.length>1)scalar=CFStringGetLongCharacterForSurrogatePair(first,[part characterAtIndex:1]);
        BOOL wide=(scalar>=0x1100 && scalar<=0x115f)||(scalar>=0x2e80 && scalar<=0xa4cf)||
           (scalar>=0xac00 && scalar<=0xd7a3)||(scalar>=0xf900 && scalar<=0xfaff)||
           (scalar>=0xfe10 && scalar<=0xfe6f)||(scalar>=0xff00 && scalar<=0xff60)||
           (scalar>=0x1f000)||(part.length>1 && [part rangeOfString:@"\ufe0f"].location!=NSNotFound);
        count+=wide?2:1;
    }];return count;
}
static NSString *QQStatusRow(AXUIElementRef area) {
    NSNumber *number=QQAX(area,@"AXNumberOfCharacters");if(!number)return nil;
    CFIndex length=number.longLongValue;if(length<=0)return nil;
    CFRange range=CFRangeMake(MAX(0,length-512),MIN(length,512));
    AXValueRef value=AXValueCreate(kAXValueCFRangeType,&range);CFTypeRef text=NULL;
    AXError error=AXUIElementCopyParameterizedAttributeValue(area,CFSTR("AXStringForRange"),value,&text);CFRelease(value);
    if(error!=kAXErrorSuccess || !text)return nil;
    NSString *tail=CFBridgingRelease(text);
    for(NSString *row in [[tail componentsSeparatedByString:@"\n"] reverseObjectEnumerator])if(row.length)return row;
    return nil;
}
static CGRect QQWidget(AXUIElementRef area,CGRect canvas,NSDictionary *client,NSUInteger width) {
    NSString *row=QQStatusRow(area);NSRange marker=[row rangeOfString:@"♫\u2007"];
    if(!row || marker.location==NSNotFound)return CGRectZero;
    double columns=[client[@"columns"] doubleValue],rows=[client[@"rows"] doubleValue];
    if(columns<=0||rows<=0)return CGRectZero;
    NSPoint middle=NSMakePoint(CGRectGetMidX(canvas),NSMaxY(NSScreen.screens.firstObject.frame)-CGRectGetMidY(canvas));
    double scale=1;for(NSScreen *screen in NSScreen.screens)if(NSPointInRect(middle,screen.frame)){scale=screen.backingScaleFactor;break;}
    double cellWidth=[client[@"cell_width"] doubleValue]/scale,cellHeight=[client[@"cell_height"] doubleValue]/scale;
    if(cellWidth<=0)cellWidth=canvas.size.width/columns;if(cellHeight<=0)cellHeight=canvas.size.height/rows;
    double padX=MAX(0,(canvas.size.width-columns*cellWidth)/2),padY=MAX(0,(canvas.size.height-rows*cellHeight)/2);
    NSUInteger start=QQCells([row substringToIndex:marker.location]);
    return CGRectMake(canvas.origin.x+padX+start*cellWidth,canvas.origin.y+padY+(rows-1)*cellHeight,width*cellWidth,cellHeight);
}
static BOOL QQWindowAtPoint(CGPoint point,pid_t owner,CGRect frame) {
    NSArray *windows=CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly,kCGNullWindowID));
    for(NSDictionary *window in windows) {
        CGRect bounds=CGRectZero;
        CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)window[(id)kCGWindowBounds],&bounds);
        if(!CGRectContainsPoint(bounds,point) || [window[(id)kCGWindowAlpha] doubleValue]<=0)continue;
        return [window[(id)kCGWindowOwnerPID] intValue]==owner &&
               fabs(bounds.origin.x-frame.origin.x)<5 && fabs(bounds.origin.y-frame.origin.y)<5 &&
               fabs(bounds.size.width-frame.size.width)<5 && fabs(bounds.size.height-frame.size.height)<5;
    }
    return NO;
}
@interface QQHoverWatch : NSObject {
    NSArray *_clients;
    NSUInteger _width;
    id _monitor;
    id _activation;
    dispatch_source_t _inputSource;
    NSMutableData *_input;
    NSTimer *_dwell;
    NSDictionary *_client;
    CGRect _canvas;
    CFAbsoluteTime _geometryUntil;
    CGPoint _lastPoint;
    BOOL _visible;
    BOOL _trusted;
    NSString *_title;
    NSString *_artist;
    NSPanel *_panel;
    NSTextField *_titleLabel;
    NSTextField *_artistLabel;
    pid_t _frontPID;
    CFMachPortRef _mouseTap;
    CFRunLoopSourceRef _mouseSource;
    AXObserverRef _focusObserver;
    CFAbsoluteTime _dwellStarted;
    NSArray *_regions;
    NSMutableDictionary *_windows;
    NSTimer *_poll;
    BOOL _suppressUntilMotion;
    CFAbsoluteTime _hitUntil;
    BOOL _hitValid;
    NSString *_status;
    BOOL _enabled;
    CGRect _anchor;
    BOOL _nearStatus;
    NSDictionary *_geometryReport;
    CFAbsoluteTime _geometryRetryUntil;
}
- (void)start;
- (void)stop;
- (void)motion;
- (void)showPanel;
- (void)observeFocus;
- (void)clear;
- (void)enableMouseTap;
- (void)rebuildRegions;
- (void)focusChanged;
- (void)status:(NSString *)reason;
- (void)setPollInterval:(NSTimeInterval)interval;
- (void)setMotionEnabled:(BOOL)enabled;
@end
@interface QQInfoPanel : NSPanel @end
@implementation QQInfoPanel
- (BOOL)canBecomeKeyWindow {return NO;}
- (BOOL)canBecomeMainWindow {return NO;}
@end
static CGEventRef QQMouseEvent(CGEventTapProxy proxy,CGEventType type,CGEventRef event,void *context) {
    QQHoverWatch *watch=(__bridge QQHoverWatch *)context;
    if(type==kCGEventTapDisabledByTimeout || type==kCGEventTapDisabledByUserInput)[watch enableMouseTap];
    else [watch motion];
    return event;
}
static void QQFocusChanged(AXObserverRef observer,AXUIElementRef element,CFStringRef notification,void *context) {
    QQHoverWatch *watch=(__bridge QQHoverWatch *)context;
    [watch focusChanged];
}
@implementation QQHoverWatch
- (void)status:(NSString *)reason {
    if(![_status isEqual:reason]){_status=reason;QQHoverEmit(@{@"type":@"hover_status",@"reason":reason});}
}
- (void)enableMouseTap {if(_mouseTap && _enabled)CGEventTapEnable(_mouseTap,true);}
- (void)focusChanged {
    if(!_enabled)return;
    CGEventRef event=CGEventCreate(NULL);_lastPoint=CGEventGetLocation(event);CFRelease(event);
    _suppressUntilMotion=YES;[self status:@"focus_changed"];[self clear];
}
- (void)rebuildRegions {
    @autoreleasepool {
    if(!_trusted)return;
    if(!_enabled){
        _regions=@[];[self status:@"not_playing"];
        NSDictionary *report=@{@"type":@"hover_geometry",@"regions":@0,@"boxes":@[]};
        if(![report isEqual:_geometryReport]){_geometryReport=report;QQHoverEmit(report);}
        return;
    }
    NSMutableArray *regions=[NSMutableArray array],*debug=[NSMutableArray array];NSMutableDictionary *kept=[NSMutableDictionary dictionary];
    for(NSDictionary *client in _clients) {
        pid_t terminal=[client[@"terminal_pid"] intValue];
        if(!terminal)terminal=QQTerminal([client[@"pid"] intValue]);
        if(!terminal){[debug addObject:@{@"client_pid":client[@"pid"]?:@0,@"terminal":@0}];continue;}
        id window=nil;
        NSDictionary *old=_windows[client[@"name"]];
        if([old[@"pid"] isEqual:client[@"pid"]] && QQFrame((__bridge AXUIElementRef)old[@"window"]).size.width>0)
            window=old[@"window"];
        AXUIElementRef app=AXUIElementCreateApplication(terminal);
        NSArray *candidates=QQAX(app,@"AXWindows");
        NSMutableDictionary *detail=[@{@"terminal":@(terminal),@"windows":@(candidates.count),
                    @"expected_title":client[@"title"]?:@""} mutableCopy];
        NSMutableArray *titles=[NSMutableArray array];for(id candidate in candidates)
            [titles addObject:QQAX((__bridge AXUIElementRef)candidate,@"AXTitle")?:@""];
        detail[@"titles"]=titles;
        if(!window)for(id candidate in candidates)
            if([QQTitle(QQAX((__bridge AXUIElementRef)candidate,@"AXTitle")) isEqual:QQTitle(client[@"title"])]){window=candidate;break;}
        if(!window && candidates.count==1)window=candidates.firstObject;
        if(window) {
            id area=old[@"area"]?:QQAreaElement((__bridge AXUIElementRef)window,0);
            CGRect canvas=area?QQFrame((__bridge AXUIElementRef)area):CGRectZero;
            CGRect outer=QQFrame((__bridge AXUIElementRef)window);
            CGRect widget=area?QQWidget((__bridge AXUIElementRef)area,canvas,client,_width):CGRectZero;
            detail[@"canvas"]=NSStringFromRect(NSRectFromCGRect(canvas));
            detail[@"widget"]=NSStringFromRect(NSRectFromCGRect(widget));
            detail[@"row"]=area?QQStatusRow((__bridge AXUIElementRef)area)?:@"":@"";
            if(canvas.size.width>0 && widget.size.width>0) {
                NSDictionary *region=@{@"client":client,@"owner":@(terminal),@"window":window,@"area":area,
                     @"canvas":[NSValue valueWithRect:NSRectFromCGRect(canvas)],@"outer":[NSValue valueWithRect:NSRectFromCGRect(outer)],
                     @"widget":[NSValue valueWithRect:NSRectFromCGRect(widget)]};
                [regions addObject:region];kept[client[@"name"]]=@{@"pid":client[@"pid"],@"window":window,@"area":area};
            }
        }
        [debug addObject:detail];
        CFRelease(app);
    }
    _regions=regions;_windows=kept;_geometryUntil=CFAbsoluteTimeGetCurrent()+0.5;
    if(!_regions.count)[self status:@"no_window"];
    NSMutableArray *boxes=[NSMutableArray array];
    for(NSDictionary *region in _regions){CGRect box=NSRectToCGRect([region[@"widget"] rectValue]);
        [boxes addObject:@{@"client":region[@"client"][@"name"],@"x":@(box.origin.x),@"y":@(box.origin.y),
                          @"width":@(box.size.width),@"height":@(box.size.height)}];}
    NSDictionary *report=@{@"type":@"hover_geometry",@"regions":@(_regions.count),@"boxes":boxes};
    if(![report isEqual:_geometryReport]) {
        _geometryReport=report;
        NSMutableDictionary *value=[report mutableCopy];
        if(getenv("QQMUSIC_HOVER_DEBUG"))value[@"debug"]=debug;
        QQHoverEmit(value);
    }
    }
}
- (void)clear {
    [self setPollInterval:!_enabled?0:(_trusted && _clients.count && !_regions.count && CFAbsoluteTimeGetCurrent()<_geometryRetryUntil)?0.1:1.0];
    [_dwell invalidate];_dwell=nil;
    if(_visible)QQHoverEmit(@{@"type":@"hover_leave",@"client":_client[@"name"]?:@""});
    [_panel orderOut:nil];
    _visible=NO;_client=nil;
}
- (void)configure:(NSDictionary *)config {
    @autoreleasepool {
    if([config[@"type"] isEqual:@"media_mode"]) {
        qqmusic_media_transport([config[@"transport"] boolValue]);return;
    }
    if([config[@"type"] isEqual:@"status_metrics"]) {
        NSMutableDictionary *value=[qqmusic_system_metrics() mutableCopy];
        value[@"type"]=@"status_metrics";QQHoverEmit(value);return;
    }
    if([config[@"type"] isEqual:@"hover_show"]) {
        if(!_enabled)return;
        _title=config[@"title"]?:@"";_artist=config[@"artist"]?:@"";
        _client=config[@"client"];[_dwell invalidate];_dwell=nil;
        _suppressUntilMotion=NO;
        NSDictionary *region=nil;
        for(NSDictionary *candidate in _regions)if([candidate[@"client"][@"name"] isEqual:_client[@"name"]]){region=candidate;break;}
        if(!region){[self rebuildRegions];for(NSDictionary *candidate in _regions)
            if([candidate[@"client"][@"name"] isEqual:_client[@"name"]]){region=candidate;break;}}
        if(!region){[self clear];return;}
        _anchor=NSRectToCGRect([region[@"widget"] rectValue]);
        if(_title.length && _client){_visible=YES;[self showPanel];
            QQHoverEmit(@{@"type":@"hover_enter",@"client":_client[@"name"]?:@"",
                        @"native_panel":@YES,@"panel_visible":@(_panel.visible),@"trigger":@"click"});}
        return;
    }
    if([config[@"type"] isEqual:@"hover_config"]) {
        BOOL changed=_enabled!=[config[@"enabled"] boolValue];
        if(!_enabled || ![_clients isEqual:config[@"clients"]])_geometryRetryUntil=CFAbsoluteTimeGetCurrent()+2;
        _clients=config[@"clients"]?:@[];
        _width=[config[@"width"] unsignedIntegerValue];
        _enabled=[config[@"enabled"] boolValue];
        if(changed){[self setMotionEnabled:_enabled];[self observeFocus];}
        _title=config[@"title"]?:@"";_artist=config[@"artist"]?:@"";
        _titleLabel.stringValue=_title;_artistLabel.stringValue=_artist;
        if(!_title.length || !_enabled)[self clear];
        _geometryUntil=0;
        [self rebuildRegions];
        [self motion];
    }
    }
}
- (void)setPollInterval:(NSTimeInterval)interval {
    if(interval<=0 && !_poll)return;
    if(interval>0 && _poll && fabs(_poll.timeInterval-interval)<0.001)return;
    [_poll invalidate];_poll=nil;
    QQHoverEmit(@{@"type":@"hover_poll",@"poll_ms":@(interval*1000)});
    if(interval>0) {
        __weak QQHoverWatch *weak=self;
        _poll=[NSTimer scheduledTimerWithTimeInterval:interval repeats:YES block:^(NSTimer *timer){[weak motion];}];
        _poll.tolerance=MIN(interval/10,0.05);
    }
}
- (void)setMotionEnabled:(BOOL)enabled {
    if(_mouseTap){CGEventTapEnable(_mouseTap,enabled);return;}
    if(!enabled){if(_monitor)[NSEvent removeMonitor:_monitor];_monitor=nil;return;}
    if(!_monitor) {
        __weak QQHoverWatch *weak=self;
        _monitor=[NSEvent addGlobalMonitorForEventsMatchingMask:(NSEventMaskMouseMoved|NSEventMaskLeftMouseDragged|
                    NSEventMaskRightMouseDragged|NSEventMaskOtherMouseDragged|NSEventMaskLeftMouseUp|
                    NSEventMaskRightMouseUp|NSEventMaskOtherMouseUp) handler:^(NSEvent *event){[weak motion];}];
    }
}
- (void)motion {
    @autoreleasepool {
    if(!_enabled){[self setPollInterval:0];if(_visible)[self clear];return;}
    if(!_trusted || !_clients.count){[self setPollInterval:1.0];if(_visible)[self clear];return;}
    CGEventRef event=CGEventCreate(NULL);CGPoint point=CGEventGetLocation(event);CFRelease(event);
    if(NSEvent.pressedMouseButtons){[self clear];return;}
    if(_suppressUntilMotion && hypot(point.x-_lastPoint.x,point.y-_lastPoint.y)<=3){[self status:@"waiting_for_movement"];return;}
    _suppressUntilMotion=NO;
    CFAbsoluteTime now=CFAbsoluteTimeGetCurrent();
    BOOL near=NO;
    for(NSDictionary *region in _regions) {
        CGRect widget=NSRectToCGRect([region[@"widget"] rectValue]);
        if(point.y>=CGRectGetMinY(widget)-widget.size.height && point.y<=CGRectGetMaxY(widget)+widget.size.height){near=YES;break;}
    }
    if(near && !_nearStatus)_geometryUntil=0;
    _nearStatus=near;
    if(!_regions.count && now>=_geometryUntil)[self rebuildRegions];
    if(now>=_geometryUntil)for(NSDictionary *region in _regions)
        if(CGRectContainsPoint(NSRectToCGRect([region[@"outer"] rectValue]),point)) {
            BOOL moved=!CGRectEqualToRect(QQFrame((__bridge AXUIElementRef)region[@"window"]),NSRectToCGRect([region[@"outer"] rectValue]));
            if(near || moved || _visible || _dwell)[self rebuildRegions];
            else _geometryUntil=now+2;
            break;
        }
    NSDictionary *chosen=nil;
    for(NSDictionary *region in _regions) {
        CGRect box=NSRectToCGRect([region[@"widget"] rectValue]);
        if(CGRectContainsPoint(box,point)){chosen=region;break;}
    }
    if(!chosen){[self status:_regions.count?@"outside_lyrics":@"no_window"];[self clear];return;}
    [self setPollInterval:0.1];
    NSDictionary *client=chosen[@"client"];
    if(now>=_hitUntil || ![_client[@"name"] isEqual:client[@"name"]]) {
        _hitValid=QQWindowAtPoint(point,[chosen[@"owner"] intValue],NSRectToCGRect([chosen[@"outer"] rectValue]));
        _hitUntil=now+0.5;
    }
    if(!_hitValid){[self status:@"occluded"];[self clear];return;}
    _canvas=NSRectToCGRect([chosen[@"canvas"] rectValue]);
    _anchor=NSRectToCGRect([chosen[@"widget"] rectValue]);
    double columns=[client[@"columns"] doubleValue],rows=[client[@"rows"] doubleValue];
    if(columns<=0 || rows<=0 || _canvas.size.width<=0){[self clear];return;}
    double cellWidth=_canvas.size.width/columns;
    CGRect region=NSRectToCGRect([chosen[@"widget"] rectValue]);
    if(!CGRectContainsPoint(region,point)){[self clear];return;}
    BOOL changed=![_client[@"name"] isEqual:client[@"name"]];
    _client=client;
    if(!_visible && (changed || !_dwell || hypot(point.x-_lastPoint.x,point.y-_lastPoint.y)>3)) {
        [_dwell invalidate];_lastPoint=point;
        [self status:@"waiting"];
        _dwellStarted=CFAbsoluteTimeGetCurrent();
        __weak QQHoverWatch *weak=self;
        _dwell=[NSTimer scheduledTimerWithTimeInterval:1.0 repeats:NO block:^(NSTimer *timer){
            QQHoverWatch *watch=weak;if(!watch)return;
            [watch motion];
            if(!watch->_client || watch->_visible || watch->_dwell!=timer)return;
            if(!watch->_title.length)return;
            watch->_visible=YES;watch->_dwell=nil;
            [watch status:@"visible"];
            [watch showPanel];
            QQHoverEmit(@{@"type":@"hover_enter",@"client":watch->_client[@"name"],
              @"native_panel":@YES,
              @"panel_visible":@(watch->_panel.visible),
              @"trigger":@"hover",@"dwell_ms":@((CFAbsoluteTimeGetCurrent()-watch->_dwellStarted)*1000),
              @"x":@(MAX(0,floor((watch->_lastPoint.x-watch->_canvas.origin.x)/cellWidth))),
              @"y":@((NSInteger)rows-1),@"columns":@(columns),@"rows":@(rows)});
        }];
    }
    }
}
- (void)showPanel {
    if(!_panel) {
        _panel=[[QQInfoPanel alloc] initWithContentRect:NSMakeRect(0,0,320,66)
                styleMask:(NSWindowStyleMaskNonactivatingPanel|NSWindowStyleMaskBorderless)
                backing:NSBackingStoreBuffered defer:NO];
        _panel.floatingPanel=YES;_panel.ignoresMouseEvents=YES;_panel.hidesOnDeactivate=NO;
        _panel.opaque=NO;_panel.backgroundColor=NSColor.clearColor;_panel.hasShadow=YES;
        _panel.level=NSFloatingWindowLevel;
        _panel.collectionBehavior=NSWindowCollectionBehaviorTransient|NSWindowCollectionBehaviorMoveToActiveSpace|
                                   NSWindowCollectionBehaviorFullScreenAuxiliary|NSWindowCollectionBehaviorIgnoresCycle;
        NSVisualEffectView *view=[[NSVisualEffectView alloc] initWithFrame:NSMakeRect(0,0,320,66)];
        view.material=NSVisualEffectMaterialPopover;view.blendingMode=NSVisualEffectBlendingModeBehindWindow;
        view.state=NSVisualEffectStateActive;view.wantsLayer=YES;view.layer.cornerRadius=8;
        view.appearance=[NSAppearance appearanceNamed:NSAppearanceNameVibrantDark];
        _titleLabel=[NSTextField labelWithString:@""];_titleLabel.frame=NSMakeRect(12,35,296,20);
        _titleLabel.font=[NSFont systemFontOfSize:13 weight:NSFontWeightSemibold];
        _titleLabel.lineBreakMode=NSLineBreakByTruncatingTail;
        _artistLabel=[NSTextField labelWithString:@""];_artistLabel.frame=NSMakeRect(12,12,296,18);
        _artistLabel.font=[NSFont systemFontOfSize:12];_artistLabel.textColor=NSColor.secondaryLabelColor;
        _artistLabel.lineBreakMode=NSLineBreakByTruncatingTail;
        [view addSubview:_titleLabel];[view addSubview:_artistLabel];_panel.contentView=view;
    }
    _titleLabel.stringValue=_title?:@"";_artistLabel.stringValue=_artist?:@"";
    NSPoint mouse=NSEvent.mouseLocation;
    if(_anchor.size.width>0)mouse=NSMakePoint(CGRectGetMidX(_anchor),NSMaxY(NSScreen.screens.firstObject.frame)-CGRectGetMinY(_anchor));
    NSScreen *screen=NSScreen.screens.firstObject;
    for(NSScreen *candidate in NSScreen.screens)if(NSPointInRect(mouse,candidate.frame)){screen=candidate;break;}
    NSRect bounds=screen.visibleFrame;
    NSPoint origin=NSMakePoint(MAX(NSMinX(bounds),MIN(mouse.x-160,NSMaxX(bounds)-320)),
                             MAX(NSMinY(bounds),MIN(mouse.y+20,NSMaxY(bounds)-66)));
    [_panel setFrameOrigin:origin];[_panel orderFrontRegardless];
}
- (void)observeFocus {
    if(_focusObserver){CFRunLoopRemoveSource(CFRunLoopGetMain(),AXObserverGetRunLoopSource(_focusObserver),kCFRunLoopCommonModes);
        CFRelease(_focusObserver);_focusObserver=NULL;}
    if(!_enabled || !_trusted || _frontPID<=0)return;
    if(AXObserverCreate(_frontPID,QQFocusChanged,&_focusObserver)==kAXErrorSuccess){
        AXUIElementRef app=AXUIElementCreateApplication(_frontPID);
        AXObserverAddNotification(_focusObserver,app,kAXFocusedWindowChangedNotification,(__bridge void*)self);
        CFRelease(app);CFRunLoopAddSource(CFRunLoopGetMain(),AXObserverGetRunLoopSource(_focusObserver),kCFRunLoopCommonModes);
    }
}
- (void)start {
    qqmusic_system_metrics(); // Seed the CPU interval before the first request.
    _trusted=AXIsProcessTrusted();_clients=@[];_regions=@[];_windows=[NSMutableDictionary dictionary];_width=46;_input=[NSMutableData data];
    _frontPID=NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier;
    [[NSApplication sharedApplication] setActivationPolicy:NSApplicationActivationPolicyAccessory];
    CGEventMask mask=CGEventMaskBit(kCGEventMouseMoved)|CGEventMaskBit(kCGEventLeftMouseDragged)|
        CGEventMaskBit(kCGEventRightMouseDragged)|CGEventMaskBit(kCGEventOtherMouseDragged)|
        CGEventMaskBit(kCGEventLeftMouseUp)|CGEventMaskBit(kCGEventRightMouseUp)|CGEventMaskBit(kCGEventOtherMouseUp);
    _mouseTap=CGEventTapCreate(kCGSessionEventTap,kCGHeadInsertEventTap,kCGEventTapOptionListenOnly,
                              mask,QQMouseEvent,(__bridge void*)self);
    if(_mouseTap){_mouseSource=CFMachPortCreateRunLoopSource(kCFAllocatorDefault,_mouseTap,0);
        CFRunLoopAddSource(CFRunLoopGetMain(),_mouseSource,kCFRunLoopCommonModes);CGEventTapEnable(_mouseTap,true);}
    __weak QQHoverWatch *weak=self;
    if(!_mouseTap)_monitor=[NSEvent addGlobalMonitorForEventsMatchingMask:(NSEventMaskMouseMoved|NSEventMaskLeftMouseDragged|
                    NSEventMaskRightMouseDragged|NSEventMaskOtherMouseDragged|NSEventMaskLeftMouseUp|
                    NSEventMaskRightMouseUp|NSEventMaskOtherMouseUp) handler:^(NSEvent *event){[weak motion];}];
    QQHoverEmit(@{@"type":@"hover_capability",@"accessibility":@(_trusted),@"monitor":@(_mouseTap!=NULL || _monitor!=nil)});
    [self setMotionEnabled:_enabled];
    [self observeFocus];
    _activation=[NSWorkspace.sharedWorkspace.notificationCenter addObserverForName:NSWorkspaceDidActivateApplicationNotification
           object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *note){
                QQHoverWatch *watch=weak;if(!watch)return;
                watch->_frontPID=[note.userInfo[NSWorkspaceApplicationKey] processIdentifier];
                if(!watch->_enabled)return;
                [watch focusChanged];[watch observeFocus];[watch rebuildRegions];
           }];
    _inputSource=dispatch_source_create(DISPATCH_SOURCE_TYPE_READ,STDIN_FILENO,0,dispatch_get_main_queue());
    dispatch_source_set_event_handler(_inputSource, ^{
        @autoreleasepool {
        QQHoverWatch *watch=weak;if(!watch)return;
        char bytes[4096];ssize_t count=read(STDIN_FILENO,bytes,sizeof(bytes));
        if(count<0 && (errno==EINTR || errno==EAGAIN))return;
        if(count<=0){dispatch_source_cancel(watch->_inputSource);CFRunLoopStop(CFRunLoopGetMain());return;}
        [watch->_input appendBytes:bytes length:(NSUInteger)count];
        if(watch->_input.length>65536){[watch->_input setLength:0];return;}
        while(YES){
            const char *data=watch->_input.bytes;const char *newline=memchr(data,'\n',watch->_input.length);
            if(!newline)break;
            NSUInteger length=(NSUInteger)(newline-data);
            NSData *line=[watch->_input subdataWithRange:NSMakeRange(0,length)];
            [watch->_input replaceBytesInRange:NSMakeRange(0,length+1) withBytes:NULL length:0];
            id config=[NSJSONSerialization JSONObjectWithData:line options:0 error:nil];
            if([config isKindOfClass:NSDictionary.class])[watch configure:config];
        }
        }
    });
    dispatch_resume(_inputSource);
    [self setPollInterval:1.0];
}
- (void)stop {
    [_poll invalidate];
    [self clear];if(_monitor)[NSEvent removeMonitor:_monitor];
    if(_activation)[NSWorkspace.sharedWorkspace.notificationCenter removeObserver:_activation];
    if(_inputSource)dispatch_source_cancel(_inputSource);
    if(_mouseSource){CFRunLoopRemoveSource(CFRunLoopGetMain(),_mouseSource,kCFRunLoopCommonModes);CFRelease(_mouseSource);}
    if(_mouseTap){CGEventTapEnable(_mouseTap,false);CFRelease(_mouseTap);}
    if(_focusObserver){CFRunLoopRemoveSource(CFRunLoopGetMain(),AXObserverGetRunLoopSource(_focusObserver),kCFRunLoopCommonModes);CFRelease(_focusObserver);}
}
@end
static QQHoverWatch *QQHover;
void qqmusic_hover_start(void){QQHover=[QQHoverWatch new];[QQHover start];}
void qqmusic_hover_stop(void){[QQHover stop];QQHover=nil;}
