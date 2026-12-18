/* One PipeWire video consumer per authorized Mutter ScreenCast session.
 * The worker, never the daemon, loads this library. No device enumeration,
 * history or keyboard access. A non-RT thread owns all PipeWire callbacks.
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>

#include <pipewire/pipewire.h>
#include <spa/param/video/format-utils.h>

#define EXPORT __attribute__((visibility("default")))
#define MAX_PIXELS (8192u * 4320u)

struct capture {
    struct pw_thread_loop *thread;
    struct pw_stream *stream;
    struct pw_buffer *latest;
    uint32_t width;
    uint32_t height;
    int error;
    bool started;
};

struct frame {
    const uint8_t *data;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t size;
};

static pthread_once_t init_once = PTHREAD_ONCE_INIT;

static void init_pipewire(void)
{
    pw_init(NULL, NULL);
}

static void state_changed(void *data, enum pw_stream_state old,
                          enum pw_stream_state state, const char *message)
{
    struct capture *c = data;
    (void)message;
    if (state == PW_STREAM_STATE_ERROR ||
        (state == PW_STREAM_STATE_UNCONNECTED && old >= PW_STREAM_STATE_PAUSED)) {
        c->error = -EPIPE;
        pw_thread_loop_signal(c->thread, false);
    }
}

static void return_latest(struct capture *c)
{
    struct pw_buffer *buffer = c->latest;
    c->latest = NULL;
    if (buffer)
        pw_stream_queue_buffer(c->stream, buffer);
}

static void format_changed(void *data, uint32_t id, const struct spa_pod *param)
{
    struct capture *c = data;
    struct spa_video_info_raw video = {0};
    uint8_t storage[1024];
    struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(storage, sizeof(storage));
    const struct spa_pod *params[1];

    if (id != SPA_PARAM_Format)
        return;
    return_latest(c);
    c->width = c->height = 0;
    if (!param)
        return;
    if (spa_format_video_raw_parse(param, &video) < 0 ||
        (video.format != SPA_VIDEO_FORMAT_BGRx && video.format != SPA_VIDEO_FORMAT_BGRA) ||
        video.size.width < 2 || video.size.height < 2 ||
        video.size.width > 8192 || video.size.height > 8192 ||
        (uint64_t)video.size.width * video.size.height > MAX_PIXELS) {
        c->error = -EINVAL;
        pw_thread_loop_signal(c->thread, false);
        return;
    }
    c->width = video.size.width;
    c->height = video.size.height;
    /* A DMA-BUF without a negotiated modifier cannot be treated as linear
     * system memory. Request CPU-mappable buffers, respect the actual pitch. */
    params[0] = spa_pod_builder_add_object(&builder,
        SPA_TYPE_OBJECT_ParamBuffers, SPA_PARAM_Buffers,
        /* Return superseded frames immediately. Keep a ready frame and
         * a producer buffer. A 1366x768 BGRx pair uses about 8 MiB. */
        SPA_PARAM_BUFFERS_buffers, SPA_POD_CHOICE_RANGE_Int(2, 2, 3),
        SPA_PARAM_BUFFERS_blocks, SPA_POD_Int(1),
        SPA_PARAM_BUFFERS_dataType, SPA_POD_CHOICE_FLAGS_Int(
            (1u << SPA_DATA_MemFd) | (1u << SPA_DATA_MemPtr)));
    if (pw_stream_update_params(c->stream, params, 1) < 0) {
        c->error = -ENOTSUP;
        pw_thread_loop_signal(c->thread, false);
    }
}

static void remove_buffer(void *data, struct pw_buffer *buffer)
{
    struct capture *c = data;
    if (c->latest == buffer)
        c->latest = NULL;
}

static bool valid_buffer(const struct capture *c, const struct spa_buffer *buffer)
{
    if (!c->width || !c->height || !buffer || buffer->n_datas != 1 || !buffer->datas)
        return false;
    const struct spa_data *d = &buffer->datas[0];
    const struct spa_chunk *chunk = d->chunk;
    if ((d->type != SPA_DATA_MemFd && d->type != SPA_DATA_MemPtr) ||
        !d->data || !chunk || (chunk->flags & SPA_CHUNK_FLAG_CORRUPTED) ||
        chunk->stride < (int32_t)(c->width * 4) || chunk->stride > 65536 ||
        chunk->offset > d->maxsize || chunk->size > d->maxsize - chunk->offset)
        return false;
    uint64_t required = (uint64_t)(c->height - 1) * (uint32_t)chunk->stride + c->width * 4;
    return chunk->size >= required;
}

