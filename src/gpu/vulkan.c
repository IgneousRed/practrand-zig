// Vulkan service and independent FPF lease own separate scratch and commands.
// Queue submission is synchronized briefly; neither owner holds that lock while waiting.
#define _POSIX_C_SOURCE 200809L
#include <vulkan/vulkan.h>
#include <stdint.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "classification.h"
#include "counts.h"
#include "fpf.h"

typedef struct {
    VkBuffer buffer;
    VkDeviceMemory memory;
    void *mapped;
    VkMemoryPropertyFlags flags;
} Allocation;
typedef struct {
    Allocation host, local;
} Buffer;
// Each kernel binds two storage buffers through the same pipeline layout.
enum {
    program_bindings = 2,
    mod3_bins = 19683u,
    dc7_bins = 2u * 262144u,
    dc7_lookup_bytes = 256u * sizeof(uint32_t),
};
typedef struct {
    uint32_t bytes, layers, tile, odd, mask, result_offset;
    uint32_t initial[9], warmup[9];
    uint32_t group_end[8]; // The final level consumes the rest of the dispatch.
} CountParameters;
_Static_assert(sizeof(CountParameters) == 128, "count shader parameter layout");
enum ProgramId { classification_program, counts_program, fpf_program, program_count };
typedef struct {
    VkDescriptorSetLayout set_layout;
    VkPipelineLayout layout;
    VkDescriptorPool pool;
    VkDescriptorSet sets[program_count];
    VkPipeline pipelines[program_count];
} Programs;
typedef struct {
    VkCommandPool pool;
    VkCommandBuffer buffer;
    VkFence fence;
} Commands;
typedef struct {
    Buffer buffers[2]; // input with prior tail, histogram readback
    Commands commands;
} FpfContext;
typedef struct {
    VkInstance instance;
    VkPhysicalDevice physical;
    VkDevice device;
    Programs programs;
    VkQueue queue, fpf_queue;
    uint32_t queue_family, max_groups_x, count_tile;
    pthread_mutex_t queue_mutex, fpf_mutex;
    VkBool32 queue_mutex_ready, fpf_mutex_ready;
    FpfContext fpf;
    size_t fpf_capacity;
    Buffer upload, classification_io;
    Commands commands;
    size_t capacity;
    Buffer count_readback;
    uint32_t supports_counts;
} Context;

#define CHECK(call) do { VkResult status_ = (call); if (status_ != VK_SUCCESS) { snprintf(error, error_size, "%s: VkResult %d", #call, status_); return -1; } } while (0)

static void release_allocation(VkDevice device, Allocation *b) {
    if (b->mapped) vkUnmapMemory(device, b->memory);
    if (b->buffer) vkDestroyBuffer(device, b->buffer, NULL);
    if (b->memory) vkFreeMemory(device, b->memory, NULL);
}

// On failure, the owner releases any handles already stored in the zeroed buffer.
static int allocate_buffer(Context *t, Allocation *b, VkDeviceSize bytes, VkBool32 mapped, char *error, size_t error_size) {
    VkBufferCreateInfo info = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = bytes,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
    CHECK(vkCreateBuffer(t->device, &info, NULL, &b->buffer));
    VkMemoryRequirements requirements;
    vkGetBufferMemoryRequirements(t->device, b->buffer, &requirements);
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(t->physical, &properties);
    uint32_t type = UINT32_MAX;
    for (unsigned pass = 0; pass < 2 && type == UINT32_MAX; ++pass) {
        VkMemoryPropertyFlags wanted = mapped ? VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | (pass == 0 ? VK_MEMORY_PROPERTY_HOST_COHERENT_BIT : 0)
                                             : (pass == 0 ? VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT : 0);
        for (uint32_t i = 0; i < properties.memoryTypeCount; ++i)
            if ((requirements.memoryTypeBits & (1u << i)) && (properties.memoryTypes[i].propertyFlags & wanted) == wanted) { type = i; break; }
    }
    if (type == UINT32_MAX) { snprintf(error, error_size, "no suitable Vulkan buffer memory"); return -1; }
    b->flags = properties.memoryTypes[type].propertyFlags;
    VkMemoryAllocateInfo allocation = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = requirements.size, .memoryTypeIndex = type};
    CHECK(vkAllocateMemory(t->device, &allocation, NULL, &b->memory));
    CHECK(vkBindBufferMemory(t->device, b->buffer, b->memory, 0));
    if (mapped) CHECK(vkMapMemory(t->device, b->memory, 0, VK_WHOLE_SIZE, 0, &b->mapped));
    return 0;
}

