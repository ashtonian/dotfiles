// night-shift: hold Night Shift on all day at one colour temperature.
//
// It talks to corebrightnessd through CoreBrightness, the private framework
// System Settings uses. The framework is loaded at run time, so a macOS
// release that drops a class or method fails here with a message instead of
// at launch. docs/NIGHT-SHIFT.md records the daemon behaviour this relies on.

#import <Foundation/Foundation.h>

typedef struct {
    int hour;
    int minute;
} NSHTime;

typedef struct {
    NSHTime nightStart;
    NSHTime dayStart;
} NSHSchedule;

typedef struct {
    float minKelvin;
    float maxKelvin;
    float midKelvin;
} NSHRange;

@protocol NSHBlueLightClient <NSObject>
+ (BOOL)supportsBlueLightReduction;
- (instancetype)initWithClientObj:(id)client;
- (BOOL)getCCT:(float *)kelvin;
- (BOOL)getCCTRange:(NSHRange *)range;
- (BOOL)setCCT:(float)kelvin commit:(BOOL)commit;
- (BOOL)setSchedule:(const NSHSchedule *)schedule;
- (BOOL)setMode:(int)mode;
- (BOOL)setEnabled:(BOOL)enabled withOption:(int)option;
@end

@protocol NSHBrightnessSystemClient <NSObject>
- (id)copyPropertyForKey:(NSString *)key;
@end

static NSString *const kFrameworkPath = @"/System/Library/PrivateFrameworks/CoreBrightness.framework";
static NSString *const kStatusKey = @"CBBlueReductionStatus";
static NSString *const kModeKey = @"BlueReductionMode";
static NSString *const kEnabledKey = @"BlueReductionEnabled";
static NSString *const kAvailableKey = @"BlueReductionAvailable";
static NSString *const kOverrideKey = @"BlueLightReductionAlgoOverride";
static NSString *const kScheduleKey = @"BlueLightReductionSchedule";
static NSString *const kNightStartHourKey = @"NightStartHour";
static NSString *const kNightStartMinuteKey = @"NightStartMinute";
static NSString *const kDayStartHourKey = @"DayStartHour";
static NSString *const kDayStartMinuteKey = @"DayStartMinute";
static NSString *const kRecordKelvinKey = @"Kelvin";

static const int kModeOff = 0;
static const int kModeCustom = 2;

// Night Shift has no all-day mode, and a schedule whose two times are equal is
// an empty window. 00:00 to 23:59 is the longest window, and the daemon still
// fades out over the two minutes before 23:59 and back in after 00:00.
static const NSHSchedule kAllDay = {.nightStart = {0, 0}, .dayStart = {23, 59}};

// setEnabled:withOption: with option 1 puts the daemon in its forced-on state
// (override 2). That state arms no schedule timers, so the fade around 23:59
// never runs. When the display turns off in that state, the daemon arms a
// check that drops it at the next re-evaluation once 30 minutes have passed.
// The status does not show the armed check, and a request triggers the
// re-evaluation, so the first request can be the one that drops it. Each
// attempt therefore asks twice: the first clears the check, the second sticks.
static const int kForcedOnOption = 1;
static const int kOverrideForcedOn = 2;
static const int kForceRequests = 2;
static const int kForceAttempts = 3;
static const NSTimeInterval kForceSettleSeconds = 1.0;
static const NSTimeInterval kPollSeconds = 0.05;

// getCCT returns a float of the stored strength mapped back to kelvin.
static const float kKelvinTolerance = 1.0f;

static NSString *const kUsage =
    @"usage: night-shift status\n"
    @"       night-shift check --kelvin K\n"
    @"       night-shift apply --kelvin K [--record FILE]\n"
    @"       night-shift hold\n"
    @"       night-shift restore FILE\n";

enum {
    kExitOK = 0,
    kExitFailed = 1,
    kExitUsage = 64,
    kExitUnavailable = 69,
    kExitSoftware = 70,
    kExitTempFail = 75,
};

