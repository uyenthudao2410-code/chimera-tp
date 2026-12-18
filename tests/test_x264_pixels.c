/* Offline test of BGRX -> I420 and I444 conversion and the host libx264 ABI.
 * cc -std=gnu11 -O2 -Wall -Wextra -Werror tests/test_x264_pixels.c -lx264 -o /tmp/pixels
 */
#include <assert.h>
#include <stdio.h>
#include <sys/mman.h>
#include <unistd.h>

#include "../native/chimera_x264/encode.c"

static unsigned rng = 453971;

static uint8_t random_byte(void)
{
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return (uint8_t)rng;
}

static void expect_byte(int value, double oracle, int lo, int hi)
{
    assert(value >= lo && value <= hi);
    assert(value - oracle <= 0.53 && oracle - value <= 0.53);
}

static double light(const uint8_t *p)
{
    return .2126 * p[2] + .7152 * p[1] + .0722 * p[0];
}

/* Independent floating-point reference for limited-range BT.709. */
static void verify_pair(const uint8_t *src, unsigned width, const uint8_t *packed)
{
    const uint8_t *u = packed + width * 2;
    const uint8_t *v = u + width / 2;
    for (unsigned x = 0; x < width; x += 2) {
        double cb = 0, cr = 0;
        for (unsigned i = 0; i < 4; i++) {
            unsigned pos = x + (i & 1) + (i >> 1) * width;
            const uint8_t *p = src + 4 * pos;
            double y = light(p);
            expect_byte(packed[pos], 16 + y * 219 / 255, 16, 235);
            cb += (p[0] - y) / (1 - .0722);
            cr += (p[2] - y) / (1 - .2126);
        }
        expect_byte(u[x / 2], 128 + cb * 28 / 255, 16, 240);
        expect_byte(v[x / 2], 128 + cr * 28 / 255, 16, 240);
    }
}

/* Use one reference sample per pixel. In particular, alternating colored
 * text strokes must not be averaged with adjacent background pixels. */
static void verify_444(const uint8_t *src, unsigned width, const uint8_t *packed)
{
    for (unsigned x = 0; x < width; ++x) {
        const uint8_t *p = src + 4 * x;
        double y = light(p);
        expect_byte(packed[x], 16 + y * 219 / 255, 16, 235);
        expect_byte(packed[width + x], 128 + (p[0] - y) * 112 / (255 * (1 - .0722)),
                    16, 240);
        expect_byte(packed[2 * width + x], 128 + (p[2] - y) * 112 / (255 * (1 - .2126)),
                    16, 240);
    }
}

static void run_rows(convert_rows rows, const uint8_t *src, uint8_t *dst, unsigned width)
{
    rows(src, src + width * 4, dst, dst + width, dst + width * 2,
         dst + 5 * width / 2, width);
}