static void destroy_buffer(VkDevice device, Buffer *b) {
    release_allocation(device, &b->local);
    release_allocation(device, &b->host);
}
static VkBuffer storage(const Buffer *b) {
    return b->local.buffer ? b->local.buffer : b->host.buffer;
}
static int create_storage(Context *t, Buffer *b, VkDeviceSize bytes, VkDescriptorBufferInfo *info,
    char *error, size_t error_size) {
    if (allocate_buffer(t, &b->host, bytes, VK_TRUE, error, error_size)) return -1;
    // Bind unified memory directly. Stage transfers only for separate heaps.
    if (!(b->host.flags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) &&
        allocate_buffer(t, &b->local, bytes, VK_FALSE, error, error_size)) return -1;
    if (info) *info = (VkDescriptorBufferInfo){.buffer = storage(b), .range = bytes};
    return 0;
}
static void memory_barrier(VkCommandBuffer command, VkPipelineStageFlags from_stage, VkAccessFlags from_access,
    VkPipelineStageFlags to_stage, VkAccessFlags to_access) {
    const VkMemoryBarrier barrier = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = from_access, .dstAccessMask = to_access};
    vkCmdPipelineBarrier(command, from_stage, to_stage, 0, 1, &barrier, 0, NULL, 0, NULL);
}
static int upload(Context *t, VkCommandBuffer command, const Buffer *b, VkDeviceSize bytes, char *error, size_t error_size) {
    const VkMappedMemoryRange range = {.sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, .memory = b->host.memory, .size = VK_WHOLE_SIZE};
    if (!(b->host.flags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) CHECK(vkFlushMappedMemoryRanges(t->device, 1, &range));
    // Queue submission makes prior coherent or flushed host writes available.
    if (b->local.buffer && bytes) {
        const VkBufferCopy copy = {.size = bytes};
        vkCmdCopyBuffer(command, b->host.buffer, b->local.buffer, 1, &copy);
    }
    return 0;
}
static void transfers_to_compute(VkCommandBuffer command) {
    memory_barrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT,
        VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);
}

static void destroy_program(Context *t, enum ProgramId id) {
    vkDestroyPipeline(t->device, t->programs.pipelines[id], NULL);
    t->programs.pipelines[id] = VK_NULL_HANDLE;
}

// Allocate the three sets before either service starts. Each owner updates
// only its own set; the shared descriptor pool is never mutated concurrently.
static int create_program_layout(Context *t, char *error, size_t error_size) {
    Programs *p = &t->programs;
    VkDescriptorSetLayoutBinding bindings[program_bindings];
    for (uint32_t i = 0; i < program_bindings; ++i) bindings[i] = (VkDescriptorSetLayoutBinding){
        .binding = i, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayoutCreateInfo set_layout = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = program_bindings, .pBindings = bindings};
    CHECK(vkCreateDescriptorSetLayout(t->device, &set_layout, NULL, &p->set_layout));
    VkPushConstantRange push = {.stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .size = sizeof(CountParameters)};
    VkPipelineLayoutCreateInfo layout = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1, .pSetLayouts = &p->set_layout, .pushConstantRangeCount = 1, .pPushConstantRanges = &push};
    CHECK(vkCreatePipelineLayout(t->device, &layout, NULL, &p->layout));
    VkDescriptorPoolSize pool_size = {.type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = program_bindings * program_count};
    VkDescriptorPoolCreateInfo pool = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = program_count, .poolSizeCount = 1, .pPoolSizes = &pool_size};
    CHECK(vkCreateDescriptorPool(t->device, &pool, NULL, &p->pool));
    VkDescriptorSetLayout layouts[program_count];
    for (unsigned i = 0; i < program_count; ++i) layouts[i] = p->set_layout;
    VkDescriptorSetAllocateInfo set = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = p->pool, .descriptorSetCount = program_count, .pSetLayouts = layouts};
    CHECK(vkAllocateDescriptorSets(t->device, &set, p->sets));
    return 0;
}