static void printLine(FILE *stream, NSString *line) {
    fprintf(stream, "%s\n", line.UTF8String);
}

static NSString *timeString(NSHTime time) {
    NSString *text = [NSString stringWithFormat:@"%02d:%02d", time.hour, time.minute];
    return text;
}

static NSString *scheduleString(NSHSchedule schedule) {
    NSString *night = timeString(schedule.nightStart);
    NSString *day = timeString(schedule.dayStart);
    NSString *text = [NSString stringWithFormat:@"%@-%@", night, day];
    return text;
}

static BOOL sameSchedule(NSHSchedule a, NSHSchedule b) {
    BOOL nightSame = a.nightStart.hour == b.nightStart.hour && a.nightStart.minute == b.nightStart.minute;
    BOOL daySame = a.dayStart.hour == b.dayStart.hour && a.dayStart.minute == b.dayStart.minute;
    return nightSame && daySame;
}

static NSString *modeName(int mode) {
    switch (mode) {
    case 0:
        return @"off";
    case 1:
        return @"sunset to sunrise";
    case 2:
        return @"custom";
    default:
        return [NSString stringWithFormat:@"unknown (%d)", mode];
    }
}

static NSString *overrideName(int state) {
    switch (state) {
    case 0:
        return @"none (the schedule decides)";
    case 1:
        return @"forced off";
    case 2:
        return @"forced on";
    case 3:
        return @"off until the next scheduled change";
    case 4:
        return @"on until the next scheduled change";
    default:
        return [NSString stringWithFormat:@"unknown (%d)", state];
    }
}

static int intFrom(NSDictionary *dictionary, NSString *key) {
    id value = dictionary[key];
    if (![value isKindOfClass:[NSNumber class]]) {
        return -1;
    }
    int number = [value intValue];
    return number;
}

static NSHSchedule scheduleFrom(NSDictionary *dictionary) {
    NSDictionary *times = dictionary[kScheduleKey];
    if (![times isKindOfClass:[NSDictionary class]]) {
        times = @{};
    }
    NSHSchedule schedule = {
        .nightStart = {intFrom(times, kNightStartHourKey), intFrom(times, kNightStartMinuteKey)},
        .dayStart = {intFrom(times, kDayStartHourKey), intFrom(times, kDayStartMinuteKey)},
    };
    return schedule;
}

static NSDictionary *scheduleDictionary(NSHSchedule schedule) {
    NSDictionary *dictionary = @{
        kNightStartHourKey : @(schedule.nightStart.hour),
        kNightStartMinuteKey : @(schedule.nightStart.minute),
        kDayStartHourKey : @(schedule.dayStart.hour),
        kDayStartMinuteKey : @(schedule.dayStart.minute),
    };
    return dictionary;
}

static BOOL validSchedule(NSHSchedule schedule) {
    BOOL nightValid = schedule.nightStart.hour >= 0 && schedule.nightStart.hour <= 23 &&
                      schedule.nightStart.minute >= 0 && schedule.nightStart.minute <= 59;
    BOOL dayValid = schedule.dayStart.hour >= 0 && schedule.dayStart.hour <= 23 &&
                    schedule.dayStart.minute >= 0 && schedule.dayStart.minute <= 59;
    return nightValid && dayValid;
}

@interface NightShift : NSObject
@property(nonatomic, readonly) BOOL supported;
- (nullable instancetype)initWithError:(NSString **)error;
- (nullable NSDictionary *)status;
- (BOOL)kelvin:(float *)kelvin;
- (BOOL)rangeMin:(float *)minKelvin max:(float *)maxKelvin;
- (BOOL)setKelvin:(float)kelvin;
- (BOOL)setSchedule:(NSHSchedule)schedule;
- (BOOL)setMode:(int)mode;
- (BOOL)forceOn:(NSString **)error;
@end

@implementation NightShift {
    id<NSHBlueLightClient> _blueLight;
    id<NSHBrightnessSystemClient> _brightness;
}