static void process(void *data)
{
    struct capture *c = data;
    struct pw_buffer *next;
    while ((next = pw_stream_dequeue_buffer(c->stream))) {
        if (!valid_buffer(c, next->buffer)) {
            pw_stream_queue_buffer(c->stream, next);
            continue;
        }
        return_latest(c);
        c->latest = next;
    }
    if (c->latest)
        pw_thread_loop_signal(c->thread, false);
}

static const struct pw_stream_events events = {
    PW_VERSION_STREAM_EVENTS,
    .state_changed = state_changed,
    .param_changed = format_changed,
    .remove_buffer = remove_buffer,
    .process = process,
};

EXPORT uint32_t chimera_pw_abi(void)
{
    return 0x10000u + sizeof(struct frame);
}

EXPORT void chimera_pw_close(struct capture *c)
{
    if (!c)
        return;
    if (c->started)
        pw_thread_loop_stop(c->thread);
    if (c->stream) {
        return_latest(c);
        pw_stream_destroy(c->stream);
    }
    if (c->thread)
        pw_thread_loop_destroy(c->thread);
    free(c);
}

EXPORT struct capture *chimera_pw_open(uint32_t node)
{
    if (node == 0 || node == PW_ID_ANY)
        return NULL;
    pthread_once(&init_once, init_pipewire);
    struct capture *c = calloc(1, sizeof(*c));
    if (!c)
        return NULL;
    c->thread = pw_thread_loop_new("ch-desktop", NULL);
    if (!c->thread)
        goto fail;
    struct pw_properties *props = pw_properties_new(
        PW_KEY_MEDIA_TYPE, "Video",
        PW_KEY_MEDIA_CATEGORY, "Capture",
        PW_KEY_MEDIA_ROLE, "Screen",
        PW_KEY_NODE_NAME, "chimera-screen-consumer",
        NULL);
    if (!props)
        goto fail;
    c->stream = pw_stream_new_simple(pw_thread_loop_get_loop(c->thread),
                                     "CHIMERA desktop", props, &events, c);
    if (!c->stream)
        goto fail;

    uint8_t storage[1024];
    struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(storage, sizeof(storage));
    const struct spa_pod *params[1];
    params[0] = spa_pod_builder_add_object(&builder,
        SPA_TYPE_OBJECT_Format, SPA_PARAM_EnumFormat,
        SPA_FORMAT_mediaType, SPA_POD_Id(SPA_MEDIA_TYPE_video),
        SPA_FORMAT_mediaSubtype, SPA_POD_Id(SPA_MEDIA_SUBTYPE_raw),
        SPA_FORMAT_VIDEO_format, SPA_POD_CHOICE_ENUM_Id(3, SPA_VIDEO_FORMAT_BGRx,
            SPA_VIDEO_FORMAT_BGRx, SPA_VIDEO_FORMAT_BGRA),
        SPA_FORMAT_VIDEO_size, SPA_POD_CHOICE_RANGE_Rectangle(
            &SPA_RECTANGLE(1920, 1080), &SPA_RECTANGLE(2, 2), &SPA_RECTANGLE(8192, 8192)),
        SPA_FORMAT_VIDEO_framerate, SPA_POD_CHOICE_RANGE_Fraction(
            &SPA_FRACTION(0, 1), &SPA_FRACTION(0, 1), &SPA_FRACTION(240, 1)));
    int flags = PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS |
                PW_STREAM_FLAG_DONT_RECONNECT;
    if (pw_stream_connect(c->stream, PW_DIRECTION_INPUT, node, flags, params, 1) < 0)
        goto fail;
    if (pw_thread_loop_start(c->thread) < 0)
        goto fail;
    c->started = true;
    return c;
fail:
    chimera_pw_close(c);
    return NULL;
}

/* A return value of 1 grants one short, read-only lease. The caller must
 * release it in a finally block after copying the rows into owned memory.
 * All other return values leave no lease. Only the capture thread may call
 * acquire/release/close. Signal callbacks must not close an outstanding lease.
 */