static unsigned test_width(unsigned width)
{
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    size_t span = (width * 8 + page - 1) / page * page;
    uint8_t *base = mmap(NULL, 2 * (span + page), PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(base != MAP_FAILED);
    uint8_t *end = base + span;
    uint8_t *end_dst = end + page + span;
    assert(mprotect(end, page, PROT_NONE) == 0);
    assert(mprotect(end_dst, page, PROT_NONE) == 0);
    uint8_t *src = end - width * 8;
    uint8_t *dst = end_dst - width * 3;
    uint8_t *check = malloc(width * 3 + 5);
    assert(check);
    convert_rows fast = scalar_rows;
    void (*full)(const uint8_t *, uint8_t *, uint8_t *, uint8_t *, uint32_t) = scalar_444;
#ifdef HAS_VECTOR_ROWS
    if (__builtin_cpu_supports("ssse3")) {
        fast = vector_rows;
        full = vector_444;
    }
#endif
    unsigned n = 0;
    for (unsigned k = 0; k < 80; k++) {
        for (unsigned i = 0; i < 2 * width; i++) {
            for (unsigned c = 0; c < 3; c++)
                src[i * 4 + c] = k < 8 ? ((k >> c) & 1) * 255 : random_byte();
            src[i * 4 + 3] = random_byte();
        }
        run_rows(scalar_rows, src, check + 5, width);
        verify_pair(src, width, check + 5);
        for (unsigned i = 3; i < width * 8; i += 4)
            src[i] ^= 255;
        memset(dst, 0, width * 3);
        run_rows(fast, src, dst, width);
        assert(!memcmp(dst, check + 5, width * 3));
        /* Place the last input and output bytes against guard pages. */
        uint8_t *line = src + width * 4;
        uint8_t *ref = check + 5;
        scalar_444(line, ref, ref + width, ref + 2 * width, width);
        verify_444(line, width, ref);
        for (unsigned i = 3; i < width * 4; i += 4)
            line[i] ^= 255;
        memset(dst, 0, width * 3);
        full(line, dst, dst + width, dst + 2 * width, width);
        assert(!memcmp(dst, ref, width * 3));
        n += width * 3;
    }
    free(check);
    assert(munmap(base, 2 * (span + page)) == 0);
    return n;
}

/* End the second row of each of the four buffers at a separate guard
 * page. The three reconstructed planes have different, poisoned pitches. */
static void check_reconstruction(unsigned width)
{
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    size_t span = (8 * width + 32 + page - 1) / page * page;
    size_t block = span + page;
    uint8_t *base = mmap(NULL, 4 * block, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(base != MAP_FAILED);
    for (unsigned i = 0; i < 4; ++i)
        assert(mprotect(base + i * block + span, page, PROT_NONE) == 0);

    struct encoder enc = {.stride = 4 * width, .height = 2};
    x264_image_t img = {.i_csp = X264_CSP_I444, .i_plane = 3};
    uint8_t *src = base + span - 8 * width;
    uint8_t *last[3];
    const unsigned bgrx_index[] = {1, 0, 2};
    for (unsigned c = 0; c < 3; ++c) {
        unsigned pitch = width + 3 + 6 * c;
        last[c] = base + (c + 1) * block + span - width;
        img.plane[c] = last[c] - pitch;
        img.i_stride[c] = (int)pitch;
        memset(img.plane[c] + width, 255, pitch - width);
        for (unsigned y = 0; y < 2; ++y) {
            for (unsigned x = 0; x < width; ++x) {
                uint8_t value = 32 + c * 72 + (x + 23 * y) % 40;
                img.plane[c][y * pitch + x] = value;
                src[4 * (y * width + x) + bgrx_index[c]] = value;
            }
        }
    }
    for (unsigned i = 0; i < 2 * width; ++i)
        src[4 * i + 3] = 255;
    assert(faithful_rgb(&enc, &img, src));
    for (unsigned i = 0; i < 2 * width; ++i)
        src[4 * i + 3] = (uint8_t)i;
    assert(faithful_rgb(&enc, &img, src));

    /* Check every SIMD lane, the final complete block and the scalar
     * remainder independently. Width 1366 ends with six scalar pixels. */
    const uint8_t *line = src + enc.stride;
    for (unsigned c = 0; c < 3; ++c) {
        for (unsigned x = 0; x < width; ++x) {
            if (x >= 16 && x + 32 < width)
                continue;
            uint8_t original = last[c][x];
            for (int sign = -1; sign <= 1; sign += 2) {
                for (int delta = 12; delta <= 13; ++delta) {
                    int valid = delta == 12;
                    last[c][x] = (uint8_t)(original + sign * delta);
                    assert(bounded_row(line, last[0], last[1], last[2], width) == valid);
#ifdef HAS_VECTOR_ROWS
                    if (__builtin_cpu_supports("ssse3"))
                        assert(bounded_row_fast(line, last[0], last[1], last[2], width) == valid);
#endif
                    assert(faithful_rgb(&enc, &img, src) == valid);
                }
            }
            last[c][x] = original;
        }
        /* A valid bottom row cannot compensate for a bad first row. */
        img.plane[c][0] ^= 128;
        assert(!faithful_rgb(&enc, &img, src));
        img.plane[c][0] ^= 128;
        x264_image_t bad = img;
        bad.plane[c] = NULL;
        assert(!faithful_rgb(&enc, &bad, src));
        bad.plane[c] = img.plane[(c + 1) % 3];
        assert(!faithful_rgb(&enc, &bad, src));
        bad = img;
        bad.i_stride[c] = (int)width - 1;
        assert(!faithful_rgb(&enc, &bad, src));
        bad.i_stride[c] = -1;
        assert(!faithful_rgb(&enc, &bad, src));
    }
    assert(faithful_rgb(&enc, &img, src));
    img.i_plane = 2;
    assert(!faithful_rgb(&enc, &img, src));
    img.i_plane = 3;
    img.i_csp = X264_CSP_I420;
    assert(!faithful_rgb(&enc, &img, src));
    assert(munmap(base, 4 * block) == 0);
}

static void check_sequence_headers(void)
{
    const int kinds[] = {NAL_SPS, NAL_PPS, NAL_SLICE_IDR};
    x264_nal_t nals[6] = {0};
    /* With three NALs there is only one legal ordering, even if a header
     * is duplicated in place of another. Also reject every short prefix. */
    assert(!starts_sequence(nals, 0));
    for (int a = 0; a < 3; ++a) {
        nals[0].i_type = kinds[a];
        assert(!starts_sequence(nals, 1));
        for (int b = 0; b < 3; ++b) {
            nals[1].i_type = kinds[b];
            assert(!starts_sequence(nals, 2));
            for (int c = 0; c < 3; ++c) {
                nals[2].i_type = kinds[c];
                assert(starts_sequence(nals, 3) == (a == 0 && b == 1 && c == 2));
            }
        }
    }

    const int sliced[] = {NAL_AUD, NAL_SPS, NAL_PPS, NAL_SEI, NAL_SLICE_IDR, NAL_SLICE_IDR};
    for (int i = 0; i < 6; ++i)
        nals[i].i_type = sliced[i];
    assert(starts_sequence(nals, 6));
    const int invalid[] = {NAL_SLICE, NAL_SLICE_DPA, NAL_SLICE_DPB, NAL_SLICE_DPC,
                           NAL_SPS, NAL_PPS};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i) {
        nals[3].i_type = invalid[i];
        assert(!starts_sequence(nals, 6));
        nals[3].i_type = NAL_SEI;
        nals[5].i_type = invalid[i];
        assert(!starts_sequence(nals, 6));
        nals[5].i_type = NAL_SLICE_IDR;
    }
}

static void check_stream(uint32_t w, uint32_t h, int mobile)
{
    struct encoder *enc = mobile ? chimera_x264_open420(w, h, 8000, 60, 1)
                                 : chimera_x264_open(w, h, 8000, 60, 1);
    assert(enc);
    size_t size = w * h * 4;
    uint8_t *src = malloc(size + 3);
    assert(src);
    const uint8_t *payload;
    int key;
    for (unsigned i = 0; i < 5; i++) {
        for (unsigned j = 0; j < size; j++)
            src[3 + j] = (uint8_t)((j >> 5) + i);
        assert(chimera_x264_encode(enc, src + 3, size - 1, &payload, &key) == -EINVAL);
        assert(chimera_x264_encode(enc, src + 3, size + 1, &payload, &key) == -EINVAL);
        int bytes = chimera_x264_encode(enc, src + 3, size, &payload, &key);
        assert(bytes > 5 && payload && (i || key));
        assert(payload[0] == 0 && payload[1] == 0 && payload[2] <= 1);
    }
    free(src);
    chimera_x264_close(enc);
}

int main(void)
{
    const unsigned widths[] = {2, 4, 6, 8, 10, 14, 16, 18, 22, 30, 256, 638, 1366, 1920, 3840};
    unsigned total = 0;
    for (size_t i = 0; i < sizeof(widths) / sizeof(widths[0]); i++) {
        total += test_width(widths[i]);
        check_reconstruction(widths[i]);
    }
    check_sequence_headers();
    assert(chimera_x264_abi() == 0x10001);
    assert(!chimera_x264_open420(17, 16, 8000, 60, 1));
    assert(!chimera_x264_open420(1920, 1920, 8000, 60, 1));
    assert(!chimera_x264_open420(640, 360, 8000, 0, 1));
    assert(!chimera_x264_open420(640, 360, 799, 60, 1));
    assert(!chimera_x264_open420(640, 360, 8000, 60, 5));
    for (int mobile = 0; mobile <= 1; mobile++) {
        check_stream(16, 16, mobile);
        check_stream(638, 358, mobile);
        check_stream(1366, 768, mobile);
    }
    printf("%u pixels, 15 widths, 30 encoded frames, scalar", total);
#ifdef HAS_VECTOR_ROWS
    if (__builtin_cpu_supports("ssse3"))
        printf(" + SSSE3");
#endif
    puts(", GBR error bounds and sequence headers OK");
    return 0;
}