static int create_program(Context *t, enum ProgramId id,
    const VkDescriptorBufferInfo infos[program_bindings], char *error, size_t error_size) {
    static const struct { const uint32_t *code; size_t bytes; } shaders[program_count] = {
        [classification_program] = {classification_spv, sizeof(classification_spv)},
        [counts_program] = {counts_spv, sizeof(counts_spv)},
        [fpf_program] = {fpf_spv, sizeof(fpf_spv)},
    };
    VkShaderModule module;
    VkShaderModuleCreateInfo shader = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = shaders[id].bytes, .pCode = shaders[id].code};
    CHECK(vkCreateShaderModule(t->device, &shader, NULL, &module));
    VkComputePipelineCreateInfo pipeline = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .layout = t->programs.layout,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT,
            .module = module, .pName = "main"}};
    VkResult status = vkCreateComputePipelines(t->device, VK_NULL_HANDLE, 1, &pipeline, NULL, &t->programs.pipelines[id]);
    vkDestroyShaderModule(t->device, module, NULL);
    if (status != VK_SUCCESS) {
        snprintf(error, error_size, "vkCreateComputePipelines: VkResult %d", status);
        return -1;
    }
    VkWriteDescriptorSet writes[program_bindings];
    for (uint32_t i = 0; i < program_bindings; ++i) writes[i] = (VkWriteDescriptorSet){
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = t->programs.sets[id], .dstBinding = i,
        .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &infos[i]};
    vkUpdateDescriptorSets(t->device, program_bindings, writes, 0, NULL);
    return 0;
}

static void bind_program(Context *t, VkCommandBuffer command, enum ProgramId id) {
    vkCmdBindPipeline(command, VK_PIPELINE_BIND_POINT_COMPUTE, t->programs.pipelines[id]);
    vkCmdBindDescriptorSets(command, VK_PIPELINE_BIND_POINT_COMPUTE, t->programs.layout, 0, 1, &t->programs.sets[id], 0, NULL);
}