- (nullable instancetype)initWithError:(NSString **)error {
    self = [super init];
    if (self == nil) {
        return nil;
    }
    NSBundle *framework = [NSBundle bundleWithPath:kFrameworkPath];
    NSError *loadError = nil;
    BOOL loaded = [framework loadAndReturnError:&loadError];
    if (!loaded) {
        *error = [NSString stringWithFormat:@"loading %@: %@", kFrameworkPath, loadError.localizedDescription];
        return nil;
    }
    Class blueLightClass = NSClassFromString(@"CBBlueLightClient");
    Class brightnessClass = NSClassFromString(@"BrightnessSystemClient");
    if (blueLightClass == Nil || brightnessClass == Nil) {
        *error = @"CoreBrightness has no CBBlueLightClient or BrightnessSystemClient; this macOS release changed it";
        return nil;
    }
    NSArray<NSString *> *needed = @[
        @"initWithClientObj:", @"getCCT:", @"getCCTRange:", @"setCCT:commit:", @"setSchedule:", @"setMode:",
        @"setEnabled:withOption:"
    ];
    for (NSString *name in needed) {
        SEL selector = NSSelectorFromString(name);
        BOOL responds = [blueLightClass instancesRespondToSelector:selector];
        if (!responds) {
            *error = [NSString stringWithFormat:@"CBBlueLightClient has no %@; this macOS release changed it", name];
            return nil;
        }
    }
    SEL statusSelector = NSSelectorFromString(@"copyPropertyForKey:");
    BOOL readsStatus = [brightnessClass instancesRespondToSelector:statusSelector];
    if (!readsStatus) {
        *error = @"BrightnessSystemClient has no copyPropertyForKey:; this macOS release changed it";
        return nil;
    }
    _supported = [(Class<NSHBlueLightClient>)blueLightClass supportsBlueLightReduction];
    // One client for the changes and the status reads, so a read follows the
    // changes sent before it on the same connection.
    _brightness = [[brightnessClass alloc] init];
    _blueLight = [[blueLightClass alloc] initWithClientObj:_brightness];
    if (_blueLight == nil || _brightness == nil) {
        *error = @"creating the CoreBrightness clients returned nothing";
        return nil;
    }
    return self;
}

- (nullable NSDictionary *)status {
    id value = [_brightness copyPropertyForKey:kStatusKey];
    if (![value isKindOfClass:[NSDictionary class]]) {
        return nil;
    }
    return value;
}

- (BOOL)kelvin:(float *)kelvin {
    BOOL ok = [_blueLight getCCT:kelvin];
    return ok;
}

// The daemon reports a range, and a temperature, only while a display that
// supports Night Shift is attached; a virtual display is not one. Without one
// this returns NO, and so does kelvin:.
- (BOOL)rangeMin:(float *)minKelvin max:(float *)maxKelvin {
    NSHRange range = {0};
    BOOL ok = [_blueLight getCCTRange:&range];
    if (!ok) {
        return NO;
    }
    *minKelvin = range.minKelvin;
    *maxKelvin = range.maxKelvin;
    return YES;
}

- (BOOL)setKelvin:(float)kelvin {
    BOOL ok = [_blueLight setCCT:kelvin commit:YES];
    return ok;
}

- (BOOL)setSchedule:(NSHSchedule)schedule {
    BOOL ok = [_blueLight setSchedule:&schedule];
    return ok;
}

- (BOOL)setMode:(int)mode {
    BOOL ok = [_blueLight setMode:mode];
    return ok;
}

// setEnabled:withOption: returns once the request is sent, so each attempt
// waits for the status to show it.
- (BOOL)forceOn:(NSString **)error {
    int override = -1;
    for (int attempt = 0; attempt < kForceAttempts; attempt++) {
        for (int request = 0; request < kForceRequests; request++) {
            BOOL sent = [_blueLight setEnabled:YES withOption:kForcedOnOption];
            if (!sent) {
                *error = @"corebrightnessd refused setEnabled:withOption:";
                return NO;
            }
        }
        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:kForceSettleSeconds];
        while (YES) {
            NSDictionary *status = [self status];
            override = intFrom(status, kOverrideKey);
            if (override == kOverrideForcedOn) {
                return YES;
            }
            NSTimeInterval remaining = deadline.timeIntervalSinceNow;
            if (remaining <= 0) {
                break;
            }
            [NSThread sleepForTimeInterval:kPollSeconds];
        }
    }
    *error = [NSString stringWithFormat:@"the override is %@ after %d attempts to force Night Shift on",
                                        overrideName(override), kForceAttempts];
    return NO;
}