EXPORT int chimera_pw_acquire(struct capture *c, struct frame *frame, int timeout_ms)
{
    if (!c || !frame || timeout_ms < 0 || timeout_ms > 5000)
        return -EINVAL;
    pw_thread_loop_lock(c->thread);
    struct timespec until;
    int rc = pw_thread_loop_get_time(c->thread, &until, (int64_t)timeout_ms * 1000000);
    while (!c->error && !c->latest && timeout_ms && rc >= 0)
        rc = pw_thread_loop_timed_wait_full(c->thread, &until);
    if (c->error || !c->latest) {
        int result = c->error ? c->error : (rc == -ETIMEDOUT ? 0 : rc);
        pw_thread_loop_unlock(c->thread);
        return result;
    }
    if (!valid_buffer(c, c->latest->buffer)) {
        return_latest(c);
        pw_thread_loop_unlock(c->thread);
        return -EIO;
    }
    const struct spa_data *d = &c->latest->buffer->datas[0];
    *frame = (struct frame) {
        .data = (const uint8_t *)d->data + d->chunk->offset,
        .width = c->width,
        .height = c->height,
        .stride = (uint32_t)d->chunk->stride,
        .size = d->chunk->size,
    };
    return 1;
}

EXPORT void chimera_pw_release(struct capture *c)
{
    return_latest(c);
    pw_thread_loop_unlock(c->thread);
}

/* Repack owned BGRX pixels only. This never takes a PipeWire lease or
 * retains a pointer after return. Each PNG row has its own filter byte.
 * The unused X byte is discarded even when the producer supplies alpha. */
static inline void pack_tail(const uint8_t *p, const uint8_t *above,
                             uint8_t *dst, uint32_t count)
{
    for (uint32_t i = 0; i < count; ++i) {
        dst[0] = p[2] - (above ? above[2] : 0);
        dst[1] = p[1] - (above ? above[1] : 0);
        dst[2] = p[0] - (above ? above[0] : 0);
        p += 4;
        if (above)
            above += 4;
        dst += 3;
    }
}

#if defined(__x86_64__) && defined(__GNUC__)
#include <tmmintrin.h>

__attribute__((target("ssse3")))
static void pack_fast(const uint8_t *p, const uint8_t *above,
                      uint8_t *dst, uint32_t count)
{
    const __m128i order = _mm_setr_epi8(2, 1, 0, 6, 5, 4, 10, 9, 8, 14, 13, 12, -1, -1, -1, -1);
    while (count >= 4) {
        __m128i rgba = _mm_loadu_si128((const __m128i *)p);
        if (above) {
            rgba = _mm_sub_epi8(rgba, _mm_loadu_si128((const __m128i *)above));
            above += 16;
        }
        const __m128i rgb = _mm_shuffle_epi8(rgba, order);
        /* Exactly 12 bytes. A wide 16-byte store would cross the last row. */
        _mm_storel_epi64((__m128i *)dst, rgb);
        int32_t last = _mm_cvtsi128_si32(_mm_srli_si128(rgb, 8));
        __builtin_memcpy(dst + 8, &last, sizeof last);
        dst += 12;
        count -= 4;
        p += 16;
    }
    pack_tail(p, above, dst, count);
}
#endif

/* Look for vertical regularity on a sparse grid. PNG Up helps a vertical
 * gradient or a very wide column. Leave text and horizontal runs unfiltered
 * unless matching the previous row wins by a useful margin. The estimate
 * only chooses between two lossless representations of the same pixels. */
static bool prefer_up(const uint8_t *row, uint32_t pitch, uint32_t w, uint32_t h)
{
    uint32_t up = 0, left = 0, total = 0;
    for (uint32_t y = 1; y < h; y += 19) {
        const uint8_t *line = row + (size_t)y * pitch;
        for (uint32_t x = 1; x < w; x += 13) {
            const uint8_t *p = line + x * 4;
            up += __builtin_memcmp(p, p - pitch, 3) == 0;
            left += __builtin_memcmp(p, p - 4, 3) == 0;
            ++total;
        }
    }
    return total >= 64 && up * 100 >= total * 85 && up * 100 > left * 100 + total * 4;
}