static void destroy_counts(Context *t);
static void destroy_fpf(Context *t);
static VkResult queue_submit(Context *t, VkQueue queue, const VkSubmitInfo *submit, VkFence fence) {
    pthread_mutex_lock(&t->queue_mutex);
    const VkResult result = vkQueueSubmit(queue, 1, submit, fence);
    pthread_mutex_unlock(&t->queue_mutex);
    return result;
}
static void destroy_commands(VkDevice device, Commands *c) {
    if (c->fence) vkDestroyFence(device, c->fence, NULL);
    if (c->pool) vkDestroyCommandPool(device, c->pool, NULL);
}
static int create_commands(Context *t, Commands *c, char *error, size_t error_size) {
    VkCommandPoolCreateInfo pool = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = t->queue_family};
    CHECK(vkCreateCommandPool(t->device, &pool, NULL, &c->pool));
    VkCommandBufferAllocateInfo buffer = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = c->pool, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    CHECK(vkAllocateCommandBuffers(t->device, &buffer, &c->buffer));
    VkFenceCreateInfo fence = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(vkCreateFence(t->device, &fence, NULL, &c->fence));
    return 0;
}
static int begin_commands(Context *t, Commands *c, char *error, size_t error_size) {
    CHECK(vkResetCommandPool(t->device, c->pool, 0));
    CHECK(vkResetFences(t->device, 1, &c->fence));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    CHECK(vkBeginCommandBuffer(c->buffer, &begin));
    return 0;
}
static int finish_commands(Context *t, Commands *c, VkQueue queue, const Buffer *output, VkDeviceSize bytes,
    char *error, size_t error_size) {
    const VkPipelineStageFlags writers = VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_TRANSFER_BIT;
    const VkAccessFlags writes = VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_TRANSFER_WRITE_BIT;
    if (output->local.buffer && bytes) {
        memory_barrier(c->buffer, writers, writes, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
        const VkBufferCopy copy = {.size = bytes};
        vkCmdCopyBuffer(c->buffer, output->local.buffer, output->host.buffer, 1, &copy);
    }
    memory_barrier(c->buffer, writers, writes, VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_HOST_READ_BIT);
    CHECK(vkEndCommandBuffer(c->buffer));
    VkSubmitInfo submit = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1, .pCommandBuffers = &c->buffer};
    CHECK(queue_submit(t, queue, &submit, c->fence));
    CHECK(vkWaitForFences(t->device, 1, &c->fence, VK_TRUE, UINT64_MAX));
    const VkMappedMemoryRange range = {.sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, .memory = output->host.memory, .size = VK_WHOLE_SIZE};
    if (!(output->host.flags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) CHECK(vkInvalidateMappedMemoryRanges(t->device, 1, &range));
    return 0;
}
static uint32_t count_supported(Context *t, const VkPhysicalDeviceProperties *properties);
uint32_t pr_gpu_api_version(void) { return 11; }
void pr_gpu_destroy(void *raw) {
    Context *t = raw;
    if (!t) return;
    if (t->device) {
        (void)vkDeviceWaitIdle(t->device);
        destroy_counts(t);
        destroy_fpf(t);
        destroy_commands(t->device, &t->commands);
        destroy_program(t, classification_program);
        destroy_buffer(t->device, &t->classification_io);
        destroy_buffer(t->device, &t->upload);
        vkDestroyDescriptorPool(t->device, t->programs.pool, NULL);
        vkDestroyPipelineLayout(t->device, t->programs.layout, NULL);
        vkDestroyDescriptorSetLayout(t->device, t->programs.set_layout, NULL);
        vkDestroyDevice(t->device, NULL);
    }
    if (t->instance) vkDestroyInstance(t->instance, NULL);
    if (t->fpf_mutex_ready) pthread_mutex_destroy(&t->fpf_mutex);
    if (t->queue_mutex_ready) pthread_mutex_destroy(&t->queue_mutex);
    free(t);
}

static uint32_t compute_family(VkPhysicalDevice device, uint32_t *queues) {
    uint32_t count = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(device, &count, NULL);
    VkQueueFamilyProperties *families = calloc(count, sizeof(*families));
    if (!families) return UINT32_MAX;
    vkGetPhysicalDeviceQueueFamilyProperties(device, &count, families);
    uint32_t result = UINT32_MAX;
    for (uint32_t i = 0; i < count; ++i) if (families[i].queueCount && (families[i].queueFlags & VK_QUEUE_COMPUTE_BIT)) { result = i; *queues = families[i].queueCount; break; }
    free(families);
    return result;
}

// Portability drivers need explicit instance enumeration and device enablement.
// Query these extensions instead of assuming every Mac driver advertises them.
static VkResult has_extension(VkPhysicalDevice physical, const char *name, VkBool32 *present) {
    uint32_t count = 0;
    *present = VK_FALSE;
    VkResult result = physical ? vkEnumerateDeviceExtensionProperties(physical, NULL, &count, NULL)
                               : vkEnumerateInstanceExtensionProperties(NULL, &count, NULL);
    if (result != VK_SUCCESS || count == 0) return result;
    VkExtensionProperties *items = calloc(count, sizeof(*items));
    if (!items) return VK_ERROR_OUT_OF_HOST_MEMORY;
    result = physical ? vkEnumerateDeviceExtensionProperties(physical, NULL, &count, items)
                      : vkEnumerateInstanceExtensionProperties(NULL, &count, items);
    if (result == VK_SUCCESS) for (uint32_t i = 0; i < count; ++i)
        if (strcmp(items[i].extensionName, name) == 0) { *present = VK_TRUE; break; }
    free(items);
    return result;
}

static int create_context(Context *t, size_t capacity, char *name, size_t name_size, char *error, size_t error_size) {
    if (pthread_mutex_init(&t->queue_mutex, NULL)) { snprintf(error, error_size, "Vulkan queue mutex initialization failed"); return -1; }
    t->queue_mutex_ready = VK_TRUE;
    if (pthread_mutex_init(&t->fpf_mutex, NULL)) { snprintf(error, error_size, "Vulkan FPF mutex initialization failed"); return -1; }
    t->fpf_mutex_ready = VK_TRUE;
    VkApplicationInfo application = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "practrand-zig", .apiVersion = VK_API_VERSION_1_1};
    VkInstanceCreateInfo instance = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &application};
    VkBool32 portability = VK_FALSE;
    const char *enumeration = VK_KHR_PORTABILITY_ENUMERATION_EXTENSION_NAME;
    CHECK(has_extension(VK_NULL_HANDLE, enumeration, &portability));
    if (portability) {
        instance.flags = VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR;
        instance.enabledExtensionCount = 1;
        instance.ppEnabledExtensionNames = &enumeration;
    }
    CHECK(vkCreateInstance(&instance, NULL, &t->instance));
    uint32_t count = 0;
    CHECK(vkEnumeratePhysicalDevices(t->instance, &count, NULL));
    if (!count) { snprintf(error, error_size, "no Vulkan GPU; check the loader/driver environment"); return -1; }
    VkPhysicalDevice *devices = calloc(count, sizeof(*devices));
    if (!devices) { snprintf(error, error_size, "Vulkan device-list allocation failed"); return -1; }
    VkResult enumerated = vkEnumeratePhysicalDevices(t->instance, &count, devices);
    if (enumerated != VK_SUCCESS) { free(devices); snprintf(error, error_size, "Vulkan device enumeration failed: %d", enumerated); return -1; }
    uint32_t family = UINT32_MAX, available_queues = 1;
    int best = -1;
    VkPhysicalDeviceProperties properties = {0};
    for (uint32_t i = 0; i < count; ++i) {
        VkPhysicalDeviceProperties p;
        vkGetPhysicalDeviceProperties(devices[i], &p);
        if (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU) continue;
        uint32_t queues = 0;
        uint32_t f = compute_family(devices[i], &queues);
        if (f == UINT32_MAX || p.apiVersion < VK_API_VERSION_1_1 || p.limits.maxStorageBufferRange < capacity) continue;
        int rank = p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ? 2 : 1;
        if (rank > best) { t->physical = devices[i]; family = f; available_queues = queues; properties = p; best = rank; }
    }
    free(devices);
    if (best < 0) { snprintf(error, error_size, "no hardware Vulkan 1.1 compute device with sufficient storage buffers"); return -1; }
    snprintf(name, name_size, "Vulkan %s", properties.deviceName);
    const float priority[2] = {1, 1};
    const uint32_t queue_count = available_queues > 1 ? 2 : 1;
    VkDeviceQueueCreateInfo queue = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = family, .queueCount = queue_count, .pQueuePriorities = priority};
    VkDeviceCreateInfo device = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue};
    const char *subset = "VK_KHR_portability_subset";
    CHECK(has_extension(t->physical, subset, &portability));
    if (portability) { device.enabledExtensionCount = 1; device.ppEnabledExtensionNames = &subset; }
    CHECK(vkCreateDevice(t->physical, &device, NULL, &t->device));
    vkGetDeviceQueue(t->device, family, 0, &t->queue);
    vkGetDeviceQueue(t->device, family, queue_count - 1, &t->fpf_queue);
    t->queue_family = family;
    t->max_groups_x = properties.limits.maxComputeWorkGroupCount[0];
    VkPhysicalDeviceSubgroupProperties subgroup = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_PROPERTIES};
    VkPhysicalDeviceProperties2 details = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &subgroup};
    vkGetPhysicalDeviceProperties2(t->physical, &details);
    // Use the device's native execution width, bounded to the counter kernel's tile range.
    const uint32_t half_group = subgroup.subgroupSize / 2;
    t->count_tile = half_group < 8 ? 8 : half_group > 128 ? 128 : half_group;
    t->fpf_capacity = capacity < (32u << 20) ? capacity * 2 : (64u << 20);
    if (create_storage(t, &t->upload, capacity + dc7_lookup_bytes, NULL, error, error_size)) return -1;
    if (create_program_layout(t, error, error_size)) return -1;
    if (create_commands(t, &t->commands, error, error_size)) return -1;
    t->capacity = capacity;
    t->supports_counts = count_supported(t, &properties);
    return 0;
}
void *pr_gpu_create(size_t capacity, char *name, size_t name_size, char *error, size_t error_size) {
    Context *t = calloc(1, sizeof(*t));
    if (!t) { snprintf(error, error_size, "Vulkan context allocation failed"); return NULL; }
    if (create_context(t, capacity, name, name_size, error, error_size)) {
        pr_gpu_destroy(t);
        return NULL;
    }
    return t;
}