@end

static NSString *timestamp(void) {
    NSISO8601DateFormatter *formatter = [[NSISO8601DateFormatter alloc] init];
    formatter.timeZone = [NSTimeZone localTimeZone];
    NSString *text = [formatter stringFromDate:[NSDate date]];
    return text;
}

static void printJSON(NSString *state, NSString *detail) {
    NSDictionary *result = @{@"state" : state, @"detail" : detail};
    NSData *data = [NSJSONSerialization dataWithJSONObject:result options:0 error:NULL];
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    printLine(stdout, text);
}

static BOOL parseKelvin(NSString *text, float *kelvin) {
    NSScanner *scanner = [NSScanner scannerWithString:text];
    int value = 0;
    BOOL scanned = [scanner scanInt:&value];
    if (!scanned || !scanner.atEnd) {
        return NO;
    }
    *kelvin = (float)value;
    return YES;
}

// checkKelvin validates the requested temperature against the range this Mac's
// daemon reports, which is 2700 K to 6000 K on current releases.
static NSString *checkKelvin(float kelvin, float minKelvin, float maxKelvin) {
    if (kelvin < minKelvin || kelvin > maxKelvin) {
        NSString *message = [NSString stringWithFormat:@"%.0f K is outside this Mac's Night Shift range, %.0f K to %.0f K",
                                                       kelvin, minKelvin, maxKelvin];
        return message;
    }
    return nil;
}

// waitingForDisplay says why the temperature was neither checked nor set: the
// first apply after a capable display is attached sets it.
static NSString *waitingForDisplay(float kelvin) {
    NSString *message = [NSString
        stringWithFormat:@"%.0f K waits for a display that supports Night Shift; the display daemon reports no colour temperature without one",
                         kelvin];
    return message;
}

// scheduleDriftFor lists how the mode and schedule differ from all day, or
// returns an empty array. The forced-on override is not part of it: the
// daemon drops it after every long display sleep, and hold restores it.
static NSArray<NSString *> *scheduleDriftFor(NSDictionary *status) {
    NSMutableArray<NSString *> *drift = [NSMutableArray array];
    int mode = intFrom(status, kModeKey);
    if (mode != kModeCustom) {
        [drift addObject:[NSString stringWithFormat:@"schedule mode %@, want custom", modeName(mode)]];
    }
    NSHSchedule schedule = scheduleFrom(status);
    if (!sameSchedule(schedule, kAllDay)) {
        [drift addObject:[NSString stringWithFormat:@"schedule %@, want %@", scheduleString(schedule),
                                                    scheduleString(kAllDay)]];
    }
    return drift;
}