EXPORT int chimera_pw_pack_rgb(const uint8_t *src, size_t src_size,
                               uint8_t *dst, size_t dst_size, uint32_t pitch,
                               uint32_t x, uint32_t y, uint32_t w, uint32_t h,
                               uint32_t filter)
{
    if (!src || !dst || !w || !h || w > 8192 || h > 8192 ||
        (uint64_t)w * h > 2500000 || (filter != 0 && filter != 2 && filter != UINT32_MAX) ||
        pitch > 65536 || ((uint64_t)x + w) * 4 > pitch ||
        ((uint64_t)y + h) * pitch > src_size ||
        (uint64_t)(w * 3 + 1) * h != dst_size)
        return -EINVAL;
    void (*row_fn)(const uint8_t *, const uint8_t *, uint8_t *, uint32_t) = pack_tail;
#if defined(__x86_64__) && defined(__GNUC__)
    if (__builtin_cpu_supports("ssse3"))
        row_fn = pack_fast;
#endif
    const uint8_t *row = src + (size_t)y * pitch + x * 4;
    if (filter == UINT32_MAX)
        filter = prefer_up(row, pitch, w, h) ? 2 : 0;
    for (uint32_t j = 0; j < h; ++j) {
        const uint8_t *above = j && filter == 2 ? row - pitch : NULL;
        *dst++ = above ? 2 : 0;
        row_fn(row, above, dst, w);
        dst += w * 3;
        if (j + 1 < h)
            row += pitch;
    }
    return 0;
}

/* Candidate search and verification operate on owned BGRX images. A row
 * index is only a motion hint. No copy is authorized by a hash match. */
#define MAX_VOTE_ROWS 2160u
#define SLOT_COUNT 4096u
#define SLOT_MASK (SLOT_COUNT - 1u)

static uint32_t row_fingerprint(const uint8_t *p, uint32_t bytes)
{
    uint64_t a = 5381, b = 17;
    while (bytes >= 16) {
        uint64_t x, y;
        __builtin_memcpy(&x, p, 8);
        __builtin_memcpy(&y, p + 8, 8);
        a = a * 33u ^ x;
        b = b * 257u ^ y;
        bytes -= 16;
        p += 16;
    }
    while (bytes--)
        a = a * 33u ^ *p++;
    uint64_t result = a ^ b * UINT64_C(0x9e3779b97f4a7c15);
    result ^= result >> 28;
    result *= UINT64_C(0xd6e8feb86659fd93);
    return (uint32_t)(result ^ (result >> 32));
}

EXPORT int chimera_pw_row_shift(
    const uint8_t *current, size_t current_size, const uint8_t *old, size_t old_size,
    uint32_t height, uint32_t pitch, uint32_t start, uint32_t span,
    uint32_t step, uint32_t threshold)
{
    if (!current || !old || !height || height > MAX_VOTE_ROWS ||
        !pitch || pitch > 65536 || !step || step > 16 ||
        !threshold || threshold > height || !span || span > 8192 ||
        (uint64_t)start + span > pitch || (uint64_t)height * pitch != current_size ||
        current_size != old_size)
        return 0;

    uint32_t keys[SLOT_COUNT];
    /* 0 means unused, -1 ambiguous, positive means original row plus one. */
    int16_t positions[SLOT_COUNT] = {0};
    uint16_t votes[2 * (MAX_VOTE_ROWS / 5) + 1] = {0};
    for (uint32_t y = 0; y < height; ++y) {
        uint32_t key = row_fingerprint(old + y * pitch + start, span);
        uint32_t slot = key & SLOT_MASK;
        unsigned probes = 0;
        while (positions[slot] && keys[slot] != key) {
            if (++probes > 24)
                return 0;
            slot = (slot + 1) & SLOT_MASK;
        }
        keys[slot] = key;
        positions[slot] = positions[slot] ? -1 : (int16_t)(y + 1);
    }

    int radius = (int)(height / 5);
    for (uint32_t y = 0; y < height; y += step) {
        const uint8_t *row = current + y * pitch + start;
        uint32_t key = row_fingerprint(row, span);
        uint32_t slot = key & SLOT_MASK;
        unsigned probes = 0;
        while (positions[slot] && keys[slot] != key) {
            if (++probes > 24)
                return 0;
            slot = (slot + 1) & SLOT_MASK;
        }
        if (positions[slot] > 0) {
            int other = positions[slot] - 1;
            int shift = (int)y - other;
            if (shift && abs(shift) <= radius &&
                !__builtin_memcmp(row, old + (size_t)other * pitch + start, span))
                votes[shift + radius]++;
        }
    }

    int best = 0;
    unsigned maximum = 0, second = 0;
    for (int i = -radius; i <= radius; ++i) {
        unsigned n = votes[i + radius];
        if (n > maximum) {
            best = i;
            second = maximum;
            maximum = n;
        } else if (n > second) {
            second = n;
        }
    }
    /* A completed search with too few votes does not need a second
     * pass in Python. Preserve zero for an unavailable or ambiguous
     * result, including capped probing and ties above the threshold. */
    if (maximum < threshold)
        return INT32_MIN;
    return maximum > second ? best : 0;
}