int pr_gpu_classify(void *raw, const uint8_t *input, size_t bytes, const uint32_t *ties, uint8_t *output, char *error, size_t error_size) {
    Context *t = raw;
    // FPF-capable Expanded runs keep C8 on the CPU. Only callers that
    // actually classify need this buffer and pipeline.
    if (!t->programs.pipelines[classification_program]) {
        const VkDeviceSize size = (t->capacity / 16 + 3) / 4 * sizeof(uint32_t);
        VkDescriptorBufferInfo infos[2] = {{.buffer = storage(&t->upload), .range = t->capacity}};
        if (create_storage(t, &t->classification_io, size, &infos[1], error, error_size) ||
            create_program(t, classification_program, infos, error, error_size)) {
            destroy_program(t, classification_program);
            destroy_buffer(t->device, &t->classification_io);
            t->classification_io = (Buffer){0};
            return -1;
        }
    }
    memcpy(t->upload.host.mapped, input, bytes);
    // The ABI supplies 16 useful tie bits per 32 input bytes. Pack two
    // such words per invocation; the last half-word can stand alone.
    const size_t pairs = bytes / 32;
    uint32_t *packed = t->classification_io.host.mapped;
    for (size_t i = 0; i < pairs / 2; ++i)
        packed[i] = (ties[2 * i] & 65535u) | (ties[2 * i + 1] << 16);
    if (pairs & 1) packed[pairs / 2] = ties[pairs - 1] & 65535u;
    const VkDeviceSize packed_bytes = ((pairs + 1) / 2) * sizeof(uint32_t);
    if (begin_commands(t, &t->commands, error, error_size)) return -1;
    if (upload(t, t->commands.buffer, &t->upload, bytes, error, error_size) ||
        upload(t, t->commands.buffer, &t->classification_io, packed_bytes, error, error_size)) return -1;
    transfers_to_compute(t->commands.buffer);
    bind_program(t, t->commands.buffer, classification_program);
    const uint32_t outputs = (uint32_t)(bytes / 16);
    vkCmdPushConstants(t->commands.buffer, t->programs.layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(outputs), &outputs);
    vkCmdDispatch(t->commands.buffer, (outputs + 255u) / 256u, 1, 1);
    if (finish_commands(t, &t->commands, t->queue, &t->classification_io, packed_bytes, error, error_size)) return -1;
    memcpy(output, t->classification_io.host.mapped, bytes / 16);
    return 0;
}

