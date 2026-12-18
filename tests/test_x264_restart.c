/* Compile this file alone with the same include and link flags as
 * test_x264_pixels.c. Exercise failure after a valid GBR reference.
 * The fake operations wrap the real encoder only inside this test. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <x264.h>

enum failure {
    REJECT_RECONSTRUCTION,
    FAIL_REOPEN,
    FAIL_SCRATCH,
    LOSE_PPS,
    LOSE_IDR_FLAG,
    RETURN_BAD_SIZE,
    RETURN_STALE_TIMESTAMP,
};

static enum failure mode;
static unsigned open_count, active, encodes;

static x264_t *test_open(x264_param_t *p)
{
    /* Never have two reference chains resident during a restart. */
    assert(active == 0);
    ++open_count;
    if (open_count == 2 && mode == FAIL_REOPEN)
        return NULL;
    x264_t *codec = x264_encoder_open(p);
    if (codec)
        ++active;
    return codec;
}

static void test_close(x264_t *codec)
{
    assert(active == 1 && codec != NULL);
    --active;
    x264_encoder_close(codec);
}

static int test_alloc(x264_picture_t *pic, int csp, int w, int h)
{
    if (open_count == 2 && mode == FAIL_SCRATCH)
        return -1;
    return x264_picture_alloc(pic, csp, w, h);
}

static int test_encode(x264_t *codec, x264_nal_t **nals, int *count,
                       x264_picture_t *input, x264_picture_t *out)
{
    int n = x264_encoder_encode(codec, nals, count, input, out);
    assert(n > 0);
    ++encodes;
    if (encodes == 2) {
        /* Leave edge detection untouched. Reject the final sample in
         * the last reconstructed row even on an otherwise flat image. */
        assert(open_count == 1 && out->img.i_csp == X264_CSP_I444);
        out->img.plane[1][127 * out->img.i_stride[1] + 1365] ^= 0x80;
    }
    if (encodes != 3)
        return n;
    assert(open_count == 2 && input->i_pts == 0);
    if (mode == LOSE_PPS) {
        int removed = 0;
        for (int i = 0; i < *count; ++i) {
            if ((*nals)[i].i_type == NAL_PPS) {
                (*nals)[i].i_type = NAL_SEI;
                ++removed;
            }
        }
        assert(removed == 1);
    }
    if (mode == LOSE_IDR_FLAG)
        out->b_keyframe = 0;
    if (mode == RETURN_BAD_SIZE)
        --n;
    if (mode == RETURN_STALE_TIMESTAMP)
        ++out->i_pts;
    return n;
}

#undef x264_encoder_open
#define x264_encoder_open test_open
#define x264_encoder_close test_close
#define x264_picture_alloc test_alloc
#define x264_encoder_encode test_encode
#include "../native/chimera_x264/encode.c"

static void exercise(enum failure fault, int threads)
{
    mode = fault;
    open_count = active = encodes = 0;
    struct encoder *enc = chimera_x264_open(1366, 128, 8000, 30, threads);
    assert(enc && enc->rgb && open_count == 1);
    static uint8_t source[1366 * 128 * 4];
    memset(source, 33, sizeof source);
    const uint8_t *unit = NULL;
    int key = 0;
    int n = chimera_x264_encode(enc, source, sizeof source, &unit, &key);
    assert(n > 0 && unit && key && enc->rgb && encodes == 1);
    memset(source, 49, sizeof source);
    n = chimera_x264_encode(enc, source, sizeof source, &unit, &key);
    assert(open_count == 2);
    if (fault == REJECT_RECONSTRUCTION) {
        assert(n > 0 && unit && key && !enc->rgb && encodes == 3);
        n = chimera_x264_encode(enc, source, sizeof source, &unit, &key);
        assert(n > 0 && unit && !key && encodes == 4);
    } else {
        assert(n < 0 && !unit && !key && !enc->codec && active == 0);
        /* Neither the old reference nor unconfirmed output may escape
         * when a caller retries after an error. */
        unit = source;
        key = 1;
        n = chimera_x264_encode(enc, source, sizeof source, &unit, &key);
        assert(n == -EIO && !unit && !key && open_count == 2);
    }
    chimera_x264_close(enc);
    assert(active == 0);
}

int main(void)
{
    for (int threads = 1; threads <= 2; ++threads)
        for (int fault = REJECT_RECONSTRUCTION; fault <= RETURN_STALE_TIMESTAMP; ++fault)
            exercise(fault, threads);
    puts("14 GBR restart cases OK: no stale bytes, extra references or double closes");
    return 0;
}