static int commandStatus(NightShift *nightShift) {
    NSDictionary *status = [nightShift status];
    if (status == nil) {
        printLine(stderr, @"night-shift: corebrightnessd returned no Night Shift status");
        return kExitSoftware;
    }
    float kelvin = 0;
    BOOL readKelvin = [nightShift kelvin:&kelvin];
    float minKelvin = 0;
    float maxKelvin = 0;
    BOOL readRange = [nightShift rangeMin:&minKelvin max:&maxKelvin];
    NSString *kelvinText = readKelvin ? [NSString stringWithFormat:@"%.0f K", kelvin] : @"unreadable";
    NSString *temperatureText = [NSString stringWithFormat:@"%@ (range %.0f K to %.0f K)", kelvinText, minKelvin, maxKelvin];
    if (!readRange) {
        temperatureText = @"none: no display that supports Night Shift is attached";
    }
    NSHSchedule schedule = scheduleFrom(status);
    int mode = intFrom(status, kModeKey);
    int override = intFrom(status, kOverrideKey);
    printLine(stdout, [NSString stringWithFormat:@"supported    %@", nightShift.supported ? @"yes" : @"no"]);
    printLine(stdout, [NSString stringWithFormat:@"available    %@", intFrom(status, kAvailableKey) == 1 ? @"yes" : @"no"]);
    printLine(stdout, [NSString stringWithFormat:@"on now       %@", intFrom(status, kEnabledKey) == 1 ? @"yes" : @"no"]);
    printLine(stdout, [NSString stringWithFormat:@"temperature  %@", temperatureText]);
    printLine(stdout, [NSString stringWithFormat:@"mode         %@", modeName(mode)]);
    printLine(stdout, [NSString stringWithFormat:@"schedule     %@", scheduleString(schedule)]);
    printLine(stdout, [NSString stringWithFormat:@"override     %@", overrideName(override)]);
    return kExitOK;
}

static int commandCheck(NightShift *nightShift, float kelvin) {
    if (!nightShift.supported) {
        printJSON(@"ok", @"this Mac does not support Night Shift");
        return kExitOK;
    }
    float minKelvin = 0;
    float maxKelvin = 0;
    BOOL haveTemperature = [nightShift rangeMin:&minKelvin max:&maxKelvin];
    if (haveTemperature) {
        NSString *invalid = checkKelvin(kelvin, minKelvin, maxKelvin);
        if (invalid != nil) {
            printJSON(@"error", invalid);
            return kExitOK;
        }
    }
    NSDictionary *status = [nightShift status];
    if (status == nil) {
        printJSON(@"error", @"corebrightnessd returned no Night Shift status");
        return kExitOK;
    }
    NSMutableArray<NSString *> *drift = [NSMutableArray array];
    if (haveTemperature) {
        float current = 0;
        BOOL readKelvin = [nightShift kelvin:&current];
        if (!readKelvin) {
            printJSON(@"error", @"corebrightnessd reported a colour temperature range but no temperature");
            return kExitOK;
        }
        if (fabsf(current - kelvin) > kKelvinTolerance) {
            [drift addObject:[NSString stringWithFormat:@"temperature %.0f K, want %.0f K", current, kelvin]];
        }
    }
    NSArray<NSString *> *scheduleDrift = scheduleDriftFor(status);
    [drift addObjectsFromArray:scheduleDrift];
    if (drift.count > 0) {
        printJSON(@"drift", [drift componentsJoinedByString:@"; "]);
        return kExitOK;
    }
    if (!haveTemperature) {
        printJSON(@"pending", waitingForDisplay(kelvin));
        return kExitOK;
    }
    NSString *detail = [NSString stringWithFormat:@"on all day at %.0f K", kelvin];
    printJSON(@"ok", detail);
    return kExitOK;
}

// hold sets the all-day schedule, then forces Night Shift on. Changing the
// mode clears the override, so the override comes last. It asks even when the
// override already reads forced on, since the daemon may be about to drop it.
static BOOL hold(NightShift *nightShift, NSMutableArray<NSString *> *changes, NSString **error) {
    NSDictionary *status = [nightShift status];
    if (status == nil) {
        *error = @"corebrightnessd returned no Night Shift status";
        return NO;
    }
    NSHSchedule schedule = scheduleFrom(status);
    if (!sameSchedule(schedule, kAllDay)) {
        BOOL set = [nightShift setSchedule:kAllDay];
        if (!set) {
            *error = @"corebrightnessd refused the schedule";
            return NO;
        }
        [changes addObject:[NSString stringWithFormat:@"schedule %@ -> %@", scheduleString(schedule),
                                                      scheduleString(kAllDay)]];
    }
    int mode = intFrom(status, kModeKey);
    if (mode != kModeCustom) {
        BOOL set = [nightShift setMode:kModeCustom];
        if (!set) {
            *error = @"corebrightnessd refused the custom schedule mode";
            return NO;
        }
        [changes addObject:[NSString stringWithFormat:@"mode %@ -> custom", modeName(mode)]];
    }
    int override = intFrom([nightShift status], kOverrideKey);
    BOOL forced = [nightShift forceOn:error];
    if (!forced) {
        // With no display that supports Night Shift attached, as on a headless
        // Mac, there is nothing to hold on; the schedule applies once one is.
        BOOL available = intFrom([nightShift status], kAvailableKey) == 1;
        if (!available) {
            *error = nil;
            return YES;
        }
        return NO;
    }
    if (override != kOverrideForcedOn) {
        [changes addObject:[NSString stringWithFormat:@"override %@ -> forced on", overrideName(override)]];
    }
    return YES;
}