/* Compare only the proposed copy area. For each changed row report
 * [relative row, first changed pixel, past last changed pixel]. The caller
 * repaints every reported span or abandons the copy in its entirety. */
EXPORT int chimera_pw_changed_spans(
    const uint8_t *current, size_t current_size, const uint8_t *old, size_t old_size,
    uint32_t pitch, uint32_t dest, uint32_t source, uint32_t width, uint32_t rows,
    uint16_t *output, size_t capacity)
{
    if (!current || !old || !output || !width || width > 8192 || !rows || rows > 8192 ||
        pitch < width * 4 || pitch > 65536 || current_size != old_size ||
        (uint64_t)(rows - 1) * pitch + dest + width * 4 > current_size ||
        (uint64_t)(rows - 1) * pitch + source + width * 4 > old_size ||
        dest % pitch + width * 4 > pitch || source % pitch + width * 4 > pitch ||
        !capacity || capacity > 3 * 8192)
        return -EINVAL;

    size_t count = 0;
    for (uint32_t y = 0; y < rows; ++y) {
        const uint8_t *a = current + dest + (size_t)y * pitch;
        const uint8_t *b = old + source + (size_t)y * pitch;
        if (!__builtin_memcmp(a, b, width * 4))
            continue;
        if ((count + 1) * 3 > capacity)
            return -E2BIG;
        uint32_t left = 0, right = width;
        while (right - left >= 32 && !__builtin_memcmp(a + left * 4, b + left * 4, 128))
            left += 32;
        while (right - left >= 32 && !__builtin_memcmp(a + right * 4 - 128, b + right * 4 - 128, 128))
            right -= 32;
        while (left < right && !__builtin_memcmp(a + left * 4, b + left * 4, 4))
            ++left;
        while (right > left && !__builtin_memcmp(a + right * 4 - 4, b + right * 4 - 4, 4))
            --right;
        if (left == right)
            return -EIO;
        output[count * 3] = (uint16_t)y;
        output[count * 3 + 1] = (uint16_t)left;
        output[count * 3 + 2] = (uint16_t)right;
        ++count;
    }
    return (int)count;
}

/* JPEG is optional even in a build with development headers. Resolve the
 * matching turbo library lazily, independently of all capture entry points.
 * There is no link-time dependency on JPEG or on any encoder executable. */
#if !defined(CHIMERA_NO_JPEG) && defined(__has_include)
#if __has_include(<jpeglib.h>) && __has_include(<jconfig.h>)
#include <dlfcn.h>
#include <setjmp.h>
#include <stdio.h>
#include <jpeglib.h>
#endif
#endif

#if defined(JCS_EXTENSIONS) && (JPEG_LIB_VERSION == 80 || JPEG_LIB_VERSION == 62)
#define CHIMERA_JPEG_PREVIEW 1

static struct {
    __typeof__(&jpeg_std_error) std_error;
    __typeof__(&jpeg_CreateCompress) create;
    __typeof__(&jpeg_destroy_compress) destroy;
    __typeof__(&jpeg_set_defaults) defaults;
    __typeof__(&jpeg_set_quality) quality;
    __typeof__(&jpeg_start_compress) start;
    __typeof__(&jpeg_write_scanlines) write;
    __typeof__(&jpeg_finish_compress) finish;
    bool ready;
} preview_api;

static pthread_once_t preview_once = PTHREAD_ONCE_INIT;