static void destroy_counts(Context *t) {
    destroy_program(t, counts_program);
    destroy_buffer(t->device, &t->count_readback);
    t->count_readback = (Buffer){0};
}

// The ABI appends one word for each pair of upper-level trits.
static size_t mod3_result_words(size_t bytes, uint32_t layers) {
    return layers * mod3_bins + (bytes >> (layers + 1u));
}
static VkDeviceSize count_readback_bytes(size_t capacity) {
    return (mod3_result_words(capacity, 9) + dc7_bins) * sizeof(uint32_t);
}
static int create_counts(Context *t, char *error, size_t error_size) {
    const VkDeviceSize bytes = count_readback_bytes(t->capacity);
    VkDescriptorBufferInfo infos[2] = {{.buffer = storage(&t->upload), .range = t->capacity + dc7_lookup_bytes}};
    if (create_storage(t, &t->count_readback, bytes, &infos[1], error, error_size)) return -1;
    return create_program(t, counts_program, infos, error, error_size);
}

// Balance large batches within the caller's X limit. Counters retain their
// portable 65535 cap; FPF retains the device limit. Bounded capacities fit Y.
static void dispatch_groups(VkCommandBuffer command, uint32_t groups, uint32_t max_x) {
    const uint32_t rows = 1u + (groups - 1u) / max_x;
    const uint32_t columns = 1u + (groups - 1u) / rows;
    vkCmdDispatch(command, columns, rows, 1);
}
static int prepare_count(Context *t, const uint8_t *input, size_t bytes,
    const uint32_t *lookup, char *error, size_t error_size) {
    if (!bytes || bytes > t->capacity || bytes % 1024) { snprintf(error, error_size, "invalid counter input"); return -1; }
    if (!t->supports_counts) { snprintf(error, error_size, "counter capabilities unavailable"); return -1; }
    if (!t->programs.pipelines[counts_program] && create_counts(t, error, error_size)) { destroy_counts(t); return -1; }
    // C8 and counters use one ordered service. Append the DC7 lookup after
    // this upload so a short input uses the same descriptor and flush.
    Buffer *upload = &t->upload;
    memcpy(upload->host.mapped, input, bytes);
    if (lookup) memcpy((uint8_t *)upload->host.mapped + bytes, lookup, dc7_lookup_bytes);
    return 0;
}
static int begin_count(Context *t, size_t bytes, uint32_t clear_words, char *error, size_t error_size) {
    if (begin_commands(t, &t->commands, error, error_size)) return -1;
    VkCommandBuffer command = t->commands.buffer;
    if (upload(t, command, &t->upload, bytes, error, error_size)) return -1;
    vkCmdFillBuffer(command, storage(&t->count_readback), 0, (VkDeviceSize)clear_words * sizeof(uint32_t), 0);
    transfers_to_compute(command);
    bind_program(t, command, counts_program);
    return 0;
}
static void record_count(Context *t, CountParameters p, const uint32_t *initial, const uint32_t *warmup) {
    uint32_t groups = 0;
    for (uint32_t level = 0; level < p.layers; ++level) {
        p.initial[level] = initial[level];
        p.warmup[level] = warmup[level];
        const uint32_t samples = p.bytes >> level;
        const uint32_t tiles = (samples + p.tile - 1u) / p.tile;
        groups += (tiles + 63u) / 64u;
        if (level + 1 < p.layers) p.group_end[level] = groups;
    }
    vkCmdPushConstants(t->commands.buffer, t->programs.layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(p), &p);
    dispatch_groups(t->commands.buffer, groups, 65535u);
}
static int count(void *raw, uint32_t kind, const uint8_t *input, size_t bytes,
    const uint32_t *initial, const uint32_t *warmup, uint32_t odd, uint32_t mask,
    const uint32_t *lookup, const uint32_t **output, char *error, size_t error_size,
    uint32_t mod3_layers) {
    Context *t = raw;
    if (kind != 0 && kind != 2) { snprintf(error, error_size, "invalid counter kind"); return -1; }
    if (prepare_count(t, input, bytes, kind == 2 ? lookup : NULL, error, error_size)) return -1;
    const uint32_t bins = kind == 0 ? mod3_bins : dc7_bins;
    // Keep the legacy six-level Mod3 tile: narrower tiles can slow structured inputs.
    const uint32_t mod3_tile = mod3_layers == 6 ? 64u : t->count_tile;
    CountParameters p = {.bytes = (uint32_t)bytes, .odd = odd, .mask = mask,
        .layers = kind == 0 ? mod3_layers : 1,
        .tile = kind == 2 ? 2 * t->count_tile : mod3_tile};
    if (begin_count(t, bytes + (kind ? dc7_lookup_bytes : 0), bins * p.layers, error, error_size)) return -1;
    record_count(t, p, initial, warmup);
    const VkDeviceSize words = kind == 0 ? mod3_result_words(bytes, p.layers) : dc7_bins;
    if (finish_commands(t, &t->commands, t->queue, &t->count_readback, words * sizeof(uint32_t), error, error_size)) return -1;
    *output = t->count_readback.host.mapped;
    return 0;
}