// recordPrevious writes the settings teardown puts back, each once, before
// apply first changes it: a later apply would record what an earlier one set.
// kelvin is nil while no display that supports Night Shift is attached; apply
// then leaves the temperature alone, and the first apply that can read it adds
// it to the record.
static BOOL recordPrevious(NightShift *nightShift, NSString *path, NSNumber *kelvin, NSString **error) {
    NSURL *url = [NSURL fileURLWithPath:path];
    NSFileManager *files = [NSFileManager defaultManager];
    BOOL exists = [files fileExistsAtPath:path];
    NSMutableDictionary *record = nil;
    if (exists) {
        NSError *readError = nil;
        NSDictionary *existing = [NSDictionary dictionaryWithContentsOfURL:url error:&readError];
        if (existing == nil) {
            *error = [NSString stringWithFormat:@"reading %@: %@", path, readError.localizedDescription];
            return NO;
        }
        BOOL hasKelvin = existing[kRecordKelvinKey] != nil;
        if (hasKelvin || kelvin == nil) {
            return YES;
        }
        record = [existing mutableCopy];
    } else {
        NSDictionary *status = [nightShift status];
        if (status == nil) {
            *error = @"corebrightnessd returned no Night Shift status to record";
            return NO;
        }
        NSString *directory = path.stringByDeletingLastPathComponent;
        NSError *createError = nil;
        BOOL created = [files createDirectoryAtPath:directory withIntermediateDirectories:YES attributes:nil error:&createError];
        if (!created) {
            *error = [NSString stringWithFormat:@"creating %@: %@", directory, createError.localizedDescription];
            return NO;
        }
        NSHSchedule schedule = scheduleFrom(status);
        record = [NSMutableDictionary dictionary];
        record[kModeKey] = @(intFrom(status, kModeKey));
        record[kScheduleKey] = scheduleDictionary(schedule);
    }
    if (kelvin != nil) {
        record[kRecordKelvinKey] = kelvin;
    }
    NSError *writeError = nil;
    BOOL written = [record writeToURL:url error:&writeError];
    if (!written) {
        *error = [NSString stringWithFormat:@"writing %@: %@", path, writeError.localizedDescription];
        return NO;
    }
    return YES;
}

static void printChanges(NSArray<NSString *> *changes, BOOL stamped) {
    for (NSString *change in changes) {
        NSString *line = change;
        if (stamped) {
            line = [NSString stringWithFormat:@"%@ %@", timestamp(), change];
        }
        printLine(stdout, line);
    }
}