static void load_preview_api(void)
{
    const char *soname = JPEG_LIB_VERSION == 80 ? "libjpeg.so.8" : "libjpeg.so.62";
    void *lib = dlopen(soname, RTLD_NOW | RTLD_LOCAL);
    if (!lib)
        return;
    preview_api.std_error = dlsym(lib, "jpeg_std_error");
    preview_api.create = dlsym(lib, "jpeg_CreateCompress");
    preview_api.destroy = dlsym(lib, "jpeg_destroy_compress");
    preview_api.defaults = dlsym(lib, "jpeg_set_defaults");
    preview_api.quality = dlsym(lib, "jpeg_set_quality");
    preview_api.start = dlsym(lib, "jpeg_start_compress");
    preview_api.write = dlsym(lib, "jpeg_write_scanlines");
    preview_api.finish = dlsym(lib, "jpeg_finish_compress");
    preview_api.ready = preview_api.std_error && preview_api.create && preview_api.destroy &&
                        preview_api.defaults && preview_api.quality && preview_api.start &&
                        preview_api.write && preview_api.finish;
    if (!preview_api.ready)
        dlclose(lib);
}

/* Only complete, packed BGRX previews. No lease, conversion surface or
 * pointer to the caller's image survives the return from this function. */
struct preview_encoder {
    struct jpeg_compress_struct image;
    struct jpeg_error_mgr errors;
    struct jpeg_destination_mgr output;
    jmp_buf jump;
    int failure;
};

static void preview_start(j_compress_ptr img)
{
    (void)img;
}

static boolean preview_full(j_compress_ptr img)
{
    struct preview_encoder *ctx = (struct preview_encoder *)img;
    ctx->failure = ENOSPC;
    longjmp(ctx->jump, 1);
}

static void preview_failed(j_common_ptr img)
{
    struct preview_encoder *ctx = (struct preview_encoder *)img;
    longjmp(ctx->jump, 1);
}

EXPORT int chimera_pw_jpeg_bgrx(const uint8_t *pixels, size_t size,
                                uint32_t width, uint32_t height, uint32_t quality,
                                uint8_t *target, size_t capacity)
{
    if (!pixels || !target || !width || !height || width > 8192 || height > 8192 ||
        width * height > 1400000 || size != 4u * width * height ||
        quality < 35 || quality > 94 || capacity < 128 || capacity > 6u * 1024 * 1024)
        return -EINVAL;

    pthread_once(&preview_once, load_preview_api);
    if (!preview_api.ready)
        return -ENOSYS;
    struct preview_encoder *ctx = calloc(1, sizeof(*ctx));
    if (!ctx)
        return -ENOMEM;
    j_compress_ptr img = &ctx->image;
    img->err = preview_api.std_error(&ctx->errors);
    ctx->errors.error_exit = preview_failed;
    ctx->failure = EIO;
    if (setjmp(ctx->jump)) {
        int failed = ctx->failure;
        preview_api.destroy(img);
        free(ctx);
        return -failed;
    }

    preview_api.create(img, JPEG_LIB_VERSION, sizeof(*img));
    img->dest = &ctx->output;
    ctx->output.init_destination = preview_start;
    ctx->output.empty_output_buffer = preview_full;
    ctx->output.term_destination = preview_start;
    ctx->output.next_output_byte = target;
    ctx->output.free_in_buffer = capacity;
    img->image_width = width;
    img->image_height = height;
    img->input_components = 4;
    img->in_color_space = JCS_EXT_BGRX;
    preview_api.defaults(img);
    preview_api.quality(img, (int)quality, TRUE);
    for (int i = 0; i < img->num_components; ++i) {
        img->comp_info[i].h_samp_factor = 1;
        img->comp_info[i].v_samp_factor = 1;
    }
    preview_api.start(img, TRUE);
    while (img->next_scanline < height) {
        JSAMPROW scan = (JSAMPROW)(pixels + (size_t)img->next_scanline * width * 4);
        if (preview_api.write(img, &scan, 1) != 1)
            longjmp(ctx->jump, 1);
    }
    preview_api.finish(img);
    size_t written = capacity - ctx->output.free_in_buffer;
    preview_api.destroy(img);
    free(ctx);
    return (int)written;
}
#endif