typedef struct {
    uint32_t initial[9], warmup[9];
    uint32_t dc_initial, dc_warmup, dc_odd, dc_mask;
} CountPairParameters;
_Static_assert(sizeof(CountPairParameters) == 88, "paired counter ABI layout");
// Optional nine-level pair. Both results borrow one readback allocation until
// the next counter/classification call; the service owns input for the whole call.
int pr_gpu_count_pair_v1(void *raw, const uint8_t *input, size_t bytes,
    const CountPairParameters *parameters, const uint32_t *lookup,
    const uint32_t **output, char *error, size_t error_size) {
    Context *t = raw;
    if (prepare_count(t, input, bytes, lookup, error, error_size)) return -1;
    const uint32_t tile = t->count_tile;
    CountParameters mod3 = {.bytes = (uint32_t)bytes, .layers = 9, .tile = tile};
    CountParameters dc = {.bytes = (uint32_t)bytes, .layers = 1,
        .tile = tile * 2, .odd = parameters->dc_odd, .mask = parameters->dc_mask,
        .result_offset = (uint32_t)mod3_result_words(bytes, 9)};
    const uint32_t words = dc.result_offset + dc7_bins;
    if (begin_count(t, bytes + dc7_lookup_bytes, words, error, error_size)) return -1;
    record_count(t, mod3, parameters->initial, parameters->warmup);
    record_count(t, dc, &parameters->dc_initial, &parameters->dc_warmup);
    if (finish_commands(t, &t->commands, t->queue, &t->count_readback,
        words * sizeof(uint32_t), error, error_size)) return -1;
    *output = t->count_readback.host.mapped;
    return 0;
}
// Version 11's original entry point reads only six Mod3 history words.
int pr_gpu_count(void *raw, uint32_t kind, const uint8_t *input, size_t bytes,
    const uint32_t *initial, const uint32_t *warmup, uint32_t odd, uint32_t mask,
    const uint32_t *lookup, const uint32_t **output, char *error, size_t error_size) {
    return count(raw, kind, input, bytes, initial, warmup, odd, mask, lookup, output, error, error_size, 6);
}
uint32_t pr_gpu_mod3_layers_v1(void *raw) { (void)raw; return 9; }
int pr_gpu_mod3_count_v1(void *raw, uint32_t kind, const uint8_t *input, size_t bytes,
    const uint32_t *initial, const uint32_t *warmup, uint32_t odd, uint32_t mask,
    const uint32_t *lookup, const uint32_t **output, char *error, size_t error_size) {
    if (kind != 0) { snprintf(error, error_size, "invalid extended Vulkan Mod3 kind"); return -1; }
    return count(raw, kind, input, bytes, initial, warmup, odd, mask, lookup, output, error, error_size, 9);
}

uint32_t pr_gpu_count_supported(void *raw) {
    return ((Context *)raw)->supports_counts;
}
static uint32_t count_supported(Context *t, const VkPhysicalDeviceProperties *properties) {
    const VkPhysicalDeviceLimits *limits = &properties->limits;
    // The counter descriptors cover the input with lookup and the paired readback.
    VkDeviceSize range = count_readback_bytes(t->capacity);
    if (t->capacity + dc7_lookup_bytes > range) range = t->capacity + dc7_lookup_bytes;
    return limits->maxPerStageDescriptorStorageBuffers >= 2 && limits->maxStorageBufferRange >= range
        && limits->maxPushConstantsSize >= sizeof(CountParameters)
        && limits->maxComputeWorkGroupSize[0] >= 64 && limits->maxComputeWorkGroupInvocations >= 64;
}

