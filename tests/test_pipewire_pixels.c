/* Deterministic address/undefined-behaviour checks for the optional
 * PipeWire pixel helpers. Build in an isolated test process. No node,
 * session bus, or compositor is opened by this program. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "../native/chimera_pipewire/capture.c"

static uint32_t rng = 1234567;

static uint32_t sample(void)
{
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return rng;
}

static void exercise(uint32_t w, uint32_t h, uint32_t pad)
{
    const uint32_t pitch = 4 * w + pad;
    const size_t size = (size_t)pitch * h;
    const size_t packed_size = (size_t)(3 * w + 1) * h;
    uint8_t *before = malloc(size), *after = malloc(size);
    uint8_t *packed = malloc(packed_size);
    uint16_t *edits = malloc(h * 3 * sizeof(*edits));
    assert(before && after && packed && edits);
    for (size_t i = 0; i < size; ++i)
        before[i] = (uint8_t)sample();
    memcpy(after, before, size);
    for (uint32_t y = 0; y < h; ++y) {
        if (pad)
            after[(size_t)y * pitch + 4 * w] ^= 1;
    }
    assert(chimera_pw_changed_spans(after, size, before, size, pitch,
                                    0, 0, w, h, edits, 3 * h) == 0);
    for (uint32_t y = 0; y < h; ++y) {
        uint32_t x = sample() % w;
        after[(size_t)y * pitch + 4 * x + (y & 3)] ^= 1;
    }
    assert(chimera_pw_changed_spans(after, size, before, size, pitch,
                                    0, 0, w, h, edits, 3 * h - 1) == -E2BIG);
    assert(chimera_pw_changed_spans(after, size, before, size, pitch,
                                    0, 0, w, h, edits, 3 * h) == (int)h);
    for (uint32_t y = 0; y < h; ++y) {
        size_t i = (size_t)y * 3;
        assert(edits[i] == y && edits[i + 1] < w && edits[i + 2] == edits[i + 1] + 1);
        size_t pos = (size_t)y * pitch + 4 * edits[i + 1];
        assert(memcmp(before + pos, after + pos, 4));
    }
    assert(chimera_pw_changed_spans(after, size, before, size, pitch,
                                    UINT32_MAX, 0, w, h, edits, 3 * h) == -EINVAL);
    assert(chimera_pw_changed_spans(after, size, before, size, pitch,
                                    0, 0, w, UINT32_MAX, edits, 3 * h) == -EINVAL);
    assert(chimera_pw_changed_spans(after, size, before, size, 0,
                                    0, 0, w, h, edits, 3 * h) == -EINVAL);
    assert(chimera_pw_row_shift(after, size, before, size, h, pitch, 0,
                                w * 4, UINT32_MAX, 1) == 0);
    assert(chimera_pw_row_shift(after, size, before, size, h, pitch, UINT32_MAX,
                                w * 4, 1, 1) == 0);
    assert(chimera_pw_row_shift(after, size, before, size, h, pitch, 0,
                                w * 4, 1, 1) <= 0 || h < 5);
    assert(chimera_pw_pack_rgb(after, size - 1, packed, packed_size, pitch,
                               0, 0, w, h, 0) == -EINVAL);
    assert(chimera_pw_pack_rgb(after, size, packed, packed_size - 1, pitch,
                               0, 0, w, h, 0) == -EINVAL);
    assert(chimera_pw_pack_rgb(after, size, packed, packed_size, pitch,
                               UINT32_MAX, 0, w, h, 0) == -EINVAL);
    const uint32_t filters[] = {0, 2, UINT32_MAX};
    for (int i = 0; i < 3; ++i) {
        assert(chimera_pw_pack_rgb(after, size, packed, packed_size, pitch,
                                   0, 0, w, h, filters[i]) == 0);
        for (uint32_t y = 0; y < h; ++y) {
            size_t src = (size_t)y * pitch;
            size_t dst = (size_t)y * (3 * w + 1);
            unsigned up = packed[dst++];
            assert(up == 0 || (up == 2 && y > 0));
            for (uint32_t x = 0; x < w; ++x) {
                for (int c = 2; c >= 0; --c) {
                    uint8_t prior = up ? after[src + c - pitch] : 0;
                    assert(packed[dst++] == (uint8_t)(after[src + c] - prior));
                }
                src += 4;
            }
        }
    }
    free(edits);
    free(packed);
    free(after);
    free(before);
}

#ifdef CHIMERA_JPEG_PREVIEW
static void exercise_preview(void)
{
    /* Place the last scanline against an unreadable page. libjpeg-turbo
     * must use the visible row bytes even for an odd width and height. */
    long page = sysconf(_SC_PAGESIZE);
    assert(page >= 4096);
    const uint32_t w = 57, h = 17;
    const size_t length = 4 * w * h;
    uint8_t *region = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE,
                           MAP_ANONYMOUS | MAP_PRIVATE, -1, 0);
    assert(region != MAP_FAILED);
    assert(mprotect(region + page, page, PROT_NONE) == 0);
    uint8_t *pixels = region + page - length;
    for (size_t i = 0; i < length; ++i)
        pixels[i] = (uint8_t)(sample() >> 10);
    uint8_t result[8194], second[8194];
    memset(result, 0xb3, sizeof(result));
    uint8_t *dst = result + 1;
    const size_t max = sizeof(result) - 2;
    assert(chimera_pw_jpeg_bgrx(NULL, length, w, h, 86, dst, max) == -EINVAL);
    assert(chimera_pw_jpeg_bgrx(pixels, length - 1, w, h, 86, dst, max) == -EINVAL);
    assert(chimera_pw_jpeg_bgrx(pixels, length, UINT32_MAX, h, 86, dst, max) == -EINVAL);
    assert(chimera_pw_jpeg_bgrx(pixels, length, w, h, 86, dst, SIZE_MAX) == -EINVAL);
    assert(chimera_pw_jpeg_bgrx(pixels, length, w, h, 95, dst, max) == -EINVAL);
    int n = chimera_pw_jpeg_bgrx(pixels, length, w, h, 86, dst, 128);
    if (n == -ENOSYS) {
        puts("runtime JPEG unavailable, using strip fallback");
    } else {
        assert(n == -ENOSPC);
        assert(result[0] == 0xb3 && dst[128] == 0xb3);
        n = chimera_pw_jpeg_bgrx(pixels, length, w, h, 86, dst, max);
        assert(n > 128 && (size_t)n <= max);
        assert(result[0] == 0xb3 && dst[max] == 0xb3);
        assert(dst[0] == 0xff && dst[1] == 0xd8);
        assert(dst[n - 2] == 0xff && dst[n - 1] == 0xd9);
        for (size_t i = 3; i < length; i += 4)
            pixels[i] ^= 0xff;
        assert(chimera_pw_jpeg_bgrx(pixels, length, w, h, 86, second, sizeof(second)) == n);
        assert(!memcmp(dst, second, (size_t)n));
        puts("JPEG guard page, canaries, failed allocation budget and X verified");
    }
    assert(munmap(region, 2 * page) == 0);
}
#endif

int main(void)
{
#ifdef CHIMERA_JPEG_PREVIEW
    exercise_preview();
#endif
    for (unsigned w = 1; w <= 128; ++w)
        exercise(w, 23 + (sample() % 180), sample() % 32);
    exercise(8192, 8, 0);
    exercise(1366, 768, 3);
    exercise(1920, 1080, 0);
    exercise(97, 2160, 7);
    exercise(17, 8192, 1);
    puts("133 geometries verified");
    return 0;
}
