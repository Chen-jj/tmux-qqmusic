// MIT licensed. Public Mach counters, shared with the resident native helper.
#import <Foundation/Foundation.h>
#import <mach/mach.h>
#import <mach/mach_host.h>
#import <IOKit/ps/IOPowerSources.h>
#import <IOKit/ps/IOPSKeys.h>
#include <sys/sysctl.h>

NSDictionary *qqmusic_system_metrics(void) {
    static uint32_t previous[CPU_STATE_MAX];
    static BOOL sampled = NO;
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    mach_port_t host = mach_host_self();
    host_cpu_load_info_data_t cpu;
    mach_msg_type_number_t count = HOST_CPU_LOAD_INFO_COUNT;
    if (host_statistics(host, HOST_CPU_LOAD_INFO, (host_info_t)&cpu, &count) == KERN_SUCCESS) {
        uint64_t total = 0, idle = 0;
        for (unsigned i = 0; i < CPU_STATE_MAX; i++) {
            uint32_t delta = cpu.cpu_ticks[i] - previous[i];
            total += delta;
            if (i == CPU_STATE_IDLE) idle = delta;
            previous[i] = cpu.cpu_ticks[i];
        }
        if (sampled && total) result[@"cpu_percent"] = @(100.0 * (total-idle)/total);
        sampled = YES;
    }
    vm_statistics64_data_t vm;
    count = HOST_VM_INFO64_COUNT;
    uint64_t memory = 0;
    size_t size = sizeof memory;
    vm_size_t page = 0;
    if (host_statistics64(host, HOST_VM_INFO64, (host_info64_t)&vm, &count) == KERN_SUCCESS &&
        host_page_size(host, &page) == KERN_SUCCESS &&
        sysctlbyname("hw.memsize", &memory, &size, NULL, 0) == 0) {
        uint64_t unused = ((uint64_t)vm.free_count + vm.speculative_count) * page;
        result[@"memory_used_bytes"] = @(memory - MIN(memory, unused));
    }
    mach_port_deallocate(mach_task_self(), host);
    id sources=CFBridgingRelease(IOPSCopyPowerSourcesInfo());
    NSArray *list=sources?CFBridgingRelease(IOPSCopyPowerSourcesList((__bridge CFTypeRef)sources)):nil;
    for(id source in list) {
        NSDictionary *description=(__bridge NSDictionary *)IOPSGetPowerSourceDescription(
            (__bridge CFTypeRef)sources,(__bridge CFTypeRef)source);
        NSNumber *current=description[@kIOPSCurrentCapacityKey],*maximum=description[@kIOPSMaxCapacityKey];
        if(current && maximum.doubleValue>0) {
            result[@"battery_percent"]=@(100.0*current.doubleValue/maximum.doubleValue);
            break;
        }
    }
    return result;
}