// Independent FPF resources. The lease spans upload, completion and integer merge.
enum { fpf_bins = 52u * 16384u, fpf_result_bytes = 2u * fpf_bins * sizeof(uint32_t) };
static const uint32_t fpf_words_per_group = 128u * 8u;
static void destroy_fpf(Context *t) {
    FpfContext *f = &t->fpf;
    destroy_commands(t->device, &f->commands);
    destroy_program(t, fpf_program);
    for (unsigned i = 0; i < 2; ++i) destroy_buffer(t->device, &f->buffers[i]);
    *f = (FpfContext){0};
}
static int create_fpf(Context *t, char *error, size_t error_size) {
    FpfContext *f = &t->fpf;
    const VkDeviceSize sizes[2] = {t->fpf_capacity + 8, fpf_result_bytes};
    VkDescriptorBufferInfo infos[2];
    for (unsigned i = 0; i < 2; ++i) {
        if (create_storage(t, &f->buffers[i], sizes[i], &infos[i], error, error_size)) return -1;
    }
    if (create_program(t, fpf_program, infos, error, error_size)) return -1;
    return create_commands(t, &f->commands, error, error_size);
}
static int fpf_count(Context *t, const uint8_t *input, size_t bytes, const uint8_t *tail,
    uint32_t started, char *error, size_t error_size) {
    if (!bytes || bytes > t->fpf_capacity || bytes % 1024) { snprintf(error, error_size, "invalid Vulkan FPF input"); return -1; }
    if (!t->fpf.commands.fence && create_fpf(t, error, error_size)) { destroy_fpf(t); return -1; }
    FpfContext *f = &t->fpf;
    const size_t prefix = started ? 8u : 0u;
    if (prefix) memcpy(f->buffers[0].host.mapped, tail, prefix);
    memcpy((uint8_t *)f->buffers[0].host.mapped + prefix, input, bytes);
    const size_t upload_bytes = prefix + bytes;
    if (begin_commands(t, &f->commands, error, error_size)) return -1;
    if (upload(t, f->commands.buffer, &f->buffers[0], upload_bytes, error, error_size)) return -1;
    vkCmdFillBuffer(f->commands.buffer, storage(&f->buffers[1]), 0, VK_WHOLE_SIZE, 0);
    transfers_to_compute(f->commands.buffer);
    // The last two words provide lookahead, not window starts.
    const uint32_t words = (uint32_t)((upload_bytes - 8) / sizeof(uint32_t));
    bind_program(t, f->commands.buffer, fpf_program);
    vkCmdPushConstants(f->commands.buffer, t->programs.layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(words), &words);
    const uint32_t groups = (words + fpf_words_per_group - 1u) / fpf_words_per_group;
    dispatch_groups(f->commands.buffer, groups, t->max_groups_x);
    return finish_commands(t, &f->commands, t->fpf_queue, &f->buffers[1], fpf_result_bytes, error, error_size);
}
size_t pr_gpu_fpf_capacity_v1(void *raw) { return ((Context *)raw)->fpf_capacity; }
int pr_gpu_fpf_add_pair_v1(void *raw, const uint8_t *input, size_t bytes, const uint8_t *tail,
    uint32_t started, uint64_t *totals, uint64_t *aligned, char *error, size_t error_size) {
    Context *t = raw;
    pthread_mutex_lock(&t->fpf_mutex);
    const int status = fpf_count(t, input, bytes, tail, started, error, error_size);
    if (!status) {
        const FpfContext *f = &t->fpf;
        const uint32_t *counts = f->buffers[1].host.mapped;
        for (uint32_t i = 0; i < fpf_bins; ++i) {
            const uint32_t aligned_count = counts[2u * i + 1u];
            totals[i] += counts[2u * i] + aligned_count;
            if (aligned) aligned[i] += aligned_count;
        }
    }
    pthread_mutex_unlock(&t->fpf_mutex);
    return status;
}

int pr_gpu_fpf_add_v1(void *raw, const uint8_t *input, size_t bytes, const uint8_t *tail,
    uint32_t started, uint64_t *totals, char *error, size_t error_size) {
    return pr_gpu_fpf_add_pair_v1(raw, input, bytes, tail, started, totals, NULL, error, error_size);
}