static int commandApply(NightShift *nightShift, float kelvin, NSString *recordPath) {
    if (!nightShift.supported) {
        printLine(stdout, @"this Mac does not support Night Shift; nothing to do");
        return kExitOK;
    }
    float minKelvin = 0;
    float maxKelvin = 0;
    BOOL haveTemperature = [nightShift rangeMin:&minKelvin max:&maxKelvin];
    float current = 0;
    NSNumber *currentKelvin = nil;
    if (haveTemperature) {
        NSString *invalid = checkKelvin(kelvin, minKelvin, maxKelvin);
        if (invalid != nil) {
            printLine(stderr, [NSString stringWithFormat:@"night-shift: %@", invalid]);
            return kExitUsage;
        }
        BOOL readKelvin = [nightShift kelvin:&current];
        if (!readKelvin) {
            printLine(stderr, @"night-shift: corebrightnessd reported a colour temperature range but no temperature");
            return kExitSoftware;
        }
        currentKelvin = @(current);
    }
    NSString *error = nil;
    if (recordPath != nil) {
        BOOL recorded = recordPrevious(nightShift, recordPath, currentKelvin, &error);
        if (!recorded) {
            printLine(stderr, [NSString stringWithFormat:@"night-shift: %@", error]);
            return kExitSoftware;
        }
    }
    NSMutableArray<NSString *> *changes = [NSMutableArray array];
    if (haveTemperature && fabsf(current - kelvin) > kKelvinTolerance) {
        BOOL set = [nightShift setKelvin:kelvin];
        if (!set) {
            printLine(stderr, [NSString stringWithFormat:@"night-shift: corebrightnessd refused %.0f K", kelvin]);
            return kExitSoftware;
        }
        [changes addObject:[NSString stringWithFormat:@"temperature %.0f K -> %.0f K", current, kelvin]];
    }
    BOOL held = hold(nightShift, changes, &error);
    printChanges(changes, NO);
    if (!held) {
        printLine(stderr, [NSString stringWithFormat:@"night-shift: %@", error]);
        return kExitSoftware;
    }
    if (!haveTemperature) {
        printLine(stdout, waitingForDisplay(kelvin));
    }
    return kExitOK;
}

// The LaunchAgent's run: quiet unless something changed, so its log grows only
// when the daemon had dropped the override.
static int commandHold(NightShift *nightShift) {
    if (!nightShift.supported) {
        return kExitOK;
    }
    NSMutableArray<NSString *> *changes = [NSMutableArray array];
    NSString *error = nil;
    BOOL held = hold(nightShift, changes, &error);
    printChanges(changes, YES);
    if (!held) {
        printLine(stderr, [NSString stringWithFormat:@"%@ night-shift: %@", timestamp(), error]);
        return kExitSoftware;
    }
    return kExitOK;
}

// restore puts back a recorded temperature, schedule and mode, and drops the
// override. setMode: clears the override only when the mode changes, so a
// recorded custom mode is reached through off. A record has no temperature
// when no apply could read one, and so none ever set it. A recorded
// temperature waits for a display that supports Night Shift: restore puts back
// the rest and exits 75, so the teardown keeps the record and tries again.
static int commandRestore(NightShift *nightShift, NSString *path) {
    NSURL *url = [NSURL fileURLWithPath:path];
    NSError *readError = nil;
    NSDictionary *record = [NSDictionary dictionaryWithContentsOfURL:url error:&readError];
    if (record == nil) {
        printLine(stderr, [NSString stringWithFormat:@"night-shift: reading %@: %@", path, readError.localizedDescription]);
        return kExitFailed;
    }
    NSNumber *kelvinValue = record[kRecordKelvinKey];
    BOOL hasKelvin = kelvinValue != nil;
    BOOL validKelvin = !hasKelvin || [kelvinValue isKindOfClass:[NSNumber class]];
    int mode = intFrom(record, kModeKey);
    NSHSchedule schedule = scheduleFrom(record);
    if (!validKelvin || mode < 0 || !validSchedule(schedule)) {
        printLine(stderr, [NSString stringWithFormat:@"night-shift: %@ is not a night-shift record", path]);
        return kExitFailed;
    }
    if (!nightShift.supported) {
        return kExitOK;
    }
    NSDictionary *status = [nightShift status];
    if (status == nil) {
        printLine(stderr, @"night-shift: corebrightnessd returned no Night Shift status");
        return kExitSoftware;
    }
    float minKelvin = 0;
    float maxKelvin = 0;
    BOOL haveTemperature = [nightShift rangeMin:&minKelvin max:&maxKelvin];
    BOOL kelvinWaits = hasKelvin && !haveTemperature;
    BOOL kelvinSet = YES;
    if (hasKelvin && haveTemperature) {
        kelvinSet = [nightShift setKelvin:kelvinValue.floatValue];
    }
    BOOL scheduleSet = [nightShift setSchedule:schedule];
    BOOL modeSet = YES;
    int current = intFrom(status, kModeKey);
    if (current == mode) {
        int detour = mode == kModeOff ? kModeCustom : kModeOff;
        modeSet = [nightShift setMode:detour];
    }
    modeSet = modeSet && [nightShift setMode:mode];
    if (!kelvinSet || !scheduleSet || !modeSet) {
        printLine(stderr, @"night-shift: corebrightnessd refused part of the recorded settings");
        return kExitSoftware;
    }
    NSString *restored = [NSString stringWithFormat:@"schedule %@, mode %@", scheduleString(schedule), modeName(mode)];
    if (kelvinWaits) {
        printLine(stderr, [NSString stringWithFormat:@"night-shift: restored %@; the recorded %.0f K waits for a display that supports Night Shift, so %@ stays for the next try",
                                                     restored, kelvinValue.floatValue, path]);
        return kExitTempFail;
    }
    if (hasKelvin) {
        restored = [NSString stringWithFormat:@"%.0f K, %@", kelvinValue.floatValue, restored];
    }
    printLine(stdout, [NSString stringWithFormat:@"restored %@", restored]);
    return kExitOK;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        NSMutableArray<NSString *> *args = [NSMutableArray array];
        for (int i = 1; i < argc; i++) {
            [args addObject:@(argv[i])];
        }
        if (args.count == 0) {
            fputs(kUsage.UTF8String, stderr);
            return kExitUsage;
        }
        NSString *command = args[0];
        [args removeObjectAtIndex:0];

        BOOL haveKelvin = NO;
        float kelvin = 0;
        NSString *recordPath = nil;
        NSMutableArray<NSString *> *operands = [NSMutableArray array];
        for (NSUInteger i = 0; i < args.count; i++) {
            NSString *arg = args[i];
            BOOL hasValue = i + 1 < args.count;
            if ([arg isEqualToString:@"--kelvin"] && hasValue) {
                i++;
                haveKelvin = parseKelvin(args[i], &kelvin);
                if (!haveKelvin) {
                    printLine(stderr, [NSString stringWithFormat:@"night-shift: --kelvin takes whole kelvin, not %@", args[i]]);
                    return kExitUsage;
                }
                continue;
            }
            if ([arg isEqualToString:@"--record"] && hasValue) {
                i++;
                recordPath = args[i];
                continue;
            }
            [operands addObject:arg];
        }

        BOOL known = [@[ @"status", @"check", @"apply", @"hold", @"restore" ] containsObject:command];
        BOOL needsKelvin = [command isEqualToString:@"check"] || [command isEqualToString:@"apply"];
        BOOL takesRecord = [command isEqualToString:@"apply"];
        NSUInteger wantOperands = [command isEqualToString:@"restore"] ? 1 : 0;
        BOOL valid = known && haveKelvin == needsKelvin && (recordPath == nil || takesRecord) &&
                     operands.count == wantOperands;
        if (!valid) {
            fputs(kUsage.UTF8String, stderr);
            return kExitUsage;
        }

        NSString *error = nil;
        NightShift *nightShift = [[NightShift alloc] initWithError:&error];
        if (nightShift == nil) {
            if ([command isEqualToString:@"check"]) {
                printJSON(@"error", error);
                return kExitOK;
            }
            printLine(stderr, [NSString stringWithFormat:@"night-shift: %@", error]);
            return kExitUnavailable;
        }

        if ([command isEqualToString:@"status"]) {
            return commandStatus(nightShift);
        }
        if ([command isEqualToString:@"check"]) {
            return commandCheck(nightShift, kelvin);
        }
        if ([command isEqualToString:@"apply"]) {
            return commandApply(nightShift, kelvin, recordPath);
        }
        if ([command isEqualToString:@"hold"]) {
            return commandHold(nightShift);
        }
        return commandRestore(nightShift, operands[0]);
    }
}
